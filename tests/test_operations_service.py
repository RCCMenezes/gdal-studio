import base64
import json
from pathlib import Path
import zipfile

import numpy as np
import pytest
import pyarrow.parquet as pq
from osgeo import gdal, ogr, osr

from operations_service import (
    geoparquet_type,
    raster_calculate,
    raster_clip,
    raster_convert,
    raster_mosaic,
    raster_reproject,
    spectral_composite,
    vector_clip,
    vector_convert,
    vector_filter,
    vector_reproject,
)


def encoded(path: Path) -> str:
    return (
        "data:application/octet-stream;base64,"
        + base64.b64encode(path.read_bytes()).decode()
    )


def create_vector(path: Path):
    driver = ogr.GetDriverByName("GPKG")
    dataset = driver.CreateDataSource(str(path))
    spatial_ref = osr.SpatialReference()
    spatial_ref.ImportFromEPSG(4326)
    layer = dataset.CreateLayer("places", spatial_ref, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("category", ogr.OFTString))
    for category, west in (("keep", 0.0), ("drop", 2.0)):
        ring = ogr.Geometry(ogr.wkbLinearRing)
        for x, y in (
            (west, 0.0),
            (west + 1.0, 0.0),
            (west + 1.0, 1.0),
            (west, 1.0),
            (west, 0.0),
        ):
            ring.AddPoint_2D(x, y)
        polygon = ogr.Geometry(ogr.wkbPolygon)
        polygon.AddGeometry(ring)
        feature = ogr.Feature(layer.GetLayerDefn())
        feature.SetField("category", category)
        feature.SetGeometry(polygon)
        layer.CreateFeature(feature)
    dataset = None


def create_raster(path: Path, value: int, size: int = 20, origin_x: float = 0):
    driver = gdal.GetDriverByName("GTiff")
    dataset = driver.Create(str(path), size, size, 1, gdal.GDT_UInt16)
    dataset.SetGeoTransform((origin_x, 0.1, 0, 2, 0, -0.1))
    spatial_ref = osr.SpatialReference()
    spatial_ref.ImportFromEPSG(4326)
    dataset.SetProjection(spatial_ref.ExportToWkt())
    dataset.GetRasterBand(1).WriteArray(
        np.full((size, size), value, dtype=np.uint16)
    )
    dataset = None


def test_vector_filter_exports_only_matching_features(tmp_path: Path):
    source = tmp_path / "places.gpkg"
    create_vector(source)
    result = vector_filter(
        encoded(source),
        source.name,
        "category = 'keep'",
        "GPKG",
    )
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    dataset = gdal.OpenEx(str(output), gdal.OF_VECTOR)
    assert dataset.GetLayerByIndex(0).GetFeatureCount() == 1


def test_vector_convert_exports_geojson(tmp_path: Path):
    source = tmp_path / "places.gpkg"
    create_vector(source)
    result = vector_convert(encoded(source), source.name, "GeoJSON")
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    dataset = gdal.OpenEx(str(output), gdal.OF_VECTOR)
    assert dataset.GetDriver().ShortName == "GeoJSON"
    assert dataset.GetLayerByIndex(0).GetFeatureCount() == 2


def test_vector_convert_exports_shapefile_zip(tmp_path: Path):
    source = tmp_path / "places.gpkg"
    create_vector(source)
    result = vector_convert(encoded(source), source.name, "ESRI Shapefile")
    assert result.filename == "converted.zip"
    archive = tmp_path / result.filename
    archive.write_bytes(result.content)
    with zipfile.ZipFile(archive) as bundle:
        names = set(bundle.namelist())
    assert "converted.shp" in names
    assert "converted.dbf" in names
    assert "converted.shx" in names


def test_vector_convert_exports_geoparquet_metadata(tmp_path: Path):
    source = tmp_path / "places.gpkg"
    create_vector(source)
    result = vector_convert(encoded(source), source.name, "Parquet")
    assert result.filename == "converted.parquet"
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    table = pq.read_table(output)
    geo = json.loads(table.schema.metadata[b"geo"])
    assert geo["primary_column"] == "geometry"
    assert geo["columns"]["geometry"]["encoding"] == "WKB"
    assert geo["columns"]["geometry"]["geometry_types"] == ["Polygon"]
    assert geo["columns"]["geometry"]["crs"]["id"] == {"authority": "EPSG", "code": 4326}
    assert table.num_rows == 2


def test_raster_clip_uses_vector_mask(tmp_path: Path):
    raster = tmp_path / "source.tif"
    mask = tmp_path / "mask.gpkg"
    create_raster(raster, 10)
    create_vector(mask)
    result = raster_clip(
        encoded(raster),
        raster.name,
        encoded(mask),
        mask.name,
    )
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    dataset = gdal.Open(str(output))
    assert dataset.RasterXSize < 40
    assert dataset.RasterYSize <= 20
    assert dataset.RasterCount == 1


def test_vector_reproject_changes_output_crs(tmp_path: Path):
    source = tmp_path / "places.gpkg"
    create_vector(source)
    result = vector_reproject(
        encoded(source),
        source.name,
        "EPSG:3857",
        "GPKG",
    )
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    dataset = gdal.OpenEx(str(output), gdal.OF_VECTOR)
    spatial_ref = dataset.GetLayerByIndex(0).GetSpatialRef()
    assert spatial_ref.GetAuthorityCode(None) == "3857"


def test_vector_clip_uses_mask_geometry(tmp_path: Path):
    source = tmp_path / "places.gpkg"
    mask = tmp_path / "mask.gpkg"
    create_vector(source)
    create_vector(mask)
    result = vector_clip(
        encoded(source),
        source.name,
        encoded(mask),
        mask.name,
        "GPKG",
    )
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    dataset = gdal.OpenEx(str(output), gdal.OF_VECTOR)
    assert dataset.GetLayerByIndex(0).GetFeatureCount() >= 1


def test_raster_reproject_changes_output_crs(tmp_path: Path):
    source = tmp_path / "source.tif"
    create_raster(source, 10)
    result = raster_reproject(
        encoded(source),
        source.name,
        "EPSG:3857",
        None,
        "bilinear",
    )
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    dataset = gdal.Open(str(output))
    spatial_ref = dataset.GetSpatialRef()
    assert spatial_ref.GetAuthorityCode(None) == "3857"


def test_raster_convert_creates_cloud_optimized_geotiff(tmp_path: Path):
    source = tmp_path / "source.tif"
    create_raster(source, 10)
    result = raster_convert(encoded(source), source.name, "COG")
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    dataset = gdal.Open(str(output))
    assert dataset.RasterXSize == 20
    assert dataset.GetMetadataItem("LAYOUT", "IMAGE_STRUCTURE") == "COG"


def test_raster_mosaic_combines_adjacent_rasters(tmp_path: Path):
    west = tmp_path / "west.tif"
    east = tmp_path / "east.tif"
    create_raster(west, 10, origin_x=0)
    create_raster(east, 20, origin_x=2)
    result = raster_mosaic(
        [encoded(west), encoded(east)],
        [west.name, east.name],
        "GTiff",
        "near",
    )
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    dataset = gdal.Open(str(output))
    assert dataset.RasterXSize == 40
    values = dataset.GetRasterBand(1).ReadAsArray()
    assert values[0, 0] == 10
    assert values[0, -1] == 20


def test_raster_calculate_normalized_difference(tmp_path: Path):
    raster_a = tmp_path / "a.tif"
    raster_b = tmp_path / "b.tif"
    create_raster(raster_a, 6)
    create_raster(raster_b, 2)
    result = raster_calculate(
        encoded(raster_a),
        raster_a.name,
        encoded(raster_b),
        raster_b.name,
        "normalized_difference",
    )
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    dataset = gdal.Open(str(output))
    values = dataset.GetRasterBand(1).ReadAsArray()
    assert np.isclose(values[0, 0], 0.5)


def test_spectral_composite_stacks_preset_bands_in_rgb_order(tmp_path: Path):
    paths = []
    for band, value in (("B02", 2), ("B03", 3), ("B04", 4)):
        path = tmp_path / f"S2_TILE_{band}_10m.tif"
        create_raster(path, value)
        paths.append(path)
    result = spectral_composite(
        [encoded(path) for path in paths],
        [path.name for path in paths],
        "sentinel_true",
    )
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    dataset = gdal.Open(str(output))
    assert dataset.RasterCount == 3
    assert dataset.GetRasterBand(1).ReadAsArray()[0, 0] == 4
    assert dataset.GetRasterBand(2).ReadAsArray()[0, 0] == 3
    assert dataset.GetRasterBand(3).ReadAsArray()[0, 0] == 2


def test_geoparquet_type_follows_the_specification():
    cases = {
        "LINESTRING (0 0, 1 1)": "LineString",
        "MULTIPOLYGON (((0 0, 1 0, 1 1, 0 0)))": "MultiPolygon",
        "POINT Z (0 0 5)": "Point Z",
    }
    for wkt, expected in cases.items():
        assert geoparquet_type(ogr.CreateGeometryFromWkt(wkt)) == expected


@pytest.mark.parametrize(
    ("calculation", "expected"),
    [
        ("add", 300),
        ("subtract", 100),
        ("multiply", 20000),
        ("ratio", 2),
        ("normalized_difference", 1 / 3),
    ],
)
def test_raster_calculate_does_not_overflow_8_bit_images(tmp_path, calculation, expected):
    paths = []
    for name, value in (("a.tif", 200), ("b.tif", 100)):
        path = tmp_path / name
        dataset = gdal.GetDriverByName("GTiff").Create(str(path), 4, 4, 1, gdal.GDT_Byte)
        dataset.SetGeoTransform((0, 1, 0, 0, 0, -1))
        dataset.GetRasterBand(1).Fill(value)
        dataset = None
        paths.append(path)
    result = raster_calculate(
        encoded(paths[0]), "a.tif", encoded(paths[1]), "b.tif", calculation
    )
    output = tmp_path / result.filename
    output.write_bytes(result.content)
    dataset = gdal.Open(str(output))
    values = dataset.ReadAsArray()
    dataset = None
    assert values == pytest.approx(expected)
