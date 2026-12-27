from __future__ import annotations

import base64
import csv
from dataclasses import dataclass
import html
import json
import math
from pathlib import Path
import re
import tempfile
from typing import Any
import zipfile

import numpy as np
import plotly.express as px
import plotly.graph_objects as go

import gdal_env  # noqa: F401  (antes de usar o GDAL)
from osm_service import feature_bbox, osm_context_for_features
from overture_service import overture_context_for_bbox

try:
    from osgeo import gdal, ogr, osr

    gdal.UseExceptions()
    ogr.UseExceptions()
    osr.UseExceptions()
    GDAL_AVAILABLE = True
except ImportError:
    gdal = ogr = osr = None
    GDAL_AVAILABLE = False


MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_VECTOR_FEATURES = 2_000
MAX_TABLE_ROWS = 200
RASTER_PREVIEW_SIZE = 1_000
SUPPORTED_EXTENSIONS = {
    ".tif",
    ".tiff",
    ".vrt",
    ".geojson",
    ".json",
    ".gpkg",
    ".fgb",
    ".gml",
    ".kml",
    ".shp",
    ".csv",
    ".zip",
}
SHAPEFILE_REQUIRED_EXTENSIONS = {".shp", ".dbf", ".shx"}
SHAPEFILE_COMPANION_EXTENSIONS = SHAPEFILE_REQUIRED_EXTENSIONS | {
    ".prj",
    ".cpg",
    ".qix",
    ".sbn",
    ".sbx",
}


@dataclass
class DatasetResult:
    kind: str
    driver: str
    dimensions: str
    srs_name: str | None
    metadata: dict[str, Any]
    figure: go.Figure
    table_rows: list[dict[str, Any]]
    table_columns: list[str]
    map_figures: dict[str, go.Figure] | None = None
    download_layers: dict[str, dict[str, list[dict[str, Any]]]] | None = None


def decode_upload(contents: str) -> bytes:
    try:
        _, encoded = contents.split(",", 1)
        payload = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("conteúdo de upload inválido") from exc
    if len(payload) > MAX_UPLOAD_BYTES:
        raise ValueError("o arquivo excede o limite de 100 MB")
    return payload


def safe_filename(filename: str) -> str:
    name = Path(filename).name
    supported = SUPPORTED_EXTENSIONS | SHAPEFILE_COMPANION_EXTENSIONS
    if not name or Path(name).suffix.lower() not in supported:
        raise ValueError("formato de arquivo não suportado")
    return name


def safe_extract_zip(archive: Path, destination: Path) -> Path:
    with zipfile.ZipFile(archive) as zipped:
        members = [member for member in zipped.infolist() if not member.is_dir()]
        total_size = sum(member.file_size for member in members)
        if total_size > MAX_UPLOAD_BYTES * 2:
            raise ValueError("o ZIP descomprimido é demasiado grande")

        destination_resolved = destination.resolve()
        for member in members:
            target = (destination / member.filename).resolve()
            if destination_resolved not in target.parents:
                raise ValueError("o ZIP contém caminhos inseguros")
        zipped.extractall(destination)

    candidates = []
    for extension in (
        ".shp",
        ".gpkg",
        ".geojson",
        ".json",
        ".fgb",
        ".gml",
        ".kml",
        ".csv",
        ".tif",
        ".tiff",
        ".vrt",
    ):
        candidates.extend(destination.rglob(f"*{extension}"))
    if not candidates:
        raise ValueError("nenhum dataset suportado encontrado no ZIP")
    return candidates[0]


def inspect_upload(contents: str, filename: str) -> DatasetResult:
    return inspect_uploads([contents], [filename])


def inspect_uploads(
    contents: list[str] | str,
    filenames: list[str] | str,
) -> DatasetResult:
    if not GDAL_AVAILABLE:
        raise RuntimeError(
            "os bindings `osgeo` não estão instalados; use o environment.yml"
        )

    content_list = [contents] if isinstance(contents, str) else contents
    filename_list = [filenames] if isinstance(filenames, str) else filenames
    if len(content_list) != len(filename_list):
        raise ValueError("a lista de arquivos recebida está incompleta")
    if not content_list:
        raise ValueError("nenhum arquivo foi recebido")

    with tempfile.TemporaryDirectory(prefix="gdal-studio-") as temp_dir:
        uploaded_paths = []
        for content, filename in zip(content_list, filename_list):
            path = Path(temp_dir) / safe_filename(filename)
            path.write_bytes(decode_upload(content))
            uploaded_paths.append(path)

        dataset_path = select_uploaded_dataset(uploaded_paths, Path(temp_dir))
        return inspect_dataset(dataset_path)


def inspect_uploads_with_polygons(
    address_contents: list[str] | str,
    address_filenames: list[str] | str,
    polygon_contents: list[str] | str,
    polygon_filenames: list[str] | str,
) -> DatasetResult:
    if not GDAL_AVAILABLE:
        raise RuntimeError("os bindings `osgeo` não estão instalados")

    with tempfile.TemporaryDirectory(prefix="gdal-studio-") as temp_dir:
        root = Path(temp_dir)
        address_path = write_upload_group(
            address_contents,
            address_filenames,
            root / "addresses",
        )
        polygon_path = write_upload_group(
            polygon_contents,
            polygon_filenames,
            root / "polygons",
        )
        address_dataset = gdal.OpenEx(str(address_path), gdal.OF_VECTOR | gdal.OF_READONLY)
        polygon_dataset = gdal.OpenEx(str(polygon_path), gdal.OF_VECTOR | gdal.OF_READONLY)
        if address_dataset is None or polygon_dataset is None:
            raise ValueError("os dois uploads precisam ser datasets vetoriais")

        result = inspect_vector(address_dataset)
        address_features = vector_features(address_dataset, MAX_VECTOR_FEATURES)
        polygon_features = vector_features(polygon_dataset, MAX_VECTOR_FEATURES)
        if not has_polygon_geometry(polygon_features):
            raise ValueError("o segundo upload não contém geometrias poligonais")

        result.figure = combined_vector_figure(address_features, polygon_features)
        result.metadata["polygonOverlay"] = vector_dataset_summary(polygon_dataset)
        address_dataset = None
        polygon_dataset = None
        return result


def inspect_uploads_with_osm(
    address_contents: list[str] | str,
    address_filenames: list[str] | str,
) -> DatasetResult:
    if not GDAL_AVAILABLE:
        raise RuntimeError("os bindings `osgeo` não estão instalados")

    with tempfile.TemporaryDirectory(prefix="gdal-studio-") as temp_dir:
        address_path = write_upload_group(
            address_contents,
            address_filenames,
            Path(temp_dir) / "addresses",
        )
        if address_path.suffix.lower() == ".csv":
            address_path = csv_points_to_gpkg(
                address_path,
                Path(temp_dir) / "addresses.gpkg",
            )
        try:
            address_dataset = gdal.OpenEx(
                str(address_path),
                gdal.OF_VECTOR | gdal.OF_READONLY,
            )
        except RuntimeError:
            address_dataset = None
        if address_dataset is None:
            # Não é vetorial: abre como raster (ou devolve o erro do GDAL).
            return inspect_dataset(address_path)

        result = inspect_vector(address_dataset, preview_feature_limit=0)
        address_features = vector_features(address_dataset)
        result.figure = combined_vector_figure(address_features, [])
        address_dataset = None

        try:
            osm_features, bbox = osm_context_for_features(address_features)
            building_count = context_count(osm_features, "building")
            road_count = context_count(osm_features, "road")
            overture_features = []
            if building_count == 0 or road_count == 0:
                overture_features = overture_context_for_bbox(
                    bbox,
                    need_buildings=building_count == 0,
                    need_roads=road_count == 0,
                )
            context_features = [*osm_features, *overture_features]
            if context_features:
                (
                    result.map_figures,
                    spatial_counts,
                    result.download_layers,
                ) = analytical_map_figures_and_counts(
                    address_features,
                    context_features,
                    build_secondary_figures=False,
                )
                result.figure = result.map_figures["overview"]
                result.metadata["spatialAnalysis"] = spatial_counts
            result.metadata["osmOverlay"] = {
                "status": "success" if context_features else "empty",
                "featureCount": len(context_features),
                "buildingCount": context_count(context_features, "building"),
                "roadCount": context_count(context_features, "road"),
                "osmFeatureCount": len(osm_features),
                "overtureFeatureCount": len(overture_features),
                "bbox": bbox,
                "source": (
                    "OpenStreetMap contributors / Overpass API; "
                    "Overture Maps Foundation when fallback is needed"
                ),
            }
        except (RuntimeError, ValueError) as exc:
            try:
                bbox = feature_bbox(address_features)
                overture_features = overture_context_for_bbox(bbox)
                if overture_features:
                    (
                        result.map_figures,
                        spatial_counts,
                        result.download_layers,
                    ) = (
                        analytical_map_figures_and_counts(
                            address_features,
                            overture_features,
                            build_secondary_figures=False,
                        )
                    )
                    result.figure = result.map_figures["overview"]
                    result.metadata["spatialAnalysis"] = spatial_counts
                    result.metadata["osmOverlay"] = {
                        "status": "success",
                        "featureCount": len(overture_features),
                        "buildingCount": context_count(
                            overture_features, "building"
                        ),
                        "roadCount": context_count(overture_features, "road"),
                        "osmFeatureCount": 0,
                        "overtureFeatureCount": len(overture_features),
                        "bbox": bbox,
                        "source": "Overture Maps Foundation",
                        "fallbackReason": str(exc),
                    }
                else:
                    raise RuntimeError("nenhum contexto encontrado")
            except (RuntimeError, ValueError) as fallback_exc:
                result.metadata["osmOverlay"] = {
                    "status": "warning",
                    "message": f"{exc}; fallback Overture: {fallback_exc}",
                }
        return result


def context_count(features: list[dict[str, Any]], context_type: str) -> int:
    return sum(
        feature.get("properties", {}).get("_context_type") == context_type
        for feature in features
    )


def analytical_map_figures(
    address_features: list[dict[str, Any]],
    context_features: list[dict[str, Any]],
) -> dict[str, go.Figure]:
    figures, _, _ = analytical_map_figures_and_counts(
        address_features, context_features
    )
    return figures


def analytical_map_figures_and_counts(
    address_features: list[dict[str, Any]],
    context_features: list[dict[str, Any]],
    build_secondary_figures: bool = True,
) -> tuple[
    dict[str, go.Figure],
    dict[str, int],
    dict[str, dict[str, list[dict[str, Any]]]],
]:
    buildings = [
        feature
        for feature in context_features
        if feature.get("properties", {}).get("_context_type") == "building"
    ]
    roads = [
        feature
        for feature in context_features
        if feature.get("properties", {}).get("_context_type") == "road"
    ]
    matched_points, unmatched_points, matched_buildings, unmatched_buildings = (
        spatial_address_building_sets(address_features, buildings)
    )
    figures = {
        "overview": combined_vector_figure(address_features, context_features),
    }
    if build_secondary_figures:
        figures.update(
            {
                "intersections": combined_vector_figure(
                    matched_points, matched_buildings
                ),
                "unmatched_points": combined_vector_figure(
                    unmatched_points, []
                ),
                "unmatched_polygons": combined_vector_figure(
                    [], unmatched_buildings
                ),
            }
        )
    return (
        figures,
        {
            "addressCount": len(address_features),
            "buildingCount": len(buildings),
            "matchedAddressCount": len(matched_points),
            "matchedBuildingCount": len(matched_buildings),
            "unmatchedAddressCount": len(unmatched_points),
            "unmatchedBuildingCount": len(unmatched_buildings),
        },
        {
            "overview": {
                "addresses": address_features,
                "buildings": buildings,
                "roads": roads,
            },
            "intersections": {
                "addresses": matched_points,
                "buildings": matched_buildings,
            },
            "unmatched_points": {
                "addresses": unmatched_points,
            },
            "unmatched_polygons": {
                "buildings": unmatched_buildings,
            },
        },
    )


def spatial_address_building_sets(
    address_features: list[dict[str, Any]],
    building_features: list[dict[str, Any]],
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    building_geometries = [
        ogr.CreateGeometryFromJson(json.dumps(feature.get("geometry")))
        for feature in building_features
    ]
    spatial_index, index_bounds, grid_size = build_geometry_grid_index(
        building_geometries
    )
    matched_building_indexes: set[int] = set()
    matched_points = []
    unmatched_points = []

    for feature in address_features:
        geometry = ogr.CreateGeometryFromJson(json.dumps(feature.get("geometry")))
        if geometry is None or geometry.IsEmpty():
            unmatched_points.append(feature)
            continue
        if ogr.GT_Flatten(geometry.GetGeometryType()) == ogr.wkbPoint:
            point = geometry
        else:
            coordinate = representative_point(geometry)
            if coordinate is None:
                unmatched_points.append(feature)
                continue
            point = ogr.Geometry(ogr.wkbPoint)
            point.AddPoint_2D(*coordinate)
        candidate_indexes = grid_candidates(
            point, spatial_index, index_bounds, grid_size
        )
        matches = [
            index
            for index in candidate_indexes
            if building_geometries[index] is not None
            and building_geometries[index].Intersects(point)
        ]
        if matches:
            matched_points.append(feature)
            matched_building_indexes.update(matches)
        else:
            unmatched_points.append(feature)

    matched_buildings = [
        feature
        for index, feature in enumerate(building_features)
        if index in matched_building_indexes
    ]
    unmatched_buildings = [
        feature
        for index, feature in enumerate(building_features)
        if index not in matched_building_indexes
    ]
    return matched_points, unmatched_points, matched_buildings, unmatched_buildings


def build_geometry_grid_index(
    geometries: list[Any],
) -> tuple[
    dict[tuple[int, int], set[int]],
    tuple[float, float, float, float] | None,
    int,
]:
    envelopes = [
        geometry.GetEnvelope() if geometry is not None and not geometry.IsEmpty() else None
        for geometry in geometries
    ]
    populated = [envelope for envelope in envelopes if envelope is not None]
    if not populated:
        return {}, None, 1

    min_x = min(envelope[0] for envelope in populated)
    max_x = max(envelope[1] for envelope in populated)
    min_y = min(envelope[2] for envelope in populated)
    max_y = max(envelope[3] for envelope in populated)
    grid_size = max(1, min(128, math.ceil(math.sqrt(len(populated)))))
    bounds = (min_x, max_x, min_y, max_y)
    index: dict[tuple[int, int], set[int]] = {}

    for geometry_index, envelope in enumerate(envelopes):
        if envelope is None:
            continue
        start_x, start_y = grid_cell(
            envelope[0], envelope[2], bounds, grid_size
        )
        end_x, end_y = grid_cell(
            envelope[1], envelope[3], bounds, grid_size
        )
        for cell_x in range(start_x, end_x + 1):
            for cell_y in range(start_y, end_y + 1):
                index.setdefault((cell_x, cell_y), set()).add(geometry_index)
    return index, bounds, grid_size


def grid_cell(
    x: float,
    y: float,
    bounds: tuple[float, float, float, float],
    grid_size: int,
) -> tuple[int, int]:
    min_x, max_x, min_y, max_y = bounds
    width = max(max_x - min_x, 1e-12)
    height = max(max_y - min_y, 1e-12)
    cell_x = min(grid_size - 1, max(0, int((x - min_x) / width * grid_size)))
    cell_y = min(grid_size - 1, max(0, int((y - min_y) / height * grid_size)))
    return cell_x, cell_y


def grid_candidates(
    geometry,
    index: dict[tuple[int, int], set[int]],
    bounds: tuple[float, float, float, float] | None,
    grid_size: int,
) -> set[int]:
    if bounds is None or geometry is None or geometry.IsEmpty():
        return set()
    x, _, y, _ = geometry.GetEnvelope()
    return index.get(grid_cell(x, y, bounds, grid_size), set())


def set_map_layers(
    figure: go.Figure,
    visible_layers: list[str] | None,
) -> go.Figure:
    figure = go.Figure(figure)
    selected = set(visible_layers or [])
    trace_layers = {
        "Polígonos": "polygons",
        "Ruas": "roads",
        "Endereços": "addresses",
        "Objetos principais": "addresses",
    }
    for trace in figure.data:
        layer = trace_layers.get(trace.name)
        if layer:
            trace.visible = layer in selected
    return figure


def export_feature_groups_gpkg(
    feature_groups: dict[str, list[dict[str, Any]]],
) -> bytes:
    if not GDAL_AVAILABLE:
        raise RuntimeError("os bindings `osgeo` não estão instalados")

    with tempfile.TemporaryDirectory(prefix="gdal-analysis-download-") as temp_dir:
        destination = Path(temp_dir) / "analysis.gpkg"
        driver = ogr.GetDriverByName("GPKG")
        dataset = driver.CreateDataSource(str(destination))
        if dataset is None:
            raise RuntimeError("não foi possível criar o GeoPackage")

        spatial_ref = osr.SpatialReference()
        spatial_ref.ImportFromEPSG(4326)
        spatial_ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

        for requested_name, features in feature_groups.items():
            layer_name = safe_layer_name(requested_name)
            layer = dataset.CreateLayer(layer_name, spatial_ref, ogr.wkbUnknown)
            if layer is None:
                raise RuntimeError(f"não foi possível criar a camada {layer_name}")

            field_map = create_layer_fields(layer, features)
            layer_definition = layer.GetLayerDefn()
            layer.StartTransaction()
            for source_feature in features:
                geometry_data = source_feature.get("geometry")
                if not geometry_data:
                    continue
                geometry = ogr.CreateGeometryFromJson(json.dumps(geometry_data))
                if geometry is None or geometry.IsEmpty():
                    continue

                output_feature = ogr.Feature(layer_definition)
                output_feature.SetGeometry(geometry)
                properties = source_feature.get("properties") or {}
                for source_name, output_name in field_map.items():
                    value = properties.get(source_name)
                    if value is None:
                        continue
                    if isinstance(value, (dict, list, tuple)):
                        value = json.dumps(value, ensure_ascii=False, default=str)
                    elif isinstance(value, bool):
                        value = int(value)
                    elif not isinstance(value, (str, int, float)):
                        value = str(value)
                    output_feature.SetField(output_name, value)
                if layer.CreateFeature(output_feature) != ogr.OGRERR_NONE:
                    layer.RollbackTransaction()
                    raise RuntimeError(
                        f"não foi possível gravar uma feição em {layer_name}"
                    )
                output_feature = None
            layer.CommitTransaction()

        dataset = None
        return destination.read_bytes()


def safe_layer_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_")
    return cleaned[:63] or "layer"


def create_layer_fields(
    layer,
    features: list[dict[str, Any]],
) -> dict[str, str]:
    values_by_field: dict[str, list[Any]] = {}
    for feature in features:
        for name, value in (feature.get("properties") or {}).items():
            values_by_field.setdefault(str(name), []).append(value)

    field_map: dict[str, str] = {}
    used_names: set[str] = set()
    for source_name, values in values_by_field.items():
        base_name = safe_layer_name(source_name)
        output_name = base_name
        suffix = 2
        while output_name.lower() in used_names:
            output_name = f"{base_name[:58]}_{suffix}"
            suffix += 1
        used_names.add(output_name.lower())
        field_type = infer_ogr_field_type(values)
        if layer.CreateField(ogr.FieldDefn(output_name, field_type)) != ogr.OGRERR_NONE:
            raise RuntimeError(f"não foi possível criar o campo {output_name}")
        field_map[source_name] = output_name
    return field_map


def infer_ogr_field_type(values: list[Any]) -> int:
    populated = [value for value in values if value is not None]
    if populated and all(isinstance(value, (bool, int)) for value in populated):
        return ogr.OFTInteger64
    if populated and all(
        isinstance(value, (bool, int, float)) for value in populated
    ):
        return ogr.OFTReal
    return ogr.OFTString


def write_upload_group(
    contents: list[str] | str,
    filenames: list[str] | str,
    directory: Path,
) -> Path:
    content_list = [contents] if isinstance(contents, str) else contents
    filename_list = [filenames] if isinstance(filenames, str) else filenames
    if len(content_list) != len(filename_list) or not content_list:
        raise ValueError("a lista de arquivos recebida está incompleta")

    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for content, filename in zip(content_list, filename_list):
        path = directory / safe_filename(filename)
        path.write_bytes(decode_upload(content))
        paths.append(path)
    return select_uploaded_dataset(paths, directory)


def select_uploaded_dataset(paths: list[Path], temp_dir: Path) -> Path:
    archives = [path for path in paths if path.suffix.lower() == ".zip"]
    if archives:
        if len(paths) != 1:
            raise ValueError("envie o ZIP sozinho, sem arquivos adicionais")
        return safe_extract_zip(archives[0], temp_dir / "extracted")

    shapefiles = [path for path in paths if path.suffix.lower() == ".shp"]
    if shapefiles:
        shapefile = shapefiles[0]
        sibling_extensions = {
            path.suffix.lower()
            for path in paths
            if path.stem.casefold() == shapefile.stem.casefold()
        }
        missing = SHAPEFILE_REQUIRED_EXTENSIONS - sibling_extensions
        if missing:
            expected = ", ".join(sorted(missing))
            raise ValueError(
                "Shapefile incompleto. Selecione juntos .shp, .dbf e .shx "
                f"(faltando: {expected}) ou envie um ZIP."
            )
        return shapefile

    primary = [
        path
        for path in paths
        if path.suffix.lower() in SUPPORTED_EXTENSIONS - {".shp", ".zip"}
    ]
    if len(primary) != 1:
        raise ValueError("selecione um único dataset ou um Shapefile completo")
    return primary[0]


def inspect_dataset(path: Path) -> DatasetResult:
    if path.suffix.lower() == ".csv":
        with tempfile.TemporaryDirectory(prefix="gdal-csv-") as temp_dir:
            converted = csv_points_to_gpkg(
                path,
                Path(temp_dir) / "csv_points.gpkg",
            )
            return inspect_dataset(converted)
    dataset = gdal.OpenEx(str(path), gdal.OF_READONLY)
    if dataset is None:
        raise ValueError("o GDAL não reconheceu o dataset")
    if dataset.GetLayerCount() > 0:
        return inspect_vector(dataset)
    if dataset.RasterCount > 0:
        return inspect_raster(dataset)
    raise ValueError("o dataset não contém camadas vetoriais nem bandas raster")


def csv_points_to_gpkg(source: Path, destination: Path) -> Path:
    text = decode_csv_text(source.read_bytes())
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(text.splitlines(), dialect=dialect)
    if not reader.fieldnames:
        raise ValueError("o CSV não contém cabeçalho")

    longitude_name = find_coordinate_column(
        reader.fieldnames,
        {"longitude", "lon", "long", "lng", "x"},
    )
    latitude_name = find_coordinate_column(
        reader.fieldnames,
        {"latitude", "lat", "y"},
    )
    if not longitude_name or not latitude_name:
        raise ValueError(
            "o CSV precisa de colunas longitude/latitude, lon/lat ou x/y"
        )

    # Validar tudo antes de criar o GeoPackage: um ficheiro aberto impediria o
    # Windows de apagar a pasta temporária e esconderia a mensagem de erro.
    rows = []
    for row_number, row in enumerate(reader, start=2):
        try:
            longitude = parse_csv_coordinate(row.get(longitude_name))
            latitude = parse_csv_coordinate(row.get(latitude_name))
        except ValueError as exc:
            raise ValueError(
                f"coordenada inválida na linha {row_number}: {exc}"
            ) from exc
        if not (-180 <= longitude <= 180 and -90 <= latitude <= 90):
            raise ValueError(
                f"coordenada fora de EPSG:4326 na linha {row_number}"
            )
        rows.append((row_number, row, longitude, latitude))
    if not rows:
        raise ValueError("o CSV não contém linhas de dados")

    driver = ogr.GetDriverByName("GPKG")
    dataset = driver.CreateDataSource(str(destination))
    if dataset is None:
        raise RuntimeError("não foi possível converter o CSV para GeoPackage")
    spatial_ref = osr.SpatialReference()
    spatial_ref.ImportFromEPSG(4326)
    spatial_ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    layer = dataset.CreateLayer("addresses", spatial_ref, ogr.wkbPoint)
    field_map: dict[str, str] = {}
    used_names: set[str] = set()
    for fieldname in reader.fieldnames:
        output_name = unique_field_name(fieldname, used_names)
        if layer.CreateField(ogr.FieldDefn(output_name, ogr.OFTString)) != ogr.OGRERR_NONE:
            raise RuntimeError(f"não foi possível criar o campo {output_name}")
        field_map[fieldname] = output_name

    layer_definition = layer.GetLayerDefn()
    layer.StartTransaction()
    for row_number, row, longitude, latitude in rows:
        feature = ogr.Feature(layer_definition)
        for source_name, output_name in field_map.items():
            value = row.get(source_name)
            if value not in (None, ""):
                feature.SetField(output_name, value)
        geometry = ogr.Geometry(ogr.wkbPoint)
        geometry.AddPoint_2D(longitude, latitude)
        feature.SetGeometry(geometry)
        if layer.CreateFeature(feature) != ogr.OGRERR_NONE:
            layer.RollbackTransaction()
            raise RuntimeError(f"não foi possível gravar a linha {row_number}")
    layer.CommitTransaction()
    dataset = None
    return destination


def decode_csv_text(payload: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("não foi possível identificar a codificação do CSV")


def normalize_column_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.strip().casefold())


def find_coordinate_column(
    fieldnames: list[str],
    aliases: set[str],
) -> str | None:
    normalized_aliases = {normalize_column_name(alias) for alias in aliases}
    return next(
        (
            fieldname
            for fieldname in fieldnames
            if normalize_column_name(fieldname) in normalized_aliases
        ),
        None,
    )


def parse_csv_coordinate(value: str | None) -> float:
    if value is None or not value.strip():
        raise ValueError("valor vazio")
    normalized = value.strip()
    if "," in normalized and "." not in normalized:
        normalized = normalized.replace(",", ".")
    try:
        coordinate = float(normalized)
    except ValueError as exc:
        raise ValueError(f"`{value}` não é um número") from exc
    if not math.isfinite(coordinate):
        raise ValueError(f"`{value}` não é uma coordenada finita")
    return coordinate


def unique_field_name(value: str, used_names: set[str]) -> str:
    base_name = safe_layer_name(value)
    output_name = base_name
    suffix = 2
    while output_name.lower() in used_names:
        output_name = f"{base_name[:58]}_{suffix}"
        suffix += 1
    used_names.add(output_name.lower())
    return output_name


def inspect_raster(dataset) -> DatasetResult:
    metadata = gdal.Info(dataset, format="json", stats=True)
    projection = dataset.GetSpatialRef()
    srs_name = projection.GetName() if projection else None
    figure = raster_figure(dataset)

    rows = []
    for index in range(1, dataset.RasterCount + 1):
        band = dataset.GetRasterBand(index)
        minimum, maximum, mean, stddev = band.GetStatistics(False, True)
        rows.append(
            {
                "banda": index,
                "tipo": gdal.GetDataTypeName(band.DataType),
                "mínimo": round(minimum, 4),
                "máximo": round(maximum, 4),
                "média": round(mean, 4),
                "desvio padrão": round(stddev, 4),
                "nodata": band.GetNoDataValue(),
            }
        )

    return DatasetResult(
        kind="Raster",
        driver=dataset.GetDriver().ShortName,
        dimensions=f"{dataset.RasterXSize} × {dataset.RasterYSize} px · {dataset.RasterCount} banda(s)",
        srs_name=srs_name,
        metadata=metadata,
        figure=figure,
        table_rows=rows,
        table_columns=list(rows[0]) if rows else [],
    )


def raster_figure(dataset) -> go.Figure:
    width = min(dataset.RasterXSize, RASTER_PREVIEW_SIZE)
    height = min(dataset.RasterYSize, RASTER_PREVIEW_SIZE)

    if dataset.RasterCount >= 3:
        channels = [
            dataset.GetRasterBand(index).ReadAsArray(
                buf_xsize=width, buf_ysize=height
            )
            for index in (1, 2, 3)
        ]
        image = np.dstack([normalize_channel(channel) for channel in channels])
        figure = px.imshow(image, origin="upper", title="Composição RGB (bandas 1–3)")
    else:
        band = dataset.GetRasterBand(1)
        array = band.ReadAsArray(buf_xsize=width, buf_ysize=height).astype(float)
        nodata = band.GetNoDataValue()
        if nodata is not None:
            array[array == nodata] = np.nan
        figure = px.imshow(
            array,
            origin="upper",
            color_continuous_scale="Viridis",
            title="Banda 1",
            labels={"color": "valor"},
        )

    figure.update_layout(
        template="plotly_white",
        margin={"l": 30, "r": 20, "t": 55, "b": 30},
        coloraxis_colorbar={"thickness": 12},
    )
    figure.update_xaxes(title="coluna")
    figure.update_yaxes(title="linha")
    return figure


def normalize_channel(array: np.ndarray) -> np.ndarray:
    values = np.asarray(array, dtype=float)
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return np.zeros(values.shape, dtype=np.uint8)
    low, high = np.percentile(finite, (2, 98))
    if high <= low:
        return np.zeros(values.shape, dtype=np.uint8)
    scaled = np.clip((values - low) / (high - low), 0, 1)
    return (scaled * 255).astype(np.uint8)


def inspect_vector(
    dataset,
    preview_feature_limit: int = MAX_VECTOR_FEATURES,
) -> DatasetResult:
    layer_summaries = []
    table_rows: list[dict[str, Any]] = []
    feature_collection = {"type": "FeatureCollection", "features": []}
    total_features = 0
    first_srs_name = None

    for layer_index in range(dataset.GetLayerCount()):
        layer = dataset.GetLayerByIndex(layer_index)
        layer_definition = layer.GetLayerDefn()
        fields = [
            layer_definition.GetFieldDefn(index).GetName()
            for index in range(layer_definition.GetFieldCount())
        ]
        count = layer.GetFeatureCount()
        total_features += max(count, 0)
        spatial_ref = layer.GetSpatialRef()
        if spatial_ref and first_srs_name is None:
            first_srs_name = spatial_ref.GetName()

        layer_summaries.append(
            {
                "name": layer.GetName(),
                "featureCount": count,
                "geometryType": ogr.GeometryTypeToName(layer.GetGeomType()),
                "fields": fields,
                "extent": layer.GetExtent(can_return_null=True),
                "srs": spatial_ref.ExportToWkt() if spatial_ref else None,
            }
        )

        transform = coordinate_transform_to_wgs84(spatial_ref)
        layer.ResetReading()
        for feature in layer:
            if len(feature_collection["features"]) < preview_feature_limit:
                feature_collection["features"].append(
                    feature_to_geojson(feature, transform, layer.GetName())
                )
            if len(table_rows) < MAX_TABLE_ROWS:
                row = {"camada": layer.GetName(), "fid": feature.GetFID()}
                row.update({field: feature.GetField(field) for field in fields})
                table_rows.append(row)

    metadata = {
        "driverShortName": dataset.GetDriver().ShortName,
        "description": dataset.GetDescription(),
        "layerCount": dataset.GetLayerCount(),
        "layers": layer_summaries,
        "previewFeatureLimit": preview_feature_limit,
    }
    figure = vector_figure(feature_collection)
    columns = list(dict.fromkeys(key for row in table_rows for key in row))

    return DatasetResult(
        kind="Vetor",
        driver=dataset.GetDriver().ShortName,
        dimensions=f"{dataset.GetLayerCount()} camada(s) · {total_features} feição(ões)",
        srs_name=first_srs_name,
        metadata=metadata,
        figure=figure,
        table_rows=table_rows,
        table_columns=columns,
    )


def vector_features(
    dataset,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    features = []
    for layer_index in range(dataset.GetLayerCount()):
        layer = dataset.GetLayerByIndex(layer_index)
        transform = coordinate_transform_to_wgs84(layer.GetSpatialRef())
        layer.ResetReading()
        for feature in layer:
            if limit is not None and len(features) >= limit:
                return features
            features.append(feature_to_geojson(feature, transform, layer.GetName()))
    return features


def vector_dataset_summary(dataset) -> dict[str, Any]:
    return {
        "driverShortName": dataset.GetDriver().ShortName,
        "description": dataset.GetDescription(),
        "layerCount": dataset.GetLayerCount(),
        "layers": [
            {
                "name": dataset.GetLayerByIndex(index).GetName(),
                "featureCount": dataset.GetLayerByIndex(index).GetFeatureCount(),
                "geometryType": ogr.GeometryTypeToName(
                    dataset.GetLayerByIndex(index).GetGeomType()
                ),
            }
            for index in range(dataset.GetLayerCount())
        ],
    }


def has_polygon_geometry(features: list[dict[str, Any]]) -> bool:
    polygon_types = {"Polygon", "MultiPolygon"}
    for feature in features:
        for geometry_type, _ in geometry_parts(feature.get("geometry") or {}):
            if geometry_type in polygon_types:
                return True
    return False


def combined_vector_figure(
    address_features: list[dict[str, Any]],
    polygon_features: list[dict[str, Any]],
) -> go.Figure:
    all_features = [
        feature
        for feature in [*polygon_features, *address_features]
        if feature.get("geometry") is not None
    ]
    view_features = [
        feature
        for feature in address_features
        if feature.get("geometry") is not None
    ] or all_features
    center, zoom = map_view(view_features)
    figure = go.Figure()

    polygon_collection = {
        "type": "FeatureCollection",
        "features": [
            feature
            for feature in polygon_features
            if any(
                geometry_type in {"Polygon", "MultiPolygon"}
                for geometry_type, _ in geometry_parts(feature.get("geometry") or {})
            )
        ],
    }
    for index, feature in enumerate(polygon_collection["features"]):
        feature["properties"]["_preview_id"] = f"polygon-{index}"
    if polygon_collection["features"]:
        figure.add_trace(
            go.Choroplethmap(
                locations=[
                    feature["properties"]["_preview_id"]
                    for feature in polygon_collection["features"]
                ],
                z=[1] * len(polygon_collection["features"]),
                geojson=polygon_collection,
                featureidkey="properties._preview_id",
                colorscale=[[0, "#ef8354"], [1, "#ef8354"]],
                marker={"opacity": 0.32, "line": {"width": 1, "color": "#b84f24"}},
                showscale=False,
                name="Polígonos",
                hoverinfo="skip",
            )
        )

    road_features = [
        feature
        for feature in polygon_features
        if feature.get("properties", {}).get("_context_type") == "road"
    ]
    if road_features:
        road_longitudes: list[float | None] = []
        road_latitudes: list[float | None] = []
        road_labels: list[str | None] = []
        for feature in road_features:
            longitudes, latitudes, labels = flatten_coordinates([feature])
            road_longitudes.extend(longitudes)
            road_latitudes.extend(latitudes)
            road_labels.extend(labels)
        figure.add_trace(
            go.Scattermap(
                lon=road_longitudes,
                lat=road_latitudes,
                mode="lines",
                line={"width": 1, "color": "rgba(17,17,17,0.68)"},
                text=road_labels,
                name="Ruas",
                hovertemplate="%{text}<extra></extra>",
            )
        )

    primary_polygons = [
        feature
        for feature in address_features
        if any(
            geometry_type in {"Polygon", "MultiPolygon"}
            for geometry_type, _ in geometry_parts(feature.get("geometry") or {})
        )
    ]
    for index, feature in enumerate(primary_polygons):
        feature["properties"]["_primary_id"] = f"primary-{index}"
    if primary_polygons:
        primary_collection = {
            "type": "FeatureCollection",
            "features": primary_polygons,
        }
        figure.add_trace(
            go.Choroplethmap(
                locations=[
                    feature["properties"]["_primary_id"]
                    for feature in primary_polygons
                ],
                z=[1] * len(primary_polygons),
                geojson=primary_collection,
                featureidkey="properties._primary_id",
                customdata=[
                    feature_click_data(feature) for feature in primary_polygons
                ],
                colorscale=[[0, "#111111"], [1, "#111111"]],
                marker={"opacity": 0.18, "line": {"width": 2, "color": "#111111"}},
                showscale=False,
                name="Objetos principais",
                hovertemplate="Clique para verificar<extra></extra>",
            )
        )

    point_features = [
        feature
        for feature in address_features
        if any(
            geometry_type in {"Point", "MultiPoint"}
            for geometry_type, _ in geometry_parts(feature.get("geometry") or {})
        )
    ]
    if point_features:
        longitudes, latitudes, labels = flatten_coordinates(point_features)
        figure.add_trace(
            go.Scattermap(
                lon=longitudes,
                lat=latitudes,
                customdata=map_click_data(longitudes, latitudes),
                mode="markers",
                marker={"size": 6, "color": "#111111", "opacity": 0.9},
                selected={"marker": {"size": 9, "color": "#111111", "opacity": 1}},
                unselected={"marker": {"opacity": 0.7}},
                text=labels,
                name="Endereços",
                hovertemplate="%{text}<extra></extra>",
            )
        )

    line_features = [
        feature
        for feature in address_features
        if any(
            geometry_type in {"LineString", "MultiLineString"}
            for geometry_type, _ in geometry_parts(feature.get("geometry") or {})
        )
    ]
    if line_features:
        line_longitudes: list[float | None] = []
        line_latitudes: list[float | None] = []
        line_labels: list[str | None] = []
        line_click_data: list[list[str | float] | None] = []
        for feature in line_features:
            longitudes, latitudes, labels = flatten_coordinates([feature])
            click_data = feature_click_data(feature)
            line_longitudes.extend(longitudes)
            line_latitudes.extend(latitudes)
            line_labels.extend(labels)
            line_click_data.extend(
                click_data if longitude is not None else None
                for longitude in longitudes
            )
        figure.add_trace(
            go.Scattermap(
                lon=line_longitudes,
                lat=line_latitudes,
                customdata=line_click_data,
                mode="lines",
                line={"width": 4, "color": "#111111"},
                text=line_labels,
                name="Objetos principais",
                hovertemplate="%{text}<extra></extra>",
            )
        )

    figure.update_layout(
        map={"style": "carto-positron", "center": center, "zoom": zoom},
        template="plotly_white",
        margin={"l": 0, "r": 0, "t": 20, "b": 0},
        height=720,
        clickmode="event+select",
        legend={"orientation": "h", "x": 0.01, "y": 0.99},
    )
    return figure


def coordinate_transform_to_wgs84(source):
    if source is None:
        return None
    source = source.Clone()
    target = osr.SpatialReference()
    target.ImportFromEPSG(4326)
    source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    target.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return osr.CoordinateTransformation(source, target)


def feature_to_geojson(feature, transform, layer_name: str) -> dict[str, Any]:
    geometry = feature.GetGeometryRef()
    geometry_json = None
    selection_point = None
    if geometry is not None:
        geometry = geometry.Clone()
        if transform is not None:
            geometry.Transform(transform)
        selection_point = representative_point(geometry)
        geometry_json = json.loads(geometry.ExportToJson())

    properties = {
        feature.GetFieldDefnRef(index).GetName(): feature.GetField(index)
        for index in range(feature.GetFieldCount())
    }
    properties["_layer"] = layer_name
    if selection_point is not None:
        properties["_selection_lon"] = selection_point[0]
        properties["_selection_lat"] = selection_point[1]
    return {
        "type": "Feature",
        "id": feature.GetFID(),
        "properties": properties,
        "geometry": geometry_json,
    }


def representative_point(geometry) -> tuple[float, float] | None:
    if geometry is None or geometry.IsEmpty():
        return None
    geometry_type = ogr.GT_Flatten(geometry.GetGeometryType())
    try:
        if geometry_type in (ogr.wkbPolygon, ogr.wkbMultiPolygon):
            point = geometry.PointOnSurface()
        elif geometry_type == ogr.wkbPoint:
            point = geometry
        else:
            point = geometry.Centroid()
    except RuntimeError:
        point = geometry.Centroid()
    if point is None or point.IsEmpty():
        return None
    return float(point.GetX()), float(point.GetY())


def feature_click_data(feature: dict[str, Any]) -> list[str | float] | None:
    properties = feature.get("properties") or {}
    longitude = properties.get("_selection_lon")
    latitude = properties.get("_selection_lat")
    if longitude is None or latitude is None:
        return None
    return ["address", float(latitude), float(longitude)]


def vector_figure(feature_collection: dict[str, Any]) -> go.Figure:
    features = [
        feature
        for feature in feature_collection["features"]
        if feature.get("geometry") is not None
    ]
    if not features:
        figure = go.Figure()
        figure.add_annotation(text="Sem geometrias para visualizar", showarrow=False)
        return figure

    geometry_types = {feature["geometry"]["type"] for feature in features}
    center, zoom = map_view(features)
    if geometry_types <= {"Polygon", "MultiPolygon"}:
        for index, feature in enumerate(features):
            feature["properties"]["_preview_id"] = str(index)
        figure = go.Figure(
            go.Choroplethmap(
                locations=[str(index) for index in range(len(features))],
                z=[1] * len(features),
                geojson=feature_collection,
                featureidkey="properties._preview_id",
                colorscale=[[0, "#1f6f5c"], [1, "#1f6f5c"]],
                marker={"opacity": 0.55, "line": {"width": 1, "color": "#164b40"}},
                showscale=False,
                customdata=[feature_click_data(feature) for feature in features],
                hovertemplate="%{location}<extra></extra>",
            )
        )
        figure.update_layout(
            map={"style": "carto-positron", "center": center, "zoom": zoom}
        )
    else:
        longitudes, latitudes, labels = flatten_coordinates(features)
        points_only = geometry_types <= {"Point", "MultiPoint"}
        figure = go.Figure(
            go.Scattermap(
                lon=longitudes,
                lat=latitudes,
                customdata=(
                    map_click_data(longitudes, latitudes) if points_only else None
                ),
                mode="markers" if points_only else "lines+markers",
                marker={
                    "size": 8 if points_only else 6,
                    "color": "#ef8354",
                    "opacity": 0.8,
                },
                line={"width": 2, "color": "#1f6f5c"},
                text=labels,
                hovertemplate="%{text}<extra></extra>",
            )
        )
        figure.update_layout(
            map={"style": "carto-positron", "center": center, "zoom": zoom}
        )

    figure.update_layout(
        template="plotly_white",
        margin={"l": 0, "r": 0, "t": 20, "b": 0},
        height=720,
    )
    return figure


def map_click_data(
    longitudes: list[float | None],
    latitudes: list[float | None],
) -> list[list[str | float | None]]:
    return [
        ["address", latitude, longitude]
        if longitude is not None and latitude is not None
        else ["separator", None, None]
        for longitude, latitude in zip(longitudes, latitudes)
    ]


def map_view(
    features: list[dict[str, Any]],
) -> tuple[dict[str, float], float]:
    coordinates: list[tuple[float, float]] = []

    def collect_coordinates(value):
        if (
            isinstance(value, (list, tuple))
            and len(value) >= 2
            and isinstance(value[0], (int, float))
            and isinstance(value[1], (int, float))
        ):
            longitude, latitude = float(value[0]), float(value[1])
            if math.isfinite(longitude) and math.isfinite(latitude):
                coordinates.append((longitude, latitude))
            return
        if isinstance(value, (list, tuple)):
            for child in value:
                collect_coordinates(child)

    for feature in features:
        for _, geometry_coordinates in geometry_parts(feature["geometry"]):
            collect_coordinates(geometry_coordinates)

    if not coordinates:
        return {"lon": 0.0, "lat": 0.0}, 1.0

    longitudes, latitudes = zip(*coordinates)
    min_lon, max_lon = min(longitudes), max(longitudes)
    min_lat, max_lat = min(latitudes), max(latitudes)
    center = {
        "lon": (min_lon + max_lon) / 2,
        "lat": (min_lat + max_lat) / 2,
    }

    lon_span = max(max_lon - min_lon, 1e-9)
    lat_span = max(max_lat - min_lat, 1e-9)
    lon_zoom = math.log2(360 / lon_span) - 1
    lat_zoom = math.log2(170 / lat_span) - 1
    zoom = max(1.0, min(16.0, lon_zoom, lat_zoom) + 2.0)
    return center, zoom


def geometry_parts(geometry: dict[str, Any]):
    geometry_type = geometry.get("type")
    if geometry_type == "GeometryCollection":
        for child in geometry.get("geometries", []):
            yield from geometry_parts(child)
        return

    coordinates = geometry.get("coordinates")
    if coordinates is not None:
        yield geometry_type, coordinates


def flatten_coordinates(
    features: list[dict[str, Any]],
) -> tuple[list[float | None], list[float | None], list[str | None]]:
    longitudes: list[float | None] = []
    latitudes: list[float | None] = []
    labels: list[str | None] = []

    def add_sequence(coordinates, label: str):
        for coordinate in coordinates:
            longitudes.append(coordinate[0])
            latitudes.append(coordinate[1])
            labels.append(label)
        longitudes.append(None)
        latitudes.append(None)
        labels.append(None)

    for feature in features:
        geometry = feature["geometry"]
        label = point_popup(feature["properties"])
        for geometry_type, coordinates in geometry_parts(geometry):
            if geometry_type == "Point":
                add_sequence([coordinates], label)
            elif geometry_type in {"MultiPoint", "LineString"}:
                add_sequence(coordinates, label)
            elif geometry_type == "MultiLineString":
                for line in coordinates:
                    add_sequence(line, label)
            elif geometry_type == "Polygon":
                for ring in coordinates:
                    add_sequence(ring, label)
            elif geometry_type == "MultiPolygon":
                for polygon in coordinates:
                    for ring in polygon:
                        add_sequence(ring, label)

    return longitudes, latitudes, labels


def point_popup(properties: dict[str, Any]) -> str:
    normalized = {str(key).casefold(): value for key, value in properties.items()}

    def first_value(*names: str):
        for name in names:
            value = normalized.get(name.casefold())
            if value not in (None, ""):
                return value
        return None

    street = first_value("street_name", "street", "road", "rua")
    port_number = first_value(
        "port_number",
        "door_number",
        "house_number",
        "housenr",
        "number",
    )
    number_suffix = first_value("housenr_add", "number_suffix")
    zip_code = first_value("zip_code", "zipcode", "postal_code", "postcode", "cep")

    if port_number is not None and number_suffix is not None:
        port_number = f"{port_number}{number_suffix}"

    rows = [
        ("Street", street),
        ("Port number", port_number),
        ("ZIP code", zip_code),
    ]
    visible_rows = [
        f"<b>{label}:</b> {html.escape(str(value))}"
        for label, value in rows
        if value is not None
    ]
    if visible_rows:
        return "<br>".join(visible_rows)

    layer = properties.get("_layer", "feição")
    return html.escape(str(layer))
