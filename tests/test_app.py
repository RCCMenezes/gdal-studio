from pathlib import Path

from dash import no_update

from app import (
    cache_analysis_downloads,
    get_cached_analysis_downloads,
    select_map_point,
    verification_links,
)


def address_click(latitude=38.72, longitude=-9.14):
    return {
        "points": [
            {
                "customdata": ["address", latitude, longitude],
            }
        ]
    }


def test_verification_links_build_requested_urls():
    latitude, longitude, google, apple = verification_links(address_click())
    assert latitude == 38.72
    assert longitude == -9.14
    assert google == (
        "https://www.google.com/maps/@?api=1&map_action=pano"
        "&viewpoint=38.7200000,-9.1400000"
    )
    assert apple == (
        "https://maps.apple.com/place?"
        "coordinate=38.7200000,-9.1400000"
    )


def test_polygon_click_does_not_enable_links():
    click = {"points": [{"location": "polygon-1"}]}
    assert verification_links(click) is None
    assert select_map_point(click) == (no_update, no_update, no_update)


def test_verification_links_accept_plotly_lat_lon_event():
    click = {"points": [{"lat": 50.9467223, "lon": 13.6709465}]}
    links = verification_links(click)
    assert links[2].endswith("viewpoint=50.9467223,13.6709465")
    assert links[3].endswith("coordinate=50.9467223,13.6709465")


def test_verification_links_falls_back_to_figure_point_index():
    click = {"points": [{"curveNumber": 1, "pointNumber": 0}]}
    figure = {
        "data": [
            {"type": "choroplethmap"},
            {
                "type": "scattermap",
                "lat": [50.9467223],
                "lon": [13.6709465],
                "customdata": [["address", 50.9467223, 13.6709465]],
            },
        ]
    }
    links = verification_links(click, figure)
    assert links[2].endswith("viewpoint=50.9467223,13.6709465")


def test_verification_links_accept_polygon_customdata():
    click = {
        "points": [
            {
                "customdata": ["address", 38.8123456, -9.1234567],
                "location": "primary-0",
            }
        ]
    }
    links = verification_links(click)
    assert links[2].endswith("viewpoint=38.8123456,-9.1234567")


def test_analysis_download_cache_uses_small_server_token():
    layers = {
        "overview": {
            "addresses": [
                {
                    "type": "Feature",
                    "properties": {"id": 1},
                    "geometry": {"type": "Point", "coordinates": [-9.14, 38.72]},
                }
            ]
        }
    }
    token = cache_analysis_downloads(layers)
    assert isinstance(token, str)
    assert len(token) == 32
    assert get_cached_analysis_downloads(token) == layers
