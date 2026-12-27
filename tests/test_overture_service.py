from osgeo import ogr

from overture_service import overture_row_to_feature


def geometry_wkb(wkt: str) -> bytes:
    return bytes(ogr.CreateGeometryFromWkt(wkt).ExportToWkb())


def test_overture_building_becomes_polygon_context():
    feature = overture_row_to_feature(
        {
            "id": "building-1",
            "names": {"primary": "Building"},
            "geometry": geometry_wkb(
                "POLYGON ((0 0, 1 0, 1 1, 0 1, 0 0))"
            ),
        },
        "building",
    )
    assert feature["geometry"]["type"] == "Polygon"
    assert feature["properties"]["_context_type"] == "building"
    assert feature["properties"]["_source"] == "Overture Maps"


def test_overture_road_segment_becomes_line_context():
    feature = overture_row_to_feature(
        {
            "id": "segment-1",
            "names": {"primary": "Main Street"},
            "subtype": "road",
            "class": "residential",
            "geometry": geometry_wkb("LINESTRING (0 0, 1 1)"),
        },
        "segment",
    )
    assert feature["geometry"]["type"] == "LineString"
    assert feature["properties"]["_context_type"] == "road"


def test_overture_non_road_segment_is_ignored():
    feature = overture_row_to_feature(
        {
            "id": "segment-2",
            "subtype": "rail",
            "geometry": geometry_wkb("LINESTRING (0 0, 1 1)"),
        },
        "segment",
    )
    assert feature is None
