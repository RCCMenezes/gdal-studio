import pytest

from osm_service import (
    feature_bbox,
    overpass_building_query,
    overpass_to_features,
    validate_bbox,
)


def test_feature_bbox_adds_padding_around_points():
    features = [
        {"geometry": {"type": "Point", "coordinates": [13.62, 50.93]}},
        {"geometry": {"type": "Point", "coordinates": [13.70, 50.97]}},
    ]
    south, west, north, east = feature_bbox(features)
    assert south < 50.93
    assert west < 13.62
    assert north > 50.97
    assert east > 13.70


def test_large_bbox_is_rejected():
    with pytest.raises(ValueError, match="grande demais"):
        validate_bbox((38.0, -10.0, 39.0, -8.0))


def test_query_requests_osm_buildings_with_geometry():
    query = overpass_building_query((50.0, 13.0, 50.1, 13.1))
    assert 'way["building"]' in query
    assert 'relation["building"]' in query
    assert 'way["highway"]' in query
    assert "out tags geom" in query


def test_overpass_way_becomes_geojson_polygon():
    document = {
        "elements": [
            {
                "type": "way",
                "id": 10,
                "tags": {"building": "yes"},
                "geometry": [
                    {"lon": 13.0, "lat": 50.0},
                    {"lon": 13.1, "lat": 50.0},
                    {"lon": 13.1, "lat": 50.1},
                ],
            }
        ]
    }
    features = overpass_to_features(document)
    assert len(features) == 1
    assert features[0]["geometry"]["type"] == "Polygon"
    ring = features[0]["geometry"]["coordinates"][0]
    assert ring[0] == ring[-1]


def test_overpass_highway_becomes_geojson_line():
    document = {
        "elements": [
            {
                "type": "way",
                "id": 20,
                "tags": {"highway": "residential", "name": "Main Street"},
                "geometry": [
                    {"lon": 13.0, "lat": 50.0},
                    {"lon": 13.1, "lat": 50.1},
                ],
            }
        ]
    }
    features = overpass_to_features(document)
    assert len(features) == 1
    assert features[0]["geometry"]["type"] == "LineString"
    assert features[0]["properties"]["_context_type"] == "road"
