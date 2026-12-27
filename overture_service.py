from __future__ import annotations

import json
from typing import Any

import gdal_env  # noqa: F401  (antes de usar o GDAL)
from osgeo import ogr
from overturemaps import core


MAX_OVERTURE_FEATURES = 10_000
CONNECT_TIMEOUT_SECONDS = 10
REQUEST_TIMEOUT_SECONDS = 30


def overture_context_for_bbox(
    bbox: tuple[float, float, float, float],
    need_buildings: bool = True,
    need_roads: bool = True,
) -> list[dict[str, Any]]:
    south, west, north, east = bbox
    overture_bbox = (west, south, east, north)
    features: list[dict[str, Any]] = []
    if need_buildings:
        features.extend(fetch_overture_type("building", overture_bbox))
    if need_roads and len(features) < MAX_OVERTURE_FEATURES:
        features.extend(
            fetch_overture_type(
                "segment",
                overture_bbox,
                remaining=MAX_OVERTURE_FEATURES - len(features),
            )
        )
    return features


def fetch_overture_type(
    overture_type: str,
    bbox: tuple[float, float, float, float],
    remaining: int = MAX_OVERTURE_FEATURES,
) -> list[dict[str, Any]]:
    try:
        reader = core.record_batch_reader(
            overture_type,
            bbox=bbox,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            request_timeout=REQUEST_TIMEOUT_SECONDS,
            stac=True,
        )
        if reader is None:
            return []
        features = []
        for batch in reader:
            for row in batch.to_pylist():
                feature = overture_row_to_feature(row, overture_type)
                if feature is not None:
                    features.append(feature)
                if len(features) >= remaining:
                    return features
        return features
    except Exception as exc:
        raise RuntimeError("o serviço Overture Maps não respondeu") from exc


def overture_row_to_feature(
    row: dict[str, Any],
    overture_type: str,
) -> dict[str, Any] | None:
    if overture_type == "segment" and row.get("subtype") != "road":
        return None
    geometry_wkb = row.get("geometry")
    if not geometry_wkb:
        return None
    geometry = ogr.CreateGeometryFromWkb(bytes(geometry_wkb))
    if geometry is None or geometry.IsEmpty():
        return None

    context_type = "building" if overture_type == "building" else "road"
    names = row.get("names") or {}
    properties = {
        "_layer": (
            "Overture buildings" if context_type == "building" else "Overture roads"
        ),
        "_context_type": context_type,
        "_source": "Overture Maps",
        "_overture_id": row.get("id"),
        "name": names.get("primary") if isinstance(names, dict) else None,
        "subtype": row.get("subtype"),
        "class": row.get("class"),
    }
    return {
        "type": "Feature",
        "id": row.get("id"),
        "properties": properties,
        "geometry": json.loads(geometry.ExportToJson()),
    }
