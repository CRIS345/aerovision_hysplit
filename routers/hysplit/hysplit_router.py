from pathlib import Path
from fastapi import APIRouter, HTTPException, Query
from models.hysplit_model import (
    TrajectoryRequest,
    TrajectoryDirection,
    FireBatchTrajectoryRequest
)
from services.hysplit_service import hysplit_service, DEFAULT_FIRE_SOURCES
from core.config import settings

router = APIRouter(prefix="/hysplit", tags=["HYSPLIT Dispersión y Trayectorias"])

@router.get("/status")
def get_hysplit_status():
    """
    Retorna el estado de la integración con el motor HYSPLIT y los motores disponibles.
    """
    local_bin_exists = Path(settings.HYSPLIT_EXEC_PATH).exists()
    return {
        "status": "online",
        "local_engine_available": local_bin_exists,
        "hysplit_binary_path": settings.HYSPLIT_EXEC_PATH,
        "meteo_dir": settings.METEO_DIR,
        "engine_url": settings.HYSPLIT_ENGINE_URL,
        "predefined_meteo": settings.HYSPLIT_PREDEFINED_METEO,
        "predefined_date": settings.HYSPLIT_PREDEFINED_DATE,
        "has_api_key": bool(settings.HYSPLIT_API_KEY),
        "default_met_model": settings.HYSPLIT_DEFAULT_MET_MODEL,
        "supported_engines": ["local_gdas", "noaa_ready", "auto"],
        "supported_directions": [TrajectoryDirection.FORWARD.value, TrajectoryDirection.BACKWARD.value],
        "default_levels_agl": [100, 500, 1500]
    }

@router.get("/fires")
def list_default_fire_sources():
    """
    Retorna los focos críticos de biomasa y quemas en Colombia.
    """
    return DEFAULT_FIRE_SOURCES

@router.post("/trajectory")
async def calculate_trajectory(req: TrajectoryRequest):
    """
    Calcula la trayectoria atmosférica (forward o backward) para un punto dado.
    Soporta selección de motor:
    - engine='local_gdas': Motor local con GDAS1.
    - engine='noaa_ready': API directa de NOAA HYSPLIT.
    - engine='auto': Cascada inteligente.
    Devuelve un GeoJSON FeatureCollection estándar listo para ArcGIS o Mapbox.
    """
    try:
        geojson = await hysplit_service.run_trajectory(req)
        return {
            "status": "success",
            "cached": geojson.get("cached", False),
            "data": geojson
        }
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error en simulación HYSPLIT: {str(e)}")

@router.post("/batch-fires")
async def calculate_batch_fire_dispersion(req: FireBatchTrajectoryRequest = FireBatchTrajectoryRequest()):
    """
    Calcula simultáneamente las trayectorias de pluma de humo para múltiples focos de calor.
    Soporta engine='local_gdas', engine='noaa_ready' y engine='auto'.
    """
    try:
        result = await hysplit_service.run_fire_batch(req)
        return {
            "status": "success",
            "total_fires": result.get("properties", {}).get("fires_count", len(req.fires or DEFAULT_FIRE_SOURCES)),
            "cached": result.get("cached", False),
            "data": result
        }
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error en simulación de quemas: {str(e)}")
