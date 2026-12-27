from __future__ import annotations

from functools import lru_cache
import json
import math
from typing import Any
from urllib import error, parse, request


OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OVERPASS_TIMEOUT_SECONDS = 25
MAX_BBOX_AREA = 0.02
MAX_BBOX_SPAN = 0.2
MAX_OSM_FEATURES = 10_000


def feature_bbox(
    features: list[dict[str, Any]],
    padding_ratio: float = 0.08,
) -> tuple[float, float, float, float]:
    coordinates: list[tuple[float, float]] = []

    def collect(value):
        if (
            isinstance(value, (list, tuple))
            and len(value) >= 2
            and isinstance(value[0], (int, float))
            and isinstance(value[1], (int, float))
        ):
            lon, lat = float(value[0]), float(value[1])
            if math.isfinite(lon) and math.isfinite(lat):
                coordinates.append((lon, lat))
            return
        if isinstance(value, (list, tuple)):
            for child in value:
                collect(child)

    for feature in features:
        geometry = feature.get("geometry") or {}
        collect(geometry.get("coordinates"))

    if not coordinates:
        raise ValueError("não foi possível calcular a bbox dos pontos")

    longitudes, latitudes = zip(*coordinates)
    west, east = min(longitudes), max(longitudes)
    south, north = min(latitudes), max(latitudes)
    lon_padding = max((east - west) * padding_ratio, 0.0005)
    lat_padding = max((north - south) * padding_ratio, 0.0005)
    bbox = (
        max(-90.0, south - lat_padding),
        max(-180.0, west - lon_padding),
        min(90.0, north + lat_padding),
        min(180.0, east + lon_padding),
    )
    validate_bbox(bbox)
    return bbox


def validate_bbox(bbox: tuple[float, float, float, float]) -> None:
    south, west, north, east = bbox
    lat_span = north - south
    lon_span = east - west
    if lat_span <= 0 or lon_span <= 0:
        raise ValueError("bbox inválida")
    if lat_span > MAX_BBOX_SPAN or lon_span > MAX_BBOX_SPAN:
        raise ValueError("a área dos pontos é grande demais para consulta automática ao OSM")
    if lat_span * lon_span > MAX_BBOX_AREA:
        raise ValueError("a área dos pontos é grande demais para consulta automática ao OSM")


def overpass_context_query(
    bbox: tuple[float, float, float, float],
) -> str:
    south, west, north, east = bbox
    bounds = f"{south:.7f},{west:.7f},{north:.7f},{east:.7f}"
    return (
        f'[out:json][timeout:{OVERPASS_TIMEOUT_SECONDS}];'
        f'(way["building"]({bounds});relation["building"]({bounds});'
        f'way["highway"]({bounds}););'
        "out tags geom;"
    )


@lru_cache(maxsize=32)
def fetch_osm_context(
    rounded_bbox: tuple[float, float, float, float],
) -> list[dict[str, Any]]:
    query = overpass_context_query(rounded_bbox)
    payload = parse.urlencode({"data": query}).encode("utf-8")
    http_request = request.Request(
        OVERPASS_URL,
        data=payload,
        headers={
            "User-Agent": "GDAL-Studio/1.0 local Dash application",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with request.urlopen(
            http_request,
            timeout=OVERPASS_TIMEOUT_SECONDS + 5,
        ) as response:
            document = json.loads(response.read().decode("utf-8"))
    except (error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError("o serviço Overpass/OSM não respondeu") from exc
    return overpass_to_features(document)


def osm_context_for_features(
    features: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], tuple[float, float, float, float]]:
    bbox = feature_bbox(features)
    rounded_bbox = tuple(round(value, 6) for value in bbox)
    return fetch_osm_context(rounded_bbox), bbox


def overpass_building_query(
    bbox: tuple[float, float, float, float],
) -> str:
    return overpass_context_query(bbox)


def osm_buildings_for_features(
    features: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], tuple[float, float, float, float]]:
    context, bbox = osm_context_for_features(features)
    return [
        feature
        for feature in context
        if feature["properties"].get("_context_type") == "building"
    ], bbox


def overpass_to_features(document: dict[str, Any]) -> list[dict[str, Any]]:
    features = []
    for element in document.get("elements", []):
        if len(features) >= MAX_OSM_FEATURES:
            break
        element_type = element.get("type")
        tags = dict(element.get("tags") or {})
        context_type = "building" if tags.get("building") else "road"
        tags["_context_type"] = context_type
        tags["_layer"] = "OSM buildings" if context_type == "building" else "OSM roads"
        tags["_osm_id"] = f"{element_type}/{element.get('id')}"

        geometry = None
        if element_type == "way":
            if context_type == "building":
                ring = overpass_ring(element.get("geometry"))
                if ring:
                    geometry = {"type": "Polygon", "coordinates": [ring]}
            else:
                line = overpass_line(element.get("geometry"))
                if line:
                    geometry = {"type": "LineString", "coordinates": line}
        elif element_type == "relation":
            polygons = []
            for member in element.get("members", []):
                if member.get("role") not in ("", "outer"):
                    continue
                ring = overpass_ring(member.get("geometry"))
                if ring:
                    polygons.append([ring])
            if len(polygons) == 1:
                geometry = {"type": "Polygon", "coordinates": polygons[0]}
            elif polygons:
                geometry = {"type": "MultiPolygon", "coordinates": polygons}

        if geometry is not None:
            features.append(
                {
                    "type": "Feature",
                    "id": tags["_osm_id"],
                    "properties": tags,
                    "geometry": geometry,
                }
            )
    return features


def overpass_line(
    geometry: list[dict[str, Any]] | None,
) -> list[list[float]] | None:
    if not geometry or len(geometry) < 2:
        return None
    line = [
        [float(node["lon"]), float(node["lat"])]
        for node in geometry
        if "lon" in node and "lat" in node
    ]
    return line if len(line) >= 2 else None


def overpass_ring(
    geometry: list[dict[str, Any]] | None,
) -> list[list[float]] | None:
    if not geometry or len(geometry) < 3:
        return None
    ring = [
        [float(node["lon"]), float(node["lat"])]
        for node in geometry
        if "lon" in node and "lat" in node
    ]
    if len(ring) < 3:
        return None
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    return ring
