import base64
from pathlib import Path
import zipfile

import numpy as np
import pytest

from gdal_service import (
    GDAL_AVAILABLE,
    decode_upload,
    combined_vector_figure,
    export_feature_groups_gpkg,
    flatten_coordinates,
    build_geometry_grid_index,
    grid_candidates,
    inspect_upload,
    inspect_uploads_with_osm,
    map_view,
    map_click_data,
    normalize_channel,
    point_popup,
    representative_point,
    set_map_layers,
    safe_extract_zip,
    safe_filename,
    select_uploaded_dataset,
    spatial_address_building_sets,
    vector_figure,
)
from api_catalog import (
    filter_catalog,
    installed_algorithm_catalog,
    installed_python_utility_catalog,
)

if GDAL_AVAILABLE:
    from osgeo import ogr, osr


def encoded(payload: bytes) -> str:
    return "data:application/octet-stream;base64," + base64.b64encode(payload).decode()


def test_decode_upload():
    assert decode_upload(encoded(b"gdal")) == b"gdal"


def test_safe_filename_removes_directories():
    assert safe_filename("../../map.geojson") == "map.geojson"


def test_safe_filename_rejects_unknown_extension():
    with pytest.raises(ValueError, match="não suportado"):
        safe_filename("notes.txt")


def test_zip_path_traversal_is_rejected(tmp_path: Path):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("../outside.geojson", "{}")

    with pytest.raises(ValueError, match="inseguros"):
        safe_extract_zip(archive, tmp_path / "output")


def test_normalize_channel_uses_percentile_stretch():
    result = normalize_channel(np.array([[0, 5], [10, 20]], dtype=float))
    assert result.dtype == np.uint8
    assert result.min() == 0
    assert result.max() == 255


def test_catalog_can_filter_gdal_operations():
    rows = filter_catalog("Raster", "reproject")
    assert [row["function"] for row in rows] == ["reproject"]


def test_installed_algorithm_catalog_is_split_by_raster_and_vector():
    rows = installed_algorithm_catalog()
    assert {"Raster", "Vetor"} <= {row["category"] for row in rows}
    assert any(row["function"] == "filter" for row in rows)
    assert any(row["function"] == "mosaic" for row in rows)


def test_python_utilities_are_added_to_raster_and_vector_catalog():
    rows = installed_python_utility_catalog()
    assert any(row["function"] == "gdal_calc" for row in rows)
    assert any(row["function"] == "ogrmerge" for row in rows)
    assert {"Raster", "Vetor"} <= {row["category"] for row in rows}


def test_standalone_shapefile_is_rejected_with_clear_message(tmp_path: Path):
    shapefile = tmp_path / "places.shp"
    shapefile.touch()
    with pytest.raises(ValueError, match="Shapefile incompleto"):
        select_uploaded_dataset([shapefile], tmp_path)


def test_complete_shapefile_components_select_shp(tmp_path: Path):
    paths = []
    for extension in (".shp", ".dbf", ".shx", ".prj"):
        path = tmp_path / f"places{extension}"
        path.touch()
        paths.append(path)
    assert select_uploaded_dataset(paths, tmp_path).suffix == ".shp"


@pytest.mark.skipif(not GDAL_AVAILABLE, reason="GDAL não instalado")
def test_csv_with_lon_lat_is_detected_as_point_vector():
    payload = (
        "street_name;port_number;longitude;latitude\n"
        "Rua Central;10;-9.1400;38.7200\n"
        "Rua Norte;12;-9.1300;38.7300\n"
    ).encode()
    result = inspect_upload(encoded(payload), "addresses.csv")
    assert result.kind == "Vetor"
    assert result.driver == "GPKG"
    assert result.table_rows[0]["street_name"] == "Rua Central"
    assert result.figure.layout.map.center.lon == pytest.approx(-9.135)


@pytest.mark.skipif(not GDAL_AVAILABLE, reason="GDAL não instalado")
def test_csv_without_coordinates_has_clear_error():
    payload = "street_name;zip_code\nRua Central;1000-001\n".encode()
    with pytest.raises(ValueError, match="longitude/latitude"):
        inspect_upload(encoded(payload), "addresses.csv")


@pytest.mark.skipif(not GDAL_AVAILABLE, reason="GDAL não instalado")
def test_geopackage_upload_is_detected_as_vector(tmp_path: Path):
    path = tmp_path / "places.gpkg"
    driver = ogr.GetDriverByName("GPKG")
    dataset = driver.CreateDataSource(str(path))
    spatial_ref = osr.SpatialReference()
    spatial_ref.ImportFromEPSG(4326)
    layer = dataset.CreateLayer("places", spatial_ref, ogr.wkbPoint)
    layer.CreateField(ogr.FieldDefn("name", ogr.OFTString))

    feature = ogr.Feature(layer.GetLayerDefn())
    feature.SetField("name", "Lisboa")
    geometry = ogr.Geometry(ogr.wkbPoint)
    geometry.AddPoint_2D(-9.14, 38.72)
    feature.SetGeometry(geometry)
    layer.CreateFeature(feature)
    dataset = None

    result = inspect_upload(encoded(path.read_bytes()), path.name)

    assert result.kind == "Vetor"
    assert result.driver == "GPKG"
    assert result.table_rows[0]["name"] == "Lisboa"


def test_map_view_centers_and_zooms_to_features():
    features = [
        {
            "geometry": {
                "type": "Point",
                "coordinates": [13.62, 50.93],
            }
        },
        {
            "geometry": {
                "type": "Point",
                "coordinates": [13.70, 50.97],
            }
        },
    ]

    center, zoom = map_view(features)

    assert center == pytest.approx({"lon": 13.66, "lat": 50.95})
    assert zoom > 12


def test_map_view_supports_nested_vector_geometries():
    features = [
        {
            "properties": {"_layer": "mixed"},
            "geometry": {
                "type": "GeometryCollection",
                "geometries": [
                    {
                        "type": "LineString",
                        "coordinates": [[-9.2, 38.7], [-8.6, 41.2]],
                    },
                    {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [-8.0, 39.0],
                                [-7.5, 39.0],
                                [-7.5, 39.5],
                                [-8.0, 39.0],
                            ]
                        ],
                    },
                ],
            },
        }
    ]

    center, zoom = map_view(features)
    longitudes, latitudes, labels = flatten_coordinates(features)

    assert center["lon"] == pytest.approx(-8.35)
    assert center["lat"] == pytest.approx(39.95)
    assert 5 < zoom < 9
    assert -9.2 in longitudes
    assert 41.2 in latitudes
    assert "mixed" in labels


def test_polygon_map_does_not_require_pandas():
    collection = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"_layer": "area"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [-9.0, 38.0],
                            [-8.0, 38.0],
                            [-8.0, 39.0],
                            [-9.0, 38.0],
                        ]
                    ],
                },
            }
        ],
    }

    figure = vector_figure(collection)

    assert len(figure.data) == 1
    assert figure.data[0].type == "choroplethmap"
    assert figure.layout.map.center.lon == pytest.approx(-8.5)


def test_point_popup_uses_requested_fields_and_common_aliases():
    popup = point_popup(
        {
            "street_name": "Alte Straße",
            "housenr": 11,
            "housenr_add": "a",
            "zipcode": "01734",
        }
    )

    assert "<b>Street:</b> Alte Straße" in popup
    assert "<b>Port number:</b> 11a" in popup
    assert "<b>ZIP code:</b> 01734" in popup


def test_point_popup_escapes_attribute_values():
    popup = point_popup(
        {
            "street_name": "<script>alert(1)</script>",
            "port_number": 4,
            "zip_code": "1000-001",
        }
    )

    assert "<script>" not in popup
    assert "&lt;script&gt;" in popup


def test_combined_map_has_separate_point_and_polygon_layers():
    addresses = [
        {
            "type": "Feature",
            "properties": {
                "_layer": "addresses",
                "street_name": "Rua Central",
                "port_number": 10,
                "zip_code": "1000-001",
            },
            "geometry": {"type": "Point", "coordinates": [-9.14, 38.72]},
        }
    ]
    polygons = [
        {
            "type": "Feature",
            "properties": {"_layer": "buildings"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [-9.141, 38.719],
                        [-9.139, 38.719],
                        [-9.139, 38.721],
                        [-9.141, 38.719],
                    ]
                ],
            },
        }
    ]

    figure = combined_vector_figure(addresses, polygons)

    assert len(figure.data) == 2
    assert figure.data[0].type == "choroplethmap"
    assert figure.data[0].name == "Polígonos"
    assert figure.data[0].colorscale[0][1] == "#ef8354"
    assert figure.data[0].hoverinfo == "skip"
    assert figure.data[1].type == "scattermap"
    assert figure.data[1].name == "Endereços"
    assert figure.data[1].marker.color == "#111111"
    assert figure.data[1].marker.size == 6
    assert figure.data[1].customdata[0] == ["address", 38.72, -9.14]
    assert "Rua Central" in figure.data[1].text[0]


def test_map_click_data_marks_only_real_points():
    data = map_click_data([-9.14, None], [38.72, None])
    assert data[0] == ["address", 38.72, -9.14]
    assert data[1] == ["separator", None, None]


def test_spatial_sets_separate_matched_and_unmatched_features():
    addresses = [
        {
            "type": "Feature",
            "properties": {"id": "inside"},
            "geometry": {"type": "Point", "coordinates": [0.5, 0.5]},
        },
        {
            "type": "Feature",
            "properties": {"id": "outside"},
            "geometry": {"type": "Point", "coordinates": [2.0, 2.0]},
        },
    ]
    buildings = [
        {
            "type": "Feature",
            "properties": {"id": "occupied"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
            },
        },
        {
            "type": "Feature",
            "properties": {"id": "empty"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[3, 3], [4, 3], [4, 4], [3, 4], [3, 3]]],
            },
        },
    ]
    matched, unmatched, occupied, empty = spatial_address_building_sets(
        addresses, buildings
    )
    assert [feature["properties"]["id"] for feature in matched] == ["inside"]
    assert [feature["properties"]["id"] for feature in unmatched] == ["outside"]
    assert [feature["properties"]["id"] for feature in occupied] == ["occupied"]
    assert [feature["properties"]["id"] for feature in empty] == ["empty"]


@pytest.mark.skipif(not GDAL_AVAILABLE, reason="GDAL não instalado")
def test_geometry_grid_returns_only_nearby_candidates():
    first = ogr.CreateGeometryFromWkt(
        "POLYGON ((0 0, 1 0, 1 1, 0 1, 0 0))"
    )
    second = ogr.CreateGeometryFromWkt(
        "POLYGON ((10 10, 11 10, 11 11, 10 11, 10 10))"
    )
    index, bounds, grid_size = build_geometry_grid_index([first, second])
    point = ogr.CreateGeometryFromWkt("POINT (0.5 0.5)")
    candidates = grid_candidates(point, index, bounds, grid_size)
    assert 0 in candidates
    assert 1 not in candidates


def test_map_layers_can_hide_polygons_without_hiding_addresses():
    addresses = [
        {
            "type": "Feature",
            "properties": {},
            "geometry": {"type": "Point", "coordinates": [-9.14, 38.72]},
        }
    ]
    buildings = [
        {
            "type": "Feature",
            "properties": {},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [[-9.15, 38.71], [-9.13, 38.71], [-9.14, 38.73], [-9.15, 38.71]]
                ],
            },
        }
    ]
    figure = set_map_layers(
        combined_vector_figure(addresses, buildings),
        ["addresses"],
    )
    assert figure.data[0].name == "Polígonos"
    assert figure.data[0].visible is False
    assert figure.data[1].name == "Endereços"
    assert figure.data[1].visible is True


@pytest.mark.skipif(not GDAL_AVAILABLE, reason="GDAL não instalado")
def test_analysis_export_creates_multilayer_geopackage(tmp_path: Path):
    point = {
        "type": "Feature",
        "properties": {"street_name": "Rua Central", "port_number": 10},
        "geometry": {"type": "Point", "coordinates": [-9.14, 38.72]},
    }
    polygon = {
        "type": "Feature",
        "properties": {"source": "OSM"},
        "geometry": {
            "type": "Polygon",
            "coordinates": [
                [[-9.15, 38.71], [-9.13, 38.71], [-9.14, 38.73], [-9.15, 38.71]]
            ],
        },
    }
    content = export_feature_groups_gpkg(
        {"addresses": [point], "buildings": [polygon]}
    )
    path = tmp_path / "analysis.gpkg"
    path.write_bytes(content)
    dataset = ogr.Open(str(path))
    assert dataset.GetLayerCount() == 2
    assert dataset.GetLayerByName("addresses").GetFeatureCount() == 1
    assert dataset.GetLayerByName("buildings").GetFeatureCount() == 1


@pytest.mark.skipif(not GDAL_AVAILABLE, reason="GDAL não instalado")
def test_polygon_uses_internal_representative_point():
    ring = ogr.Geometry(ogr.wkbLinearRing)
    ring.AddPoint_2D(-9.2, 38.7)
    ring.AddPoint_2D(-9.0, 38.7)
    ring.AddPoint_2D(-9.0, 38.9)
    ring.AddPoint_2D(-9.2, 38.7)
    polygon = ogr.Geometry(ogr.wkbPolygon)
    polygon.AddGeometry(ring)

    longitude, latitude = representative_point(polygon)

    assert -9.2 <= longitude <= -9.0
    assert 38.7 <= latitude <= 38.9


def upload_text(text: str) -> str:
    return "data:text/csv;base64," + base64.b64encode(text.encode()).decode()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("id,lon,lat\n1,-9.13,38.72\n2,,\n", "coordenada inválida na linha 3"),
        ("x,y\n-88600,-102000\n", "fora de EPSG:4326 na linha 2"),
        ("lon,lat\n", "não contém linhas"),
    ],
)
def test_invalid_csv_reports_the_real_reason(text, message):
    with pytest.raises(ValueError, match=message):
        inspect_uploads_with_osm(upload_text(text), "pontos.csv")


def test_main_viewer_opens_raster(tmp_path: Path):
    from osgeo import gdal

    path = tmp_path / "raster.tif"
    dataset = gdal.GetDriverByName("GTiff").Create(str(path), 8, 4, 1)
    dataset.SetGeoTransform((0, 1, 0, 0, 0, -1))
    dataset.GetRasterBand(1).WriteArray(np.arange(32).reshape(4, 8))
    dataset = None
    content = "data:image/tiff;base64," + base64.b64encode(path.read_bytes()).decode()
    result = inspect_uploads_with_osm(content, path.name)
    assert result.kind == "Raster"
    assert result.dimensions.startswith("8 × 4 px")


def test_main_viewer_rejects_unknown_file():
    with pytest.raises(RuntimeError, match="not recognized"):
        inspect_uploads_with_osm(upload_text("isto não é um raster"), "falso.tif")
