from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import tempfile
from typing import Any
import zipfile

import gdal_env  # noqa: F401  (antes de usar o GDAL)
from osgeo import gdal, ogr, osr
from osgeo_utils.gdal_calc import Calc
import pyarrow as pa
import pyarrow.parquet as pq

from gdal_service import (
    MAX_UPLOAD_BYTES,
    decode_upload,
    safe_filename,
    write_upload_group,
)


@dataclass
class OperationResult:
    filename: str
    content: bytes
    message: str


VECTOR_FORMATS = {
    "GPKG": {"extension": ".gpkg", "label": "GeoPackage"},
    "GeoJSON": {"extension": ".geojson", "label": "GeoJSON"},
    "ESRI Shapefile": {
        "extension": ".shp",
        "label": "ESRI Shapefile",
        "archive": True,
    },
    "FlatGeobuf": {"extension": ".fgb", "label": "FlatGeobuf"},
    "KML": {"extension": ".kml", "label": "KML"},
    "GML": {"extension": ".gml", "label": "GML", "archive": True},
    "Parquet": {
        "extension": ".parquet",
        "label": "GeoParquet",
        "custom": True,
    },
}

BAND_PRESETS = {
    "sentinel_true": {
        "label": "Sentinel-2 cor natural (B04, B03, B02)",
        "patterns": (r"(?:^|[_-])B0?4(?:[_\-.]|$)", r"(?:^|[_-])B0?3(?:[_\-.]|$)", r"(?:^|[_-])B0?2(?:[_\-.]|$)"),
    },
    "sentinel_false": {
        "label": "Sentinel-2 falsa cor (B08, B04, B03)",
        "patterns": (r"(?:^|[_-])B0?8(?:[_\-.]|$)", r"(?:^|[_-])B0?4(?:[_\-.]|$)", r"(?:^|[_-])B0?3(?:[_\-.]|$)"),
    },
    "landsat_true": {
        "label": "Landsat 8/9 cor natural (B4, B3, B2)",
        "patterns": (r"(?:^|[_-])B0?4(?:[_\-.]|$)", r"(?:^|[_-])B0?3(?:[_\-.]|$)", r"(?:^|[_-])B0?2(?:[_\-.]|$)"),
    },
    "landsat_false": {
        "label": "Landsat 8/9 falsa cor (B5, B4, B3)",
        "patterns": (r"(?:^|[_-])B0?5(?:[_\-.]|$)", r"(?:^|[_-])B0?4(?:[_\-.]|$)", r"(?:^|[_-])B0?3(?:[_\-.]|$)"),
    },
}

RASTER_EXTENSIONS = {".tif", ".tiff", ".jp2", ".vrt"}

RASTER_FORMATS = {
    "GTiff": ("GTiff", "converted.tif", ["TILED=YES", "COMPRESS=DEFLATE"]),
    "COG": ("COG", "converted_cog.tif", ["COMPRESS=DEFLATE"]),
}

# As bandas são convertidas para float64: em imagens de 8 ou 16 bits a soma
# excederia o tipo original e daria valores errados.
RASTER_CALCULATIONS = {
    "add": ("A.astype('f8')+B", "Soma A + B"),
    "subtract": ("A.astype('f8')-B", "Diferença A - B"),
    "multiply": ("A.astype('f8')*B", "Produto A x B"),
    "ratio": ("where(B!=0,A.astype('f8')/B,-9999)", "Razão A / B"),
    "normalized_difference": (
        "where((A.astype('f8')+B)!=0,(A.astype('f8')-B)/(A.astype('f8')+B),-9999)",
        "Índice normalizado (A - B) / (A + B)",
    ),
}


def vector_output(output_format: str, stem: str) -> tuple[str, str]:
    if output_format not in VECTOR_FORMATS:
        raise ValueError("formato vetorial de saida invalido")
    config = VECTOR_FORMATS[output_format]
    extension = config["extension"]
    suffix = ".zip" if config.get("archive") else extension
    return extension, f"{stem}{suffix}"


def package_vector_output(
    destination: Path,
    output_format: str,
    output_name: str,
) -> tuple[str, bytes]:
    config = VECTOR_FORMATS[output_format]
    if not config.get("archive"):
        return output_name, destination.read_bytes()

    archive = destination.parent / output_name
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(destination.parent.glob(f"{destination.stem}.*")):
            if path != archive and path.is_file():
                bundle.write(path, path.name)
    return output_name, archive.read_bytes()


def geoparquet_type(geometry) -> str:
    """Nome do tipo segundo a norma GeoParquet, por exemplo "Point" ou "Point Z"."""
    name = ogr.GeometryTypeToName(ogr.GT_Flatten(geometry.GetGeometryType()))
    return name.replace(" ", "") + (" Z" if geometry.Is3D() else "")


def export_geoparquet(dataset_path: Path, root: Path, stem: str) -> tuple[str, bytes]:
    dataset = gdal.OpenEx(str(dataset_path), gdal.OF_VECTOR | gdal.OF_READONLY)
    if dataset is None:
        raise RuntimeError("nao foi possivel abrir o resultado para criar GeoParquet")

    outputs = []
    for index in range(dataset.GetLayerCount()):
        layer = dataset.GetLayerByIndex(index)
        layer_name = safe_output_stem(layer.GetName() or f"layer_{index + 1}")
        fields = [
            layer.GetLayerDefn().GetFieldDefn(field_index).GetName()
            for field_index in range(layer.GetLayerDefn().GetFieldCount())
        ]
        rows = []
        geometries = []
        geometry_types = set()
        layer.ResetReading()
        for feature in layer:
            rows.append([feature.GetField(field) for field in fields])
            geometry = feature.GetGeometryRef()
            if geometry is not None:
                geometry.SetMeasured(False)
                geometry_types.add(geoparquet_type(geometry))
                geometries.append(bytes(geometry.ExportToIsoWkb()))
            else:
                geometries.append(None)

        columns = {
            field: pa.array([row[position] for row in rows])
            for position, field in enumerate(fields)
        }
        columns["geometry"] = pa.array(geometries, pa.binary())
        table = pa.table(columns)
        spatial_ref = layer.GetSpatialRef()
        extent = layer.GetExtent(can_return_null=True)
        geometry_metadata: dict[str, Any] = {
            "encoding": "WKB",
            "geometry_types": sorted(geometry_types),
        }
        # Sem CRS conhecido grava-se null; omitir o campo significaria CRS84.
        geometry_metadata["crs"] = (
            json.loads(spatial_ref.ExportToPROJJSON()) if spatial_ref else None
        )
        if extent:
            min_x, max_x, min_y, max_y = extent
            geometry_metadata["bbox"] = [min_x, min_y, max_x, max_y]
        geo_metadata = {
            "version": "1.1.0",
            "primary_column": "geometry",
            "columns": {"geometry": geometry_metadata},
        }
        metadata = dict(table.schema.metadata or {})
        metadata[b"geo"] = json.dumps(geo_metadata).encode("utf-8")
        table = table.replace_schema_metadata(metadata)
        output = root / (
            f"{stem}.parquet" if dataset.GetLayerCount() == 1 else f"{stem}_{layer_name}.parquet"
        )
        pq.write_table(table, output, compression="zstd")
        outputs.append(output)
    dataset = None

    if len(outputs) == 1:
        return outputs[0].name, outputs[0].read_bytes()
    archive = root / f"{stem}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for output in outputs:
            bundle.write(output, output.name)
    return archive.name, archive.read_bytes()


def safe_output_stem(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    return cleaned or "layer"


def vector_processing_target(
    root: Path,
    stem: str,
    output_format: str,
) -> tuple[str, Path, str]:
    extension, output_name = vector_output(output_format, stem)
    if output_format == "Parquet":
        return "GPKG", root / f"{stem}.gpkg", output_name
    return output_format, root / f"{stem}{extension}", output_name


def finalize_vector_output(
    destination: Path,
    output_format: str,
    output_name: str,
    stem: str,
) -> tuple[str, bytes]:
    if output_format == "Parquet":
        return export_geoparquet(destination, destination.parent, stem)
    return package_vector_output(destination, output_format, output_name)


def validate_srs(target_srs: str | None) -> str:
    value = (target_srs or "").strip()
    if not value:
        raise ValueError("informe o CRS de destino, por exemplo EPSG:3763")
    spatial_ref = osr.SpatialReference()
    if spatial_ref.SetFromUserInput(value) != 0:
        raise ValueError(f"CRS invalido: {value}")
    return value


def vector_filter(
    contents: list[str] | str,
    filenames: list[str] | str,
    where: str,
    output_format: str,
) -> OperationResult:
    if output_format not in VECTOR_FORMATS:
        raise ValueError("formato vetorial de saída inválido")
    if not where or not where.strip():
        raise ValueError("informe uma expressão de filtro, por exemplo: city = 'Lisboa'")

    with tempfile.TemporaryDirectory(prefix="gdal-vector-filter-") as temp_dir:
        root = Path(temp_dir)
        source = write_upload_group(contents, filenames, root / "input")
        driver, destination, output_name = vector_processing_target(
            root, "filtered", output_format
        )
        result = gdal.VectorTranslate(
            str(destination),
            str(source),
            options=gdal.VectorTranslateOptions(
                format=driver,
                where=where.strip(),
            ),
        )
        if result is None:
            raise RuntimeError("o GDAL não conseguiu aplicar o filtro")
        layer_count = result.GetLayerCount()
        feature_count = sum(
            max(result.GetLayerByIndex(index).GetFeatureCount(), 0)
            for index in range(layer_count)
        )
        result = None
        output_name, output_content = finalize_vector_output(
            destination, output_format, output_name, "filtered"
        )
        return OperationResult(
            filename=output_name,
            content=output_content,
            message=f"Filtro concluído: {feature_count} feição(ões) em {layer_count} camada(s).",
        )


def vector_convert(
    contents: list[str] | str,
    filenames: list[str] | str,
    output_format: str,
) -> OperationResult:
    with tempfile.TemporaryDirectory(prefix="gdal-vector-convert-") as temp_dir:
        root = Path(temp_dir)
        source = write_upload_group(contents, filenames, root / "input")
        driver, destination, output_name = vector_processing_target(
            root, "converted", output_format
        )
        result = gdal.VectorTranslate(
            str(destination),
            str(source),
            options=gdal.VectorTranslateOptions(format=driver),
        )
        if result is None:
            raise RuntimeError("o GDAL nao conseguiu converter o vetor")
        layer_count = result.GetLayerCount()
        feature_count = sum(
            max(result.GetLayerByIndex(index).GetFeatureCount(), 0)
            for index in range(layer_count)
        )
        result = None
        output_name, output_content = finalize_vector_output(
            destination, output_format, output_name, "converted"
        )
        return OperationResult(
            filename=output_name,
            content=output_content,
            message=(
                f"Conversao vetorial concluida: {feature_count} feicao(oes) "
                f"em {layer_count} camada(s)."
            ),
        )


def vector_reproject(
    contents: list[str] | str,
    filenames: list[str] | str,
    target_srs: str,
    output_format: str,
) -> OperationResult:
    target_srs = validate_srs(target_srs)
    with tempfile.TemporaryDirectory(prefix="gdal-vector-reproject-") as temp_dir:
        root = Path(temp_dir)
        source = write_upload_group(contents, filenames, root / "input")
        driver, destination, output_name = vector_processing_target(
            root, "reprojected", output_format
        )
        result = gdal.VectorTranslate(
            str(destination),
            str(source),
            options=gdal.VectorTranslateOptions(
                format=driver,
                dstSRS=target_srs,
                reproject=True,
            ),
        )
        if result is None:
            raise RuntimeError("o GDAL nao conseguiu reprojetar o vetor")
        layer_count = result.GetLayerCount()
        feature_count = sum(
            max(result.GetLayerByIndex(index).GetFeatureCount(), 0)
            for index in range(layer_count)
        )
        result = None
        output_name, output_content = finalize_vector_output(
            destination, output_format, output_name, "reprojected"
        )
        return OperationResult(
            filename=output_name,
            content=output_content,
            message=(
                f"Vetor reprojetado para {target_srs}: "
                f"{feature_count} feicao(oes) em {layer_count} camada(s)."
            ),
        )


def vector_clip(
    vector_contents: list[str] | str,
    vector_filenames: list[str] | str,
    mask_contents: list[str] | str,
    mask_filenames: list[str] | str,
    output_format: str,
) -> OperationResult:
    with tempfile.TemporaryDirectory(prefix="gdal-vector-clip-") as temp_dir:
        root = Path(temp_dir)
        source = write_upload_group(vector_contents, vector_filenames, root / "input")
        mask = write_upload_group(mask_contents, mask_filenames, root / "mask")
        driver, destination, output_name = vector_processing_target(
            root, "vector_clip", output_format
        )
        result = gdal.VectorTranslate(
            str(destination),
            str(source),
            options=gdal.VectorTranslateOptions(
                format=driver,
                clipSrc=str(mask),
            ),
        )
        if result is None:
            raise RuntimeError("o GDAL nao conseguiu recortar o vetor")
        layer_count = result.GetLayerCount()
        feature_count = sum(
            max(result.GetLayerByIndex(index).GetFeatureCount(), 0)
            for index in range(layer_count)
        )
        result = None
        output_name, output_content = finalize_vector_output(
            destination, output_format, output_name, "vector_clip"
        )
        return OperationResult(
            filename=output_name,
            content=output_content,
            message=(
                f"Recorte vetorial concluido: {feature_count} feicao(oes) "
                f"em {layer_count} camada(s)."
            ),
        )


def raster_clip(
    raster_contents: list[str] | str,
    raster_filenames: list[str] | str,
    mask_contents: list[str] | str,
    mask_filenames: list[str] | str,
    dst_nodata: float | None = None,
) -> OperationResult:
    with tempfile.TemporaryDirectory(prefix="gdal-raster-clip-") as temp_dir:
        root = Path(temp_dir)
        raster = write_raster_upload(raster_contents, raster_filenames, root / "raster")
        mask = write_upload_group(mask_contents, mask_filenames, root / "mask")
        destination = root / "clipped.tif"
        options: dict[str, Any] = {
            "format": "GTiff",
            "cutlineDSName": str(mask),
            "cropToCutline": True,
            "multithread": True,
            "creationOptions": ["TILED=YES", "COMPRESS=DEFLATE"],
        }
        if dst_nodata is not None:
            options["dstNodata"] = dst_nodata
        result = gdal.Warp(
            str(destination),
            str(raster),
            options=gdal.WarpOptions(**options),
        )
        if result is None:
            raise RuntimeError("o GDAL não conseguiu recortar o raster")
        width, height, bands = result.RasterXSize, result.RasterYSize, result.RasterCount
        result = None
        return OperationResult(
            filename="clipped.tif",
            content=destination.read_bytes(),
            message=f"Raster recortado: {width} × {height} pixels, {bands} banda(s).",
        )


def raster_convert(
    contents: list[str] | str,
    filenames: list[str] | str,
    output_format: str,
) -> OperationResult:
    if output_format not in RASTER_FORMATS:
        raise ValueError("formato raster de saida invalido")
    driver, output_name, creation_options = RASTER_FORMATS[output_format]
    with tempfile.TemporaryDirectory(prefix="gdal-raster-convert-") as temp_dir:
        root = Path(temp_dir)
        source = write_raster_upload(contents, filenames, root / "raster")
        destination = root / output_name
        result = gdal.Translate(
            str(destination),
            str(source),
            options=gdal.TranslateOptions(
                format=driver,
                creationOptions=creation_options,
            ),
        )
        if result is None:
            raise RuntimeError("o GDAL nao conseguiu converter o raster")
        width, height, bands = result.RasterXSize, result.RasterYSize, result.RasterCount
        result = None
        return OperationResult(
            filename=output_name,
            content=destination.read_bytes(),
            message=(
                f"Conversao para {output_format}: "
                f"{width} x {height} pixels, {bands} banda(s)."
            ),
        )


def raster_mosaic(
    contents: list[str] | str,
    filenames: list[str] | str,
    output_format: str,
    resampling: str = "near",
) -> OperationResult:
    if output_format not in RASTER_FORMATS:
        raise ValueError("formato raster de saida invalido")
    if resampling not in {"near", "bilinear", "cubic", "lanczos", "average"}:
        raise ValueError("metodo de reamostragem invalido")
    driver, output_name, creation_options = RASTER_FORMATS[output_format]

    with tempfile.TemporaryDirectory(prefix="gdal-raster-mosaic-") as temp_dir:
        root = Path(temp_dir)
        sources = write_raster_uploads(contents, filenames, root / "rasters", minimum=2)
        vrt_path = root / "mosaic.vrt"
        vrt = gdal.BuildVRT(
            str(vrt_path),
            [str(path) for path in sources],
            options=gdal.BuildVRTOptions(
                resolution="highest",
                resampleAlg=resampling,
            ),
        )
        if vrt is None:
            raise RuntimeError("o GDAL nao conseguiu construir o mosaico")
        vrt = None
        destination = root / output_name.replace("converted", "mosaic")
        result = gdal.Translate(
            str(destination),
            str(vrt_path),
            options=gdal.TranslateOptions(
                format=driver,
                creationOptions=creation_options,
            ),
        )
        if result is None:
            raise RuntimeError("o GDAL nao conseguiu materializar o mosaico")
        width, height, bands = result.RasterXSize, result.RasterYSize, result.RasterCount
        result = None
        return OperationResult(
            filename=destination.name,
            content=destination.read_bytes(),
            message=(
                f"Mosaico de {len(sources)} rasters concluido: "
                f"{width} x {height} pixels, {bands} banda(s)."
            ),
        )


def raster_calculate(
    a_contents: list[str] | str,
    a_filenames: list[str] | str,
    b_contents: list[str] | str,
    b_filenames: list[str] | str,
    calculation: str,
) -> OperationResult:
    if calculation not in RASTER_CALCULATIONS:
        raise ValueError("calculo raster invalido")
    expression, label = RASTER_CALCULATIONS[calculation]
    with tempfile.TemporaryDirectory(prefix="gdal-raster-calc-") as temp_dir:
        root = Path(temp_dir)
        raster_a = write_raster_upload(a_contents, a_filenames, root / "a")
        raster_b = write_raster_upload(b_contents, b_filenames, root / "b")
        validate_raster_alignment(raster_a, raster_b)
        destination = root / "raster_calculation.tif"
        Calc(
            calc=expression,
            outfile=str(destination),
            A=str(raster_a),
            B=str(raster_b),
            type="Float32",
            format="GTiff",
            NoDataValue=-9999,
            creation_options=["TILED=YES", "COMPRESS=DEFLATE"],
            projectionCheck=True,
            overwrite=True,
            quiet=True,
        )
        result = gdal.OpenEx(str(destination), gdal.OF_RASTER)
        if result is None:
            raise RuntimeError("o GDAL nao conseguiu calcular o raster")
        width, height = result.RasterXSize, result.RasterYSize
        result = None
        return OperationResult(
            filename="raster_calculation.tif",
            content=destination.read_bytes(),
            message=f"{label} concluido: {width} x {height} pixels.",
        )


def raster_reproject(
    contents: list[str] | str,
    filenames: list[str] | str,
    target_srs: str,
    resolution: float | None = None,
    resampling: str = "bilinear",
) -> OperationResult:
    target_srs = validate_srs(target_srs)
    allowed_resampling = {
        "near",
        "bilinear",
        "cubic",
        "cubicspline",
        "lanczos",
        "average",
        "mode",
    }
    if resampling not in allowed_resampling:
        raise ValueError("metodo de reamostragem invalido")
    if resolution is not None and resolution <= 0:
        raise ValueError("a resolucao deve ser maior que zero")

    with tempfile.TemporaryDirectory(prefix="gdal-raster-reproject-") as temp_dir:
        root = Path(temp_dir)
        source = write_raster_upload(contents, filenames, root / "raster")
        destination = root / "reprojected.tif"
        options: dict[str, Any] = {
            "format": "GTiff",
            "dstSRS": target_srs,
            "resampleAlg": resampling,
            "multithread": True,
            "creationOptions": ["TILED=YES", "COMPRESS=DEFLATE"],
        }
        if resolution is not None:
            options["xRes"] = resolution
            options["yRes"] = resolution
        result = gdal.Warp(
            str(destination),
            str(source),
            options=gdal.WarpOptions(**options),
        )
        if result is None:
            raise RuntimeError("o GDAL nao conseguiu reprojetar o raster")
        width, height, bands = result.RasterXSize, result.RasterYSize, result.RasterCount
        result = None
        return OperationResult(
            filename="reprojected.tif",
            content=destination.read_bytes(),
            message=(
                f"Raster reprojetado para {target_srs}: "
                f"{width} x {height} pixels, {bands} banda(s)."
            ),
        )


def spectral_composite(
    contents: list[str] | str,
    filenames: list[str] | str,
    preset: str,
) -> OperationResult:
    if preset not in BAND_PRESETS:
        raise ValueError("preset espectral inválido")
    content_list = [contents] if isinstance(contents, str) else contents
    filename_list = [filenames] if isinstance(filenames, str) else filenames
    if len(content_list) != len(filename_list):
        raise ValueError("a lista de bandas está incompleta")

    with tempfile.TemporaryDirectory(prefix="gdal-composite-") as temp_dir:
        root = Path(temp_dir)
        uploaded = []
        for content, filename in zip(content_list, filename_list):
            name = Path(filename).name
            if Path(name).suffix.lower() not in RASTER_EXTENSIONS:
                raise ValueError(f"banda não suportada: {name}")
            payload = decode_upload(content)
            if len(payload) > MAX_UPLOAD_BYTES:
                raise ValueError(f"a banda {name} excede 100 MB")
            path = root / name
            path.write_bytes(payload)
            uploaded.append(path)

        selected = select_bands(uploaded, BAND_PRESETS[preset]["patterns"])
        vrt_path = root / "composite.vrt"
        vrt = gdal.BuildVRT(
            str(vrt_path),
            [str(path) for path in selected],
            options=gdal.BuildVRTOptions(separate=True, resolution="highest"),
        )
        if vrt is None:
            raise RuntimeError("não foi possível alinhar as bandas")
        vrt = None

        destination = root / "spectral_composite.tif"
        result = gdal.Translate(
            str(destination),
            str(vrt_path),
            options=gdal.TranslateOptions(
                format="GTiff",
                creationOptions=["TILED=YES", "COMPRESS=DEFLATE", "INTERLEAVE=PIXEL"],
            ),
        )
        if result is None:
            raise RuntimeError("não foi possível criar a composição espectral")
        width, height = result.RasterXSize, result.RasterYSize
        result = None
        names = ", ".join(path.name for path in selected)
        return OperationResult(
            filename="spectral_composite.tif",
            content=destination.read_bytes(),
            message=f"Composição RGB concluída ({names}): {width} × {height} pixels.",
        )


def write_raster_upload(
    contents: list[str] | str,
    filenames: list[str] | str,
    directory: Path,
) -> Path:
    content_list = [contents] if isinstance(contents, str) else contents
    filename_list = [filenames] if isinstance(filenames, str) else filenames
    if len(content_list) != 1 or len(filename_list) != 1:
        raise ValueError("selecione um único raster de entrada")
    name = Path(filename_list[0]).name
    if Path(name).suffix.lower() not in RASTER_EXTENSIONS:
        raise ValueError("formato raster não suportado")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(decode_upload(content_list[0]))
    return path


def write_raster_uploads(
    contents: list[str] | str,
    filenames: list[str] | str,
    directory: Path,
    minimum: int = 1,
) -> list[Path]:
    content_list = [contents] if isinstance(contents, str) else list(contents or [])
    filename_list = [filenames] if isinstance(filenames, str) else list(filenames or [])
    if len(content_list) != len(filename_list) or len(content_list) < minimum:
        raise ValueError(f"selecione pelo menos {minimum} raster(s) de entrada")
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for content, filename in zip(content_list, filename_list):
        name = Path(filename).name
        if Path(name).suffix.lower() not in RASTER_EXTENSIONS:
            raise ValueError(f"formato raster nao suportado: {name}")
        payload = decode_upload(content)
        if len(payload) > MAX_UPLOAD_BYTES:
            raise ValueError(f"o raster {name} excede 100 MB")
        path = directory / name
        path.write_bytes(payload)
        paths.append(path)
    return paths


def validate_raster_alignment(first: Path, second: Path) -> None:
    datasets = [gdal.OpenEx(str(path), gdal.OF_RASTER) for path in (first, second)]
    if any(dataset is None for dataset in datasets):
        raise ValueError("nao foi possivel abrir os rasters para validar o alinhamento")
    a, b = datasets
    if (a.RasterXSize, a.RasterYSize) != (b.RasterXSize, b.RasterYSize):
        raise ValueError("os rasters A e B devem ter as mesmas dimensoes")
    if a.GetGeoTransform() != b.GetGeoTransform():
        raise ValueError("os rasters A e B devem ter a mesma grade espacial")
    a_srs = a.GetSpatialRef()
    b_srs = b.GetSpatialRef()
    if bool(a_srs) != bool(b_srs) or (a_srs and not a_srs.IsSame(b_srs)):
        raise ValueError("os rasters A e B devem usar o mesmo CRS")


def select_bands(paths: list[Path], patterns: tuple[str, str, str]) -> list[Path]:
    selected = []
    for pattern in patterns:
        matches = [path for path in paths if re.search(pattern, path.name, re.IGNORECASE)]
        if len(matches) != 1:
            raise ValueError(
                f"não foi possível identificar exatamente uma banda para o padrão {pattern}"
            )
        selected.append(matches[0])
    return selected
