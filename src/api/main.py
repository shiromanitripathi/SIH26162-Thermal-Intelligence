"""
FastAPI backend for SIH26162 Thermal Intelligence.

Exposes all REST endpoints in one place:
  - GET  /api/health
  - GET  /api/hotspots
  - GET  /api/hotspots/stats
  - GET  /api/hotspots/nearby
  - GET  /api/hotspots/{hotspot_id}
  - GET  /api/hotspots/{hotspot_id}/classify
  - POST /api/hotspots/classify
  - POST /api/predict
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from src.api.database import (
    get_hotspot,
    get_hotspot_stats,
    get_hotspots,
    get_nearby_hotspots,
)
from src.api.schemas import (
    ClassificationRequest,
    ClassificationResponse,
    Hotspot,
    PredictionRequest,
    PredictionResponse,
)
from src.models.predictor import get_predictor, predict


app = FastAPI(
    title="Thermal Intelligence & Early Warning System",
    version="0.1.0",
)

# Allow the local Vite React frontend to call this API during development.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def classify_hotspot_cell(input_params: dict[str, Any]) -> dict[str, Any]:
    """
    Prepare one hotspot's feature dictionary and run the ML predictor.

    Never fabricates missing model features: if a required feature is absent,
    predictor.predict() raises ValueError and the API returns HTTP 422.
    """
    model_predictor = get_predictor()

    payload = dict(input_params)
    nested_features = payload.pop("features", None)

    if isinstance(nested_features, dict):
        features = dict(nested_features)
        for key, value in payload.items():
            if value is not None and key not in features:
                features[key] = value
    else:
        features = {
            key: value
            for key, value in payload.items()
            if value is not None
        }

    latitude = features.get("latitude")
    longitude = features.get("longitude")

    if latitude is not None and longitude is not None:
        grid_size = 0.01
        lat_grid = round(round(float(latitude) / grid_size) * grid_size, 4)
        lon_grid = round(round(float(longitude) / grid_size) * grid_size, 4)
        features.setdefault("lat_grid", lat_grid)
        features.setdefault("lon_grid", lon_grid)
        features.setdefault("grid_id", f"{lat_grid}_{lon_grid}")

    event_id = (
        features.get("event_id")
        or features.get("grid_id")
        or "unidentified-event"
    )

    return model_predictor.predict(
        {
            "event_id": str(event_id),
            "features": features,
        }
    )


@app.get("/api/health")
def health_check():
    """Simple liveness endpoint used by the frontend status indicator."""
    return {"status": "ok"}


@app.get("/api/hotspots", response_model=list[Hotspot])
def list_hotspots(
    min_active_days: int = Query(default=1, ge=1),
    persistent_only: bool = Query(default=False),
    limit: int = Query(default=1500, ge=1, le=10000),
):
    """Fetch thermal event grid cells from PostgreSQL with optional filters."""
    return get_hotspots(
        min_active_days=min_active_days,
        persistent_only=persistent_only,
        limit=limit,
    )


@app.get("/api/hotspots/stats")
def hotspot_summary_stats():
    """Return aggregate counts (total cells, persistent/ephemeral, OSM coverage)."""
    return get_hotspot_stats()


@app.get("/api/hotspots/nearby")
def nearby_hotspots(
    latitude: float = Query(ge=-90, le=90),
    longitude: float = Query(ge=-180, le=180),
    radius_meters: float = Query(default=2000, gt=0, le=100000),
):
    """Find hotspots within radius_meters of (latitude, longitude) using PostGIS."""
    return get_nearby_hotspots(
        latitude,
        longitude,
        radius_meters,
    )


@app.post("/api/hotspots/classify", response_model=ClassificationResponse)
def classify_thermal_source(request: ClassificationRequest):
    """Classify a hotspot from explicit feature values sent in the request body."""
    try:
        return classify_hotspot_cell(
            request.model_dump(exclude_none=True)
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc


@app.get(
    "/{hotspot_id}/classify",
    include_in_schema=False,
)
@app.get(
    "/api/hotspots/{hotspot_id}/classify",
    response_model=ClassificationResponse,
)
def classify_by_hotspot_id(hotspot_id: str):
    """Look up a hotspot in PostgreSQL by ID/grid_id and classify it with the ML model."""
    hotspot = get_hotspot(hotspot_id)

    if hotspot is None:
        raise HTTPException(
            status_code=404,
            detail="Hotspot not found",
        )

    try:
        return classify_hotspot_cell(hotspot)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc


@app.get("/api/hotspots/{hotspot_id}", response_model=Hotspot)
def hotspot_detail(hotspot_id: str):
    """Return full details for a single hotspot by numeric ID, event_id, or grid_id."""
    hotspot = get_hotspot(hotspot_id)

    if hotspot is None:
        raise HTTPException(
            status_code=404,
            detail="Hotspot not found",
        )

    return hotspot


@app.post("/api/predict", response_model=PredictionResponse)
def predict_event(payload: PredictionRequest) -> PredictionResponse:
    """Validate input features and run the loaded XGBoost model."""
    try:
        result = predict(
            {
                "event_id": payload.event_id,
                "features": payload.features,
            }
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail="Prediction service failed",
        ) from exc

    return PredictionResponse(**result)
