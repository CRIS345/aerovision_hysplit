import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, Query, HTTPException, status
from pydantic import BaseModel, Field

from core.config import settings
from tasks.celery_tasks import sync_weekly_gdas1_task, download_specific_gdas1_task
from services.meteo_downloader import (
    get_available_date_ranges,
    parse_gdas1_filename_dates,
    get_gdas1_filename,
    check_meteo_file_exists,
    get_missing_gdas1_files,
    get_download_progress,
    download_gdas1_file,
    ACTIVE_DOWNLOADS,
)

router = APIRouter(prefix="/meteo", tags=["Datos Meteorologicos"])


class DownloadWeekRequest(BaseModel):
    year: int = Field(..., ge=2004, le=2030, description="Año de la simulación (ej. 2026)")
    month: int = Field(..., ge=1, le=12, description="Mes del 1 al 12")
    week: int = Field(..., ge=1, le=5, description="Semana NOAA del 1 al 5")


class DownloadFileRequest(BaseModel):
    filename: Optional[str] = Field(default=None, description="Nombre de archivo GDAS1 (ej. gdas1.oct26.w2)")
    date: Optional[str] = Field(default=None, description="Fecha ISO UTC (ej. 2026-10-10T12:00:00Z)")


@router.get("/files", summary="Listar archivos meteorologicos ARL disponibles")
async def list_meteo_files() -> List[Dict[str, Any]]:
    meteo_dir = Path(settings.METEO_DIR)
    if not meteo_dir.exists():
        return []

    files = []
    for f in meteo_dir.iterdir():
        if f.is_file():
            stat = f.stat()
            dates = parse_gdas1_filename_dates(f.name)
            files.append({
                "filename": f.name,
                "size_mb": round(stat.st_size / (1024 * 1024), 2),
                "modified": stat.st_mtime,
                "is_gdas": f.name.lower().startswith("gdas"),
                "fecha_inicio": dates[0].isoformat() if dates else None,
                "fecha_fin": dates[1].isoformat() if dates else None,
            })

    files.sort(key=lambda x: x["filename"])
    return files


@router.get("/check-file", summary="Verificar si existe archivo GDAS1 en el servidor")
async def check_file(
    date: Optional[str] = Query(None, description="Fecha ISO (ej. 2026-10-10T12:00:00Z)"),
    filename: Optional[str] = Query(None, description="Nombre de archivo GDAS1 (ej. gdas1.oct26.w2)"),
    duration_hours: Optional[int] = Query(None, description="Duración con signo (negativo = backward). Con 'date' valida toda la ventana.")
) -> Dict[str, Any]:
    # Validación de ventana completa: todas las semanas GDAS1 entre inicio e inicio+duración
    if date and duration_hours is not None:
        try:
            dt = datetime.fromisoformat(date.replace("Z", "+00:00"))
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Fecha inválida: {e}")
        required, missing = get_missing_gdas1_files(dt, duration_hours)
        return {
            "filename": required[0] if len(required) == 1 else ", ".join(required),
            "required_files": required,
            "missing_files": missing,
            "exists": not missing,
            "status": "ready" if not missing else "missing",
            "progress": 100.0 if not missing else 0.0,
        }

    target_filename = filename
    if not target_filename and date:
        try:
            clean_date = date.replace("Z", "+00:00")
            dt = datetime.fromisoformat(clean_date)
            target_filename = get_gdas1_filename(dt)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Fecha inválida: {e}")

    if not target_filename:
        raise HTTPException(status_code=400, detail="Debe suministrar 'date' o 'filename'")

    exists, size_mb = check_meteo_file_exists(target_filename)
    progress_info = get_download_progress(target_filename)

    return {
        "filename": target_filename,
        "exists": exists,
        "size_mb": size_mb,
        "status": "ready" if exists else progress_info.get("status", "missing"),
        "progress": progress_info.get("progress", 100.0 if exists else 0.0),
        "download_info": progress_info
    }


@router.post("/start-download", summary="Iniciar descarga asíncrona de archivo GDAS1 con tracking de progreso")
async def start_download(req: DownloadFileRequest) -> Dict[str, Any]:
    target_filename = req.filename
    if not target_filename and req.date:
        try:
            clean_date = req.date.replace("Z", "+00:00")
            dt = datetime.fromisoformat(clean_date)
            target_filename = get_gdas1_filename(dt)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Fecha inválida: {e}")

    if not target_filename:
        raise HTTPException(status_code=400, detail="Debe suministrar 'date' o 'filename'")

    exists, size_mb = check_meteo_file_exists(target_filename)
    if exists:
        return {
            "status": "completed",
            "filename": target_filename,
            "exists": True,
            "size_mb": size_mb,
            "progress": 100.0,
            "message": f"El archivo {target_filename} ya existe localmente ({size_mb} MB)."
        }

    progress_info = get_download_progress(target_filename)
    if progress_info.get("status") == "downloading":
        return {
            "status": "downloading",
            "filename": target_filename,
            "exists": False,
            "progress": progress_info.get("progress", 0.0),
            "message": f"La descarga de {target_filename} ya está en curso."
        }

    # Iniciar tarea asíncrona de streaming
    asyncio.create_task(download_gdas1_file(target_filename))

    return {
        "status": "downloading",
        "filename": target_filename,
        "exists": False,
        "progress": 0.0,
        "message": f"Descarga iniciada para {target_filename} desde NOAA ARL."
    }


@router.get("/download-progress/{filename}", summary="Consultar progreso real de descarga de un archivo")
async def get_meteo_progress(filename: str) -> Dict[str, Any]:
    return get_download_progress(filename)


@router.get("/date-range", summary="Obtener rango de fechas validas para consultas")
async def get_date_range() -> Dict[str, Any]:
    """
    Retorna el rango de fechas continuas que el usuario puede consultar en el frontend/Experience Builder
    segun los archivos GDAS1 descargados en el servidor.
    """
    return get_available_date_ranges()


@router.post("/sync-now", status_code=status.HTTP_202_ACCEPTED, summary="Sincronizar semana actual manualmente")
async def trigger_manual_sync():
    """
    Permite al usuario forzar la sincronizacion de la semana actual de GDAS1
    sin esperar a la ejecucion programada de Celery Beat.
    """
    try:
        task = sync_weekly_gdas1_task.delay()
        return {
            "status": "PENDING",
            "task_id": task.id,
            "message": "Descarga de la semana actual de GDAS1 iniciada en segundo plano.",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/download-week", status_code=status.HTTP_202_ACCEPTED, summary="Descargar semana GDAS1 a criterio del usuario")
async def trigger_download_week(req: DownloadWeekRequest):
    """
    Descarga una semana especifica de GDAS1 historica bajo demanda del usuario.
    """
    try:
        task = download_specific_gdas1_task.delay(req.year, req.month, req.week)
        return {
            "status": "PENDING",
            "task_id": task.id,
            "message": f"Descarga de semana {req.week} ({req.year}-{req.month:02d}) encolada en Celery.",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

