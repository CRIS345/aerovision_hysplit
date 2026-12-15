import os
import calendar
import logging
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Tuple, List, Dict, Any, Optional
import httpx

from core.config import settings

logger = logging.getLogger(__name__)

# Diccionario en memoria para registrar el progreso de descarga de archivos meteorológicos
ACTIVE_DOWNLOADS: Dict[str, Dict[str, Any]] = {}

MONTH_ABBRS = [
    "", "jan", "feb", "mar", "apr", "may", "jun",
    "jul", "aug", "sep", "oct", "nov", "dec"
]


def get_gdas1_week_number(day: int) -> int:
    """Retorna el número de semana NOAA (1 a 5) según el día del mes."""
    if day <= 7:
        return 1
    elif day <= 14:
        return 2
    elif day <= 21:
        return 3
    elif day <= 28:
        return 4
    else:
        return 5


def get_gdas1_filename(dt: datetime) -> str:
    """
    Genera el nombre de archivo GDAS1 según la convención oficial de NOAA ARL:
    gdas1.<mes_3_letras><año_2_digitos>.w<semana> (ej: gdas1.oct26.w2)
    """
    mon_str = MONTH_ABBRS[dt.month]
    yy_str = dt.strftime("%y")
    week_num = get_gdas1_week_number(dt.day)
    return f"gdas1.{mon_str}{yy_str}.w{week_num}"


def get_gdas1_week_date_range(year: int, month: int, week: int) -> Tuple[datetime, datetime]:
    """Retorna el rango (inicio, fin) de fechas UTC que cubre una semana específica de GDAS1."""
    last_day = calendar.monthrange(year, month)[1]
    if week == 1:
        start_day, end_day = 1, 7
    elif week == 2:
        start_day, end_day = 8, 14
    elif week == 3:
        start_day, end_day = 15, 21
    elif week == 4:
        start_day, end_day = 22, 28
    else:
        start_day, end_day = 29, last_day

    start_dt = datetime(year, month, start_day, 0, 0, tzinfo=timezone.utc)
    end_dt = datetime(year, month, end_day, 23, 59, 59, tzinfo=timezone.utc)
    return start_dt, end_dt


def parse_gdas1_filename_dates(filename: str) -> Optional[Tuple[datetime, datetime]]:
    """Parsea el nombre de un archivo GDAS1 (ej. gdas1.oct26.w2) a sus fechas de inicio y fin."""
    try:
        parts = filename.lower().split(".")
        if len(parts) != 3 or parts[0] != "gdas1":
            return None

        monyy = parts[1]  # ej. oct26
        week_part = parts[2]  # ej. w2

        mon_str = monyy[:3]
        yy = int(monyy[3:])
        year = 2000 + yy if yy < 70 else 1900 + yy
        month = MONTH_ABBRS.index(mon_str)
        week = int(week_part.replace("w", ""))

        return get_gdas1_week_date_range(year, month, week)
    except Exception:
        return None


def get_required_gdas1_files(start_dt: datetime, duration_hours: int) -> List[str]:
    """
    Retorna todos los archivos semanales GDAS1 necesarios para cubrir la ventana completa
    de la simulación: [inicio, inicio + duración] (duración negativa = backward).
    Ej: 2026-10-08 00Z con -48h -> ['gdas1.oct26.w1', 'gdas1.oct26.w2']
    """
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=timezone.utc)
    start_dt = start_dt.astimezone(timezone.utc)
    end_dt = start_dt + timedelta(hours=duration_hours)
    t, t_end = min(start_dt, end_dt), max(start_dt, end_dt)

    files: List[str] = []
    while True:
        name = get_gdas1_filename(t)
        if name not in files:
            files.append(name)
        if t >= t_end:
            break
        t = min(t + timedelta(hours=3), t_end)
    return files


def get_missing_gdas1_files(start_dt: datetime, duration_hours: int, target_dir: Optional[Path] = None) -> Tuple[List[str], List[str]]:
    """Retorna (requeridos, faltantes) para la ventana de simulación."""
    required = get_required_gdas1_files(start_dt, duration_hours)
    missing = [f for f in required if not check_meteo_file_exists(f, target_dir)[0]]
    return required, missing


def check_meteo_file_exists(filename: str, target_dir: Optional[Path] = None) -> Tuple[bool, Optional[float]]:
    """Verifica si un archivo meteorológico existe y tiene un tamaño válido (> 10 MB)."""
    meteo_dir = target_dir or Path(settings.METEO_DIR)
    destination = meteo_dir / filename
    if destination.exists() and destination.stat().st_size > 10 * 1024 * 1024:
        size_mb = round(destination.stat().st_size / (1024 * 1024), 2)
        return True, size_mb
    return False, None


def get_download_progress(filename: str, target_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Retorna el estado y progreso actual de descarga de un archivo meteorológico."""
    if filename in ACTIVE_DOWNLOADS:
        return ACTIVE_DOWNLOADS[filename]

    exists, size_mb = check_meteo_file_exists(filename, target_dir)
    if exists:
        return {
            "status": "completed",
            "filename": filename,
            "progress": 100.0,
            "downloaded_mb": size_mb,
            "total_mb": size_mb,
            "error": None,
        }

    return {
        "status": "not_started",
        "filename": filename,
        "progress": 0.0,
        "downloaded_mb": 0.0,
        "total_mb": 0.0,
        "error": None,
    }


async def download_gdas1_file(
    filename: str,
    target_dir: Optional[Path] = None,
    overwrite: bool = False,
) -> Path:
    """
    Descarga un archivo GDAS1 desde el repositorio oficial de NOAA ARL.
    Valida tamaño mínimo, soporte de streaming y actualiza ACTIVE_DOWNLOADS en tiempo real.
    """
    meteo_dir = target_dir or Path(settings.METEO_DIR)
    meteo_dir.mkdir(parents=True, exist_ok=True)
    destination = meteo_dir / filename

    if destination.exists() and not overwrite and destination.stat().st_size > 10 * 1024 * 1024:
        size_mb = round(destination.stat().st_size / (1024 * 1024), 2)
        logger.info(f"El archivo {filename} ya existe ({size_mb} MB). Omitiendo.")
        ACTIVE_DOWNLOADS[filename] = {
            "status": "completed",
            "filename": filename,
            "progress": 100.0,
            "downloaded_mb": size_mb,
            "total_mb": size_mb,
            "error": None,
        }
        return destination

    urls = [
        f"https://www.ready.noaa.gov/data/archives/gdas1/{filename}",
        f"https://noaa-gdas1-pds.s3.amazonaws.com/{filename}",
    ]

    temp_dest = destination.with_suffix(".tmp")
    downloaded = False
    last_error = None

    ACTIVE_DOWNLOADS[filename] = {
        "status": "downloading",
        "filename": filename,
        "progress": 0.0,
        "downloaded_mb": 0.0,
        "total_mb": 0.0,
        "error": None,
    }

    async with httpx.AsyncClient(timeout=600.0, follow_redirects=True) as client:
        for url in urls:
            try:
                logger.info(f"Iniciando descarga de {filename} desde {url}...")
                async with client.stream("GET", url) as response:
                    if response.status_code == 200:
                        total_bytes = int(response.headers.get("content-length") or 0)
                        total_mb = round(total_bytes / (1024 * 1024), 2) if total_bytes > 0 else 0.0
                        downloaded_bytes = 0

                        with open(temp_dest, "wb") as f:
                            async for chunk in response.aiter_bytes(chunk_size=1024 * 256):
                                f.write(chunk)
                                downloaded_bytes += len(chunk)
                                pct = round((downloaded_bytes / total_bytes) * 100, 1) if total_bytes > 0 else 0.0
                                cur_mb = round(downloaded_bytes / (1024 * 1024), 2)
                                ACTIVE_DOWNLOADS[filename] = {
                                    "status": "downloading",
                                    "filename": filename,
                                    "progress": pct,
                                    "downloaded_mb": cur_mb,
                                    "total_mb": total_mb or cur_mb,
                                    "error": None,
                                }

                        downloaded = True
                        break
                    else:
                        logger.warning(f"URL {url} respondió con código {response.status_code}")
            except Exception as e:
                last_error = e
                logger.warning(f"Error descargando desde {url}: {e}")

    if not downloaded:
        if temp_dest.exists():
            temp_dest.unlink(missing_ok=True)
        ACTIVE_DOWNLOADS[filename] = {
            "status": "failed",
            "filename": filename,
            "progress": 0.0,
            "downloaded_mb": 0.0,
            "total_mb": 0.0,
            "error": str(last_error),
        }
        raise RuntimeError(f"No se pudo descargar {filename} desde los servidores de NOAA. Causa: {last_error}")

    # Verificar tamaño mínimo (los archivos GDAS1 reales pesan más de 50 MB)
    if temp_dest.stat().st_size < 1024 * 1024:
        temp_dest.unlink(missing_ok=True)
        ACTIVE_DOWNLOADS[filename] = {
            "status": "failed",
            "filename": filename,
            "progress": 0.0,
            "downloaded_mb": 0.0,
            "total_mb": 0.0,
            "error": "El archivo descargado es demasiado pequeño o corrupto.",
        }
        raise RuntimeError(f"El archivo descargado {filename} es demasiado pequeño o corrupto.")

    temp_dest.replace(destination)
    final_size_mb = round(destination.stat().st_size / (1024 * 1024), 2)
    ACTIVE_DOWNLOADS[filename] = {
        "status": "completed",
        "filename": filename,
        "progress": 100.0,
        "downloaded_mb": final_size_mb,
        "total_mb": final_size_mb,
        "error": None,
    }
    logger.info(f"[✓] {filename} descargado exitosamente ({final_size_mb} MB)")
    return destination


def clean_old_gdas1_files(retention_weeks: int = 4, target_dir: Optional[Path] = None) -> List[str]:
    """
    Aplica la política de retención: elimina archivos GDAS1 más antiguos que el límite acordado
    para evitar saturar el disco duro de la máquina virtual.
    """
    meteo_dir = target_dir or Path(settings.METEO_DIR)
    if not meteo_dir.exists():
        return []

    cutoff_date = datetime.now(timezone.utc) - timedelta(weeks=retention_weeks)
    removed_files = []

    for file_path in meteo_dir.glob("gdas1.*"):
        if not file_path.is_file():
            continue

        date_range = parse_gdas1_filename_dates(file_path.name)
        if date_range:
            _, end_dt = date_range
            if end_dt < cutoff_date:
                try:
                    file_path.unlink()
                    removed_files.append(file_path.name)
                    logger.info(f"Eliminado archivo expirado por política de retención ({retention_weeks} semanas): {file_path.name}")
                except Exception as e:
                    logger.error(f"Error eliminando {file_path.name}: {e}")

    return removed_files


def get_available_date_ranges(target_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Inspecciona la carpeta data/meteo y calcula el rango continuo de fechas disponibles para el usuario."""
    meteo_dir = target_dir or Path(settings.METEO_DIR)
    if not meteo_dir.exists():
        return {"min_date": None, "max_date": None, "available_files": []}

    all_ranges: List[Tuple[datetime, datetime, str]] = []
    for f in meteo_dir.iterdir():
        if f.is_file():
            parsed = parse_gdas1_filename_dates(f.name)
            if parsed:
                all_ranges.append((parsed[0], parsed[1], f.name))

    if not all_ranges:
        # Fallback a oct1618.BIN si solo está el de prueba
        if (meteo_dir / "oct1618.BIN").exists():
            return {
                "min_date": "1995-10-16T00:00:00Z",
                "max_date": "1995-10-18T23:59:59Z",
                "available_files": ["oct1618.BIN"],
                "total_files": 1,
            }
        return {"min_date": None, "max_date": None, "available_files": [], "total_files": 0}

    all_ranges.sort(key=lambda x: x[0])
    overall_min = all_ranges[0][0].isoformat()
    overall_max = all_ranges[-1][1].isoformat()

    return {
        "min_date": overall_min,
        "max_date": overall_max,
        "available_files": [item[2] for item in all_ranges],
        "total_files": len(all_ranges),
    }
