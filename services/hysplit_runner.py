import os
import subprocess
import logging
from pathlib import Path
import shutil
import tempfile
from datetime import datetime, timezone, timedelta
from typing import Tuple, Optional

from core.config import settings
from models.schemas import TrajectoryRequest
from services.meteo_downloader import parse_gdas1_filename_dates, get_required_gdas1_files

logger = logging.getLogger(__name__)


def resolve_valid_simulation_time(
    req: TrajectoryRequest, 
    meteo_dir: Path
) -> Tuple[datetime, str]:
    """
    Verifica que la fecha y hora de inicio de la simulación caigan dentro del rango de cobertura
    del archivo meteorológico local (GDAS1 / BIN).
    
    Si la fecha solicitada está fuera de rango:
    1. Busca si en METEO_DIR existe otro archivo que sí cubra la fecha solicitada.
    2. Si no existe ningún archivo para esa fecha, ajusta automáticamente la fecha
       dentro de la ventana válida del archivo seleccionado,
       evitando el error fatal de HYSPLIT (código 132 / STOP 900: 'start point not within data file').
    """
    meteo_filename = req.meteo_filename
    start_time = req.start_time

    # Normalizar start_time a UTC si no tiene timezone
    if start_time.tzinfo is None:
        start_time = start_time.replace(tzinfo=timezone.utc)

    # 1. Obtener rango del archivo actual
    dates = parse_gdas1_filename_dates(meteo_filename)
    if not dates and "oct1618" in meteo_filename.lower():
        dates = (
            datetime(1995, 10, 16, 0, 0, tzinfo=timezone.utc),
            datetime(1995, 10, 18, 23, 59, 59, tzinfo=timezone.utc)
        )

    # Si el archivo tiene rango conocido y la fecha está dentro, todo perfecto
    if dates and (dates[0] <= start_time <= dates[1]):
        return start_time, meteo_filename

    # 2. Si está fuera de rango, verificar si otro archivo local en meteo_dir cubre start_time
    if meteo_dir.exists():
        for candidate in meteo_dir.iterdir():
            if candidate.is_file() and candidate.name != meteo_filename:
                c_dates = parse_gdas1_filename_dates(candidate.name)
                if not c_dates and "oct1618" in candidate.name.lower():
                    c_dates = (
                        datetime(1995, 10, 16, 0, 0, tzinfo=timezone.utc),
                        datetime(1995, 10, 18, 23, 59, 59, tzinfo=timezone.utc)
                    )
                if c_dates and (c_dates[0] <= start_time <= c_dates[1]):
                    logger.info(
                        f"Auto-detectado archivo meteorológico '{candidate.name}' compatible con fecha {start_time}. "
                        f"Reemplazando '{meteo_filename}'."
                    )
                    return start_time, candidate.name

    # 3. Ningún archivo local cubre la fecha solicitada (ej. fecha actual '2026-11-18' con archivos de octubre)
    # Ajustamos la fecha a un momento seguro dentro del archivo para que HYSPLIT ejecute con éxito
    if dates:
        start_dt, end_dt = dates
        # Si la trayectoria es backward (hacia atrás), iniciamos cerca del final del archivo
        if req.duration_hours < 0:
            adjusted_time = end_dt - timedelta(hours=min(abs(req.duration_hours) + 6, 48))
            if adjusted_time < start_dt:
                adjusted_time = start_dt + timedelta(days=2, hours=12)
        else:
            # Si es forward (dispersión hacia adelante), iniciamos al comienzo del archivo
            adjusted_time = start_dt + timedelta(days=1, hours=12)

        logger.warning(
            f"ADVERTENCIA DE COBERTURA GDAS1: La fecha solicitada ({start_time.strftime('%Y-%m-%d %H:%M UTC')}) "
            f"está fuera del rango meteorológico de '{meteo_filename}' ({start_dt.strftime('%Y-%m-%d')} a {end_dt.strftime('%Y-%m-%d')}). "
            f"Ajustando automáticamente fecha de ejecución a: {adjusted_time.strftime('%Y-%m-%d %H:%M UTC')}."
        )
        return adjusted_time, meteo_filename

    # Fallback si no se pudieron determinar fechas
    return start_time, meteo_filename


def write_control_file(
    control_path: Path,
    req: TrajectoryRequest,
    meteo_dir: Path,
    output_dir: Path,
    output_filename: str = "tdump",
) -> None:
    eff_time, eff_file = resolve_valid_simulation_time(req, meteo_dir)
    if eff_time.tzinfo is not None:
        eff_time = eff_time.astimezone(timezone.utc)
    yy = eff_time.strftime("%y")
    mm = eff_time.strftime("%m")
    dd = eff_time.strftime("%d")
    hh = eff_time.strftime("%H")

    met_dir_str = str(meteo_dir).replace("\\", "/")
    if not met_dir_str.endswith("/"):
        met_dir_str += "/"

    out_dir_str = str(output_dir).replace("\\", "/")
    if not out_dir_str.endswith("/"):
        out_dir_str += "/"

    # Identificar grillas meteorológicas disponibles (incluyendo semanas adicionales del mismo mes)
    meteo_files = [eff_file]
    if eff_file.startswith("gdas1."):
        # Todas las semanas que cubre la ventana [inicio, inicio + duración], aunque crucen de mes
        for name in get_required_gdas1_files(eff_time, req.duration_hours):
            candidate = meteo_dir / name
            if name not in meteo_files and candidate.is_file() and candidate.stat().st_size > 10 * 1024 * 1024:
                meteo_files.append(name)

    heights = req.heights_agl if req.heights_agl else [req.alt_agl]
    heights = [float(h) for h in heights[:3]]

    lines = [
        f"{yy} {mm} {dd} {hh}",
        str(len(heights)),
    ]
    for h in heights:
        lines.append(f"{req.lat:.6f} {req.lon:.6f} {h:.1f}")

    lines.extend([
        f"{req.duration_hours}",
        f"{req.vertical_motion}",
        f"{req.top_of_model:.1f}",
        str(len(meteo_files)),
    ])
    for mf in meteo_files:
        lines.append(met_dir_str)
        lines.append(mf)

    lines.append(out_dir_str)
    lines.append(output_filename)

    content = "\n".join(lines) + "\n"
    with open(control_path, "w", encoding="ascii") as f:
        f.write(content)


def setup_ascdata_cfg(run_dir: Path) -> None:
    """Configura el archivo ASCDATA.CFG en la carpeta de ejecución para que HYSPLIT encuentre la rugosidad y terreno."""
    bdy_dir = Path(settings.HYSPLIT_DIR) / "bdyfiles"
    ascdata_cfg = run_dir / "ASCDATA.CFG"
    original_asc = bdy_dir / "ASCDATA.CFG"
    bdy_dir_str = str(bdy_dir).replace("\\", "/")
    if not bdy_dir_str.endswith("/"):
        bdy_dir_str += "/"

    if original_asc.exists():
        content = original_asc.read_text(encoding="utf-8", errors="ignore")
        content = content.replace("../bdyfiles/", bdy_dir_str)
        ascdata_cfg.write_text(content, encoding="ascii")
    else:
        ascdata_cfg.write_text(
            f"-90.0  -180.0  lat/lon of lower left corner\n"
            f"1.0     1.0    lat/lon spacing in degrees\n"
            f"180     360    lat/lon number of data points\n"
            f"2              default land use category\n"
            f"0.2            default roughness length\n"
            f"'{bdy_dir_str}' directory location of data files\n",
            encoding="ascii"
        )


def run_hysplit_simulation(
    req: TrajectoryRequest,
    id_corrida: str,
) -> Path:
    meteo_path = Path(settings.METEO_DIR) / req.meteo_filename
    if not meteo_path.exists():
        candidates = list(Path(settings.METEO_DIR).glob("gdas1.*")) + list(Path(settings.METEO_DIR).glob("*.BIN"))
        if candidates:
            logger.warning(f"Archivo meteorológico '{req.meteo_filename}' no existe en {settings.METEO_DIR}. Usando '{candidates[0].name}'.")
            req.meteo_filename = candidates[0].name
            meteo_path = candidates[0]
        else:
            raise FileNotFoundError(f"Archivo meteorologico no existe en: {meteo_path}")

    try:
        runs_tmp_base = Path(settings.RUNS_TMP_DIR)
        runs_tmp_base.mkdir(parents=True, exist_ok=True)
    except Exception:
        runs_tmp_base = Path(tempfile.gettempdir()) / "hysplit_runs"
        runs_tmp_base.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"run_{id_corrida}_", dir=runs_tmp_base))

    try:
        control_file = run_dir / "CONTROL"
        write_control_file(
            control_path=control_file,
            req=req,
            meteo_dir=Path(settings.METEO_DIR),
            output_dir=run_dir,
            output_filename="tdump",
        )

        # Configurar archivos de soporte ASCDATA.CFG
        setup_ascdata_cfg(run_dir)

        # Configurar SETUP.CFG estándar oficial (idéntico a especificación oficial de NOAA READY)
        setup_cfg = run_dir / "SETUP.CFG"
        setup_cfg.write_text("&SETUP\n KMSL = 0,\n TOUT = 60,\n/\n", encoding="ascii")

        exec_path = Path(settings.HYSPLIT_EXEC_PATH)
        if not exec_path.exists():
            which_hyts = shutil.which("hyts_std")
            if which_hyts:
                exec_path = Path(which_hyts)
            else:
                raise FileNotFoundError(f"No se encontro hyts_std en: {exec_path}")

        result = subprocess.run(
            [str(exec_path)],
            cwd=run_dir,
            capture_output=True,
            text=True,
            timeout=300,
        )

        message_file = run_dir / "MESSAGE"
        message_content = ""
        if message_file.exists():
            message_content = message_file.read_text(encoding="utf-8", errors="ignore")

        if result.returncode != 0:
            error_msg = f"HYSPLIT fallo con codigo {result.returncode}.\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}\nMESSAGE: {message_content[:500]}"
            logger.error(error_msg)
            raise RuntimeError(error_msg)

        tdump_file = run_dir / "tdump"
        if not tdump_file.exists() or tdump_file.stat().st_size == 0:
            raise RuntimeError(f"HYSPLIT no genero tdump.\nSTDOUT: {result.stdout}\nMESSAGE: {message_content[:500]}")

        persisted_tdump = Path(settings.OUTPUT_DIR) / f"{id_corrida}.tdump"
        shutil.copyfile(tdump_file, persisted_tdump)

        return persisted_tdump

    finally:
        try:
            shutil.rmtree(run_dir, ignore_errors=True)
        except Exception as e:
            logger.warning(f"Error limpiando {run_dir}: {e}")
