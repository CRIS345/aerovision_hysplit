from typing import List, Dict, Any, Optional
import csv
import io
import math
from datetime import datetime, timezone
from pathlib import Path
import httpx
from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse
from models.hysplit_model import FireSource, FireBatchTrajectoryRequest
from services.hysplit_service import hysplit_service, DEFAULT_FIRE_SOURCES
from core.config import settings

router = APIRouter(prefix="/fires", tags=["Módulo de Quemas e Incendios"])

# Fuentes de detección NRT/estándar soportadas por NASA FIRMS
FIRMS_SOURCES = {
    "MODIS_NRT",
    "VIIRS_SNPP_NRT",
    "VIIRS_NOAA20_NRT",
    "VIIRS_NOAA21_NRT",
    "VIIRS_SNPP_SP",
    "VIIRS_NOAA20_SP",
    "VIIRS_NOAA21_SP",
}

# Bounding box continental de Colombia + San Andrés (lon_min,lat_min,lon_max,lat_max)
# Definido en .env como FIRMS_BBOX (core/config.py).


@router.get(
    "/sources",
    response_model=List[FireSource],
    summary="Listar focos de calor y quemas críticos en Colombia"
)
async def get_fire_sources():
    """
    Retorna la lista de focos críticos de biomasa y quemas monitoreados en Colombia
    (Vichada, Meta, Guaviare, Magdalena Medio, Bolívar, Arauca, Caquetá).
    El frontend puede utilizar estos puntos para poblarlos en el mapa o permitir seleccionarlos.
    """
    return DEFAULT_FIRE_SOURCES


def _to_float_or_none(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_firms_csv(text: str) -> List[Dict[str, Any]]:
    """Convierte la respuesta CSV de NASA FIRMS a una lista de diccionarios JSON."""
    if not text:
        return []
    reader = csv.DictReader(io.StringIO(text))
    points: List[Dict[str, Any]] = []
    for row in reader:
        lat = _to_float_or_none(row.get("latitude"))
        lng = _to_float_or_none(row.get("longitude"))
        if lat is None or lng is None:
            continue
        points.append({
            "latitude": lat,
            "longitude": lng,
            "bright_ti4": _to_float_or_none(row.get("bright_ti4")),
            "bright_ti5": _to_float_or_none(row.get("bright_ti5")),
            "acq_date": row.get("acq_date") or None,
            "acq_time": row.get("acq_time") or None,
            "satellite": row.get("satellite") or None,
            "instrument": row.get("instrument") or None,
            "confidence": row.get("confidence") or None,
            "frp": _to_float_or_none(row.get("frp")),
            "daynight": row.get("daynight") or None,
        })
    return points


@router.get(
    "/firms",
    summary="Focos de calor activos en tiempo real (NASA FIRMS)"
)
async def get_firms_hotspots(
    source: str = "VIIRS_NOAA21_NRT",
    hours: int = 24,
    date: Optional[str] = None,
):
    """
    Proxy oficial a la API de NASA FIRMS para obtener focos de calor activos
    (near real-time) sobre Colombia. La API key vive en el backend (FIRMS_MAP_KEY).

    - **source**: `MODIS_NRT`, `VIIRS_SNPP_NRT`, `VIIRS_NOAA20_NRT`, `VIIRS_NOAA21_NRT`, etc.
    - **hours**: ventana de tiempo (1-240); se convierte al rango de días de FIRMS (máx 5).
    - **date**: fecha (YYYY-MM-DD) a la que intentar acotar la consulta. FIRMS NRT solo
      conserva los últimos 5 días; si la fecha es más antigua se devuelve el máximo
      disponible y se informa mediante el campo `note`.
    """
    if not settings.FIRMS_MAP_KEY:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="FIRMS_MAP_KEY no configurada en el backend.",
        )

    source_norm = source.upper()
    if source_norm not in FIRMS_SOURCES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Fuente FIRMS no válida: {source}. Opciones: {sorted(FIRMS_SOURCES)}",
        )

    note = None
    if date:
        try:
            target = datetime.fromisoformat(date.replace("Z", "+00:00")).date()
            days_ago = (datetime.now(timezone.utc).date() - target).days
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Fecha inválida: {e}")

        if days_ago < 0:
            days = 1
            note = "Fecha futura: FIRMS muestra las últimas 24 horas."
        elif days_ago <= 4:
            days = days_ago + 1
        else:
            days = 5
            note = "FIRMS NRT solo conserva los últimos 5 días; se muestra el máximo disponible."
    else:
        days = max(1, min(5, math.ceil(max(1, hours) / 24.0)))

    url = (
        f"{settings.FIRMS_BASE_URL}/area/csv/{settings.FIRMS_MAP_KEY}/"
        f"{source_norm}/{settings.FIRMS_BBOX}/{days}"
    )

    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            resp = await client.get(url)

        if resp.status_code != 200:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Error consultando NASA FIRMS: HTTP {resp.status_code}",
            )

        points = _parse_firms_csv(resp.text)
        return {
            "status": "success",
            "provider": "NASA FIRMS NRT",
            "source": source_norm,
            "hours": hours,
            "days": days,
            "count": len(points),
            "points": points,
            "note": note,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Error consultando NASA FIRMS: {str(e)}",
        )


@router.post(
    "/dispersion",
    summary="Calcular dispersión de plumas de humo de quemas exclusivamente con NOAA READY HYSPLIT API"
)
async def calculate_fire_dispersion(req: FireBatchTrajectoryRequest = FireBatchTrajectoryRequest()):
    """
    Simula la dispersión de humo y contaminantes atmosféricos exclusivamente con la API oficial
    de NOAA READY HYSPLIT (/api/v1/disp) para máxima precisión y fidelidad física.
    
    Parámetros clave:
    - **met_model**: Modelo meteorológico NOAA READY (e.g. `GFS`, `GFS0p25`, `RRFSUS`).
    - **api_key**: API Key opcional de NOAA (si no está configurada en `.env`).
    - **release_top**: Altura de inyección de pluma m AGL (default 100).
    - **release_bottom**: Altura base de inyección m AGL (default 0).
    - **release_duration_hours**: Horas de emisión de humo (default 24h).
    - **duration_hours**: Horas de cálculo y transporte atmosférico (1 a 24h).
    - **averaging_interval_hours**: Período de promedio de concentración (1, 2, 3, 4, 6, 8, 12 o 24h).
    """
    if not req.nombre_cliente or not str(req.nombre_cliente).strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El nombre personalizado de la consulta es obligatorio para identificar los archivos (.shp, .kmz, .zip) y el historial."
        )

    try:
        result = await hysplit_service.run_fire_batch(req)
        return {
            "status": "success",
            "cached": result.get("cached", False),
            "data": result
        }
    except ValueError as ve:
        
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    except Exception as e:
    
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error en simulación de dispersión NOAA READY: {str(e)}"
        )


@router.get(
    "/ready/{uuid}/download",
    summary="Descargar paquete oficial ZIP de dispersión NOAA READY HYSPLIT"
)
async def download_ready_fire_zip(uuid: str):
    from services.history_service import history_service
    item = await history_service.get_history_item(uuid)
    nombre_base = item["nombre_base"] if item else uuid
    out_dir = Path(settings.OUTPUT_DIR)

    named_zip = out_dir / f"{nombre_base}.zip"
    if named_zip.exists():
        return FileResponse(path=named_zip, media_type="application/zip", filename=f"{nombre_base}.zip")

    zip_path = out_dir / f"{uuid}.zip"
    if not zip_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No se encontró el paquete ZIP oficial de dispersión para UUID: {uuid}"
        )
    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=f"{nombre_base}.zip"
    )


@router.get(
    "/ready/{uuid}/image",
    summary="Ver mapa visual oficial GIF de dispersión NOAA READY HYSPLIT"
)
async def get_ready_fire_image(uuid: str):
    gif_path = Path(settings.OUTPUT_DIR) / f"{uuid}.gif"
    if not gif_path.exists():
        cand = Path(settings.OUTPUT_DIR) / uuid / "hysplit.gif"
        if cand.exists():
            gif_path = cand
        else:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No se encontró el mapa gráfico oficial GIF para UUID: {uuid}"
            )
    return FileResponse(
        path=gif_path,
        media_type="image/gif",
        filename=f"HYSPLIT_DISPERSION_{uuid}.gif"
    )


@router.get(
    "/ready/{uuid}/kmz",
    summary="Descargar paquete Google Earth KMZ oficial de dispersión NOAA READY HYSPLIT"
)
async def get_ready_fire_kmz(uuid: str):
    from services.history_service import history_service
    item = await history_service.get_history_item(uuid)
    nombre_base = item["nombre_base"] if item else uuid
    out_dir = Path(settings.OUTPUT_DIR)

    named_kmz = out_dir / f"{nombre_base}.kmz"
    if named_kmz.exists():
        return FileResponse(path=named_kmz, media_type="application/vnd.google-earth.kmz", filename=f"{nombre_base}.kmz")

    kmz_path = out_dir / f"{uuid}.kmz"
    if not kmz_path.exists():
        cand = out_dir / uuid / "hysplit.kmz"
        if cand.exists():
            kmz_path = cand
        else:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No se encontró el archivo KMZ oficial para UUID: {uuid}"
            )
    return FileResponse(
        path=kmz_path,
        media_type="application/vnd.google-earth.kmz",
        filename=f"{nombre_base}.kmz"
    )


@router.get(
    "/status",
    summary="Consultar disponibilidad de la API de dispersión de quemas"
)
async def get_fires_status():
    """
    Informa al frontend que el módulo de dispersiones opera exclusivamente con la API oficial NOAA READY HYSPLIT.
    """
    has_api_key = bool(settings.HYSPLIT_API_KEY)

    return {
        "status": "online",
        "engine": "noaa_ready",
        "exclusive": True,
        "available": has_api_key,
        "has_api_key": has_api_key,
        "base_url": settings.HYSPLIT_BASE_URL,
        "default_model": settings.HYSPLIT_DEFAULT_MET_MODEL,
        "message": "Módulo de dispersiones opera exclusivamente mediante NOAA READY HYSPLIT API para máxima precisión.",
        "default_sources_count": len(DEFAULT_FIRE_SOURCES)
    }
