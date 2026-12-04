import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any

from core.celery_app import celery_app
from core.config import settings
from models.schemas import TrajectoryRequest, TrajectoryResult, TrajectoryLine, TrajectoryPoint
from services.hysplit_runner import run_hysplit_simulation
from services.tdump_parser import parse_tdump_file
from services.shapefile_export import export_trajectory_shapefiles_zip
from services.meteo_downloader import (
    get_gdas1_filename,
    download_gdas1_file,
    clean_old_gdas1_files,
    get_gdas1_week_date_range,
    MONTH_ABBRS,
)

logger = logging.getLogger(__name__)


def format_trajectory_error_message(exc: Exception, req: TrajectoryRequest) -> str:
    """
    Traduce excepciones y códigos de error de NOAA READY y motor local HYSPLIT
    a mensajes claros, explicativos y amigables para el usuario del frontend.
    """
    err_msg = str(exc)
    err_lower = err_msg.lower()

    if "crashed" in err_lower:
        met = getattr(req, "met_model", "GDAS1")
        date_str = req.start_time.strftime("%Y-%m-%d %H:%M UTC") if hasattr(req, "start_time") and req.start_time else ""
        return (
            f"La simulación en los servidores oficiales de NOAA READY terminó con estado 'CRASHED'. "
            f"El modelo meteorológico '{met}' no pudo procesar la fecha seleccionada ({date_str}) en los servidores de NOAA. "
            f"Recomendación: Cambia el modelo a 'GFS' (gfs0p25) para fechas recientes o utiliza el 'Motor Local GDAS1' para fechas de archivo."
        )
    if "failed" in err_lower:
        return f"La simulación en los servidores de NOAA READY falló: {err_msg}"
    if "expired" in err_lower:
        return "La tarea encolada en NOAA READY expiró en los servidores oficiales de NOAA antes de completarse."
    if "graphics_failed" in err_lower:
        return "La trayectoria en NOAA READY se completó pero falló la generación de capas gráficas (KMZ/GIF)."
    if "timeout" in err_lower or "tiempo de espera" in err_lower:
        return "Tiempo de espera agotado esperando la respuesta de NOAA READY API. Intenta nuevamente o usa el motor local."
    if "403" in err_msg or "cuota" in err_lower or "limit" in err_lower:
        return "Límite de cuota diaria de NOAA READY API excedido (máximo 250 llamadas al día) o API Key inválida."
    if "archivo meteorologico" in err_lower or "not found" in err_lower or "no encontrado" in err_lower:
        return f"Archivo meteorológico no encontrado para el cálculo local: {getattr(req, 'meteo_filename', '')}"
    if "hyts_std" in err_lower or "control" in err_lower or "tdump" in err_lower:
        return f"Error en la ejecución del binario local de HYSPLIT (hyts_std): {err_msg}"
    
    return f"Error en simulación HYSPLIT: {err_msg}"


@celery_app.task(bind=True, name="run_trajectory_task", throws=(RuntimeError, ValueError, TimeoutError))
def run_trajectory_task(self, request_data: Dict[str, Any]) -> Dict[str, Any]:
    req = TrajectoryRequest(**request_data)
    id_corrida = req.generate_id_corrida()
    direccion_str = "Atras" if req.duration_hours < 0 else "Adelante"

    logger.info(f"[{self.request.id}] Iniciando tarea para corrida: {id_corrida} (use_api={req.use_api})")

    try:
        if req.use_api:
            self.update_state(
                state="STARTED",
                meta={"progress": 15, "message": "Enviando solicitud a NOAA READY HYSPLIT API...", "id_corrida": id_corrida}
            )
            from services.hysplit_service import hysplit_service
            from models.hysplit_model import TrajectoryRequest as HysplitTrajReq, TrajectoryDirection

            dir_enum = TrajectoryDirection.BACKWARD if req.duration_hours < 0 else TrajectoryDirection.FORWARD
            levels = [int(h) for h in req.heights_agl[:3]] if req.heights_agl else [int(req.alt_agl)]
            traj_req = HysplitTrajReq(
                latitude=req.lat,
                longitude=req.lon,
                heights_agl=levels,
                duration_hours=abs(req.duration_hours),
                direction=dir_enum,
                use_api=True,
                engine="noaa_ready",
                met_model=req.met_model,
                api_key=req.api_key,
                start_time_utc=req.start_time.isoformat(),
                nombre_cliente=req.nombre_cliente,
                nom_dpto=req.nom_dpto,
                nom_muni=req.nom_muni,
            )

            self.update_state(
                state="STARTED",
                meta={"progress": 35, "message": "Procesando simulación en NOAA READY...", "id_corrida": id_corrida}
            )
            try:
                geojson_data = asyncio.run(hysplit_service.run_trajectory(traj_req))
            except Exception as api_err:
                friendly_err = format_trajectory_error_message(api_err, req)
                logger.error(
                    f"[{self.request.id}] Error en simulación NOAA READY ({id_corrida}): {friendly_err} | Detalle: {api_err}"
                )
                self.update_state(
                    state="FAILURE",
                    meta={
                        "id_corrida": id_corrida,
                        "status": "FAILURE",
                        "progress": 0,
                        "message": friendly_err,
                        "error": friendly_err,
                        "technical_detail": str(api_err),
                        "use_api": True,
                    }
                )
                raise RuntimeError(friendly_err)

            uuid = geojson_data.get("properties", {}).get("uuid", id_corrida)

            self.update_state(
                state="STARTED",
                meta={"progress": 85, "message": "Resultados descargados de NOAA. Preparando geometrías...", "id_corrida": uuid}
            )

            features = geojson_data.get("features", [])
            pts_features = [f for f in features if f.get("properties", {}).get("type") in ("trajectory_node", "trajectory_origin")]
            lns_features = [f for f in features if f.get("geometry", {}).get("type") in ("LineString", "MultiLineString") or f.get("properties", {}).get("type") == "trajectory_line"]

            pyd_lines = []
            for l_idx, l_feat in enumerate(lns_features, 1):
                lp = l_feat.get("properties", {})
                id_t = int(lp.get("id_trayectoria") or l_idx)
                lvl = float(lp.get("level_agl_m") or (req.heights_agl[id_t - 1] if req.heights_agl and id_t - 1 < len(req.heights_agl) else req.alt_agl))
                pyd_lines.append(
                    TrajectoryLine(
                        id_corrida=uuid,
                        id_trayectoria=id_t,
                        num_trayc=str(lp.get("num_trayc", f"T{id_t}")),
                        level_agl_m=lvl,
                        color=lp.get("color"),
                        color_rgb=lp.get("color_rgb"),
                        origen_lat=req.lat,
                        origen_lon=req.lon,
                        altura_inicio_m=lvl,
                        direccion=direccion_str,
                        duracion_h=req.duration_hours,
                        meteorologia=req.met_model,
                        inicio_utc=req.start_time.isoformat(),
                        creado_en=datetime.now(timezone.utc).isoformat()
                    )
                )

            pyd_line = pyd_lines[0] if pyd_lines else TrajectoryLine(
                id_corrida=uuid,
                id_trayectoria=1,
                num_trayc="T1",
                level_agl_m=req.alt_agl,
                origen_lat=req.lat,
                origen_lon=req.lon,
                altura_inicio_m=req.alt_agl,
                direccion=direccion_str,
                duracion_h=req.duration_hours,
                meteorologia=req.met_model,
                inicio_utc=req.start_time.isoformat(),
                creado_en=datetime.now(timezone.utc).isoformat()
            )

            pyd_points = []
            for pt in pts_features:
                props = pt.get("properties", {})
                id_t = int(props.get("id_trayectoria", 1))
                lvl = float(props.get("level_agl_m") or (req.heights_agl[id_t - 1] if req.heights_agl and id_t - 1 < len(req.heights_agl) else req.alt_agl))
                pyd_points.append(
                    TrajectoryPoint(
                        id_corrida=uuid,
                        id_trayectoria=id_t,
                        num_trayc=str(props.get("num_trayc", f"T{id_t}")),
                        level_agl_m=lvl,
                        color=props.get("color"),
                        color_rgb=props.get("color_rgb"),
                        fecha_hora=str(props.get("fecha_hora") or props.get("time_utc") or req.start_time.isoformat()),
                        latitud=pt["geometry"]["coordinates"][1],
                        longitud=pt["geometry"]["coordinates"][0],
                        altura_agl_m=float(props.get("altitude_agl_m") or props.get("altura_agl_m") or req.alt_agl),
                        presion_hpa=float(props.get("presion_hpa") or props.get("pressure_hpa") or 1000.0),
                        edad_h=float(props.get("edad_h") or props.get("hour") or 0.0)
                    )
                )

            traj_result = TrajectoryResult(
                id_corrida=uuid,
                task_id=self.request.id,
                status="COMPLETED",
                direccion=direccion_str,
                total_puntos=len(pyd_points),
                linea=pyd_line,
                lineas=pyd_lines,
                puntos=pyd_points,
                geojson_puntos={"type": "FeatureCollection", "features": pts_features},
                geojson_lineas={"type": "FeatureCollection", "features": lns_features},
                shapefile_disponible=(Path(settings.OUTPUT_DIR) / f"{uuid}_shp.zip").exists(),
                uuid=uuid,
                is_ready_api=True,
                zip_filename=geojson_data.get("properties", {}).get("filename"),
                daily_counts=geojson_data.get("properties", {}).get("dailyCounts")
            )
            return traj_result.model_dump()

        # Motor HYSPLIT local (hyts_std + GDAS1)
        self.update_state(
            state="STARTED",
            meta={"progress": 10, "message": "Generando archivo CONTROL...", "id_corrida": id_corrida}
        )

        self.update_state(
            state="STARTED",
            meta={"progress": 30, "message": "Ejecutando hyts_std...", "id_corrida": id_corrida}
        )
        try:
            tdump_path = run_hysplit_simulation(req, id_corrida)
        except Exception as sim_err:
            friendly_err = format_trajectory_error_message(sim_err, req)
            logger.error(f"[{self.request.id}] Error ejecutando simulación local hyts_std para {id_corrida}: {friendly_err}")
            self.update_state(
                state="FAILURE",
                meta={
                    "id_corrida": id_corrida,
                    "status": "FAILURE",
                    "progress": 0,
                    "message": friendly_err,
                    "error": friendly_err,
                    "technical_detail": str(sim_err),
                    "use_api": False,
                }
            )
            raise RuntimeError(friendly_err)

        self.update_state(
            state="STARTED",
            meta={"progress": 60, "message": "Procesando tdump a geometrias...", "id_corrida": id_corrida}
        )
        try:
            req_dpto = getattr(req, "nom_dpto", None)
            req_muni = getattr(req, "nom_muni", None)
            first_alt = req.heights_agl[0] if (req.heights_agl and len(req.heights_agl) > 0) else req.alt_agl
            gdf_points, gdf_lines, pyd_points, pyd_line = parse_tdump_file(
                tdump_path=tdump_path,
                id_corrida=id_corrida,
                origen_lat=req.lat,
                origen_lon=req.lon,
                altura_inicio_m=first_alt,
                direccion=direccion_str,
                duracion_h=req.duration_hours,
                meteorologia=req.meteo_filename,
                nom_dpto=req_dpto,
                nom_muni=req_muni,
            )
        except Exception as parse_err:
            friendly_err = format_trajectory_error_message(parse_err, req)
            logger.error(f"[{self.request.id}] Error procesando tdump para {id_corrida}: {friendly_err}")
            self.update_state(
                state="FAILURE",
                meta={
                    "id_corrida": id_corrida,
                    "status": "FAILURE",
                    "progress": 0,
                    "message": friendly_err,
                    "error": friendly_err,
                    "technical_detail": str(parse_err),
                    "use_api": False,
                }
            )
            raise RuntimeError(friendly_err)

        self.update_state(
            state="STARTED",
            meta={"progress": 75, "message": "Generando Shapefile READY...", "id_corrida": id_corrida}
        )
        shapefile_zip = Path(settings.OUTPUT_DIR) / f"{id_corrida}_shp.zip"
        export_trajectory_shapefiles_zip(gdf_points, gdf_lines, shapefile_zip, nom_dpto=req_dpto, nom_muni=req_muni)

        geojson_points = json.loads(gdf_points.to_json())
        geojson_lines = json.loads(gdf_lines.to_json())

        # Persistir .geojson y .kmz para descargas directas de formatos GIS
        try:
            combined_features = [
                *(geojson_lines.get("features", [])),
                *(geojson_points.get("features", [])),
            ]
            geojson_full = {
                "type": "FeatureCollection",
                "properties": {
                    "id_corrida": id_corrida,
                    "direccion": direccion_str,
                    "meteorologia": req.meteo_filename,
                    "nom_dpto": req_dpto or "Boyacá",
                    "nom_muni": req_muni or "Villa de Leyva",
                    "levels_agl": [int(h) for h in req.heights_agl[:3]] if req.heights_agl else [int(req.alt_agl)],
                    "total_puntos": len(pyd_points),
                },
                "features": combined_features,
            }
            with open(Path(settings.OUTPUT_DIR) / f"{id_corrida}.geojson", "w", encoding="utf-8") as f:
                json.dump(geojson_full, f)

            from services.kmz_export import export_geojson_to_kmz
            export_geojson_to_kmz(
                geojson_full,
                Path(settings.OUTPUT_DIR) / f"{id_corrida}.kmz",
                title=id_corrida,
                nom_dpto=req_dpto,
                nom_muni=req_muni
            )

            # Indexar en MongoDB History y generar paquetes nombrados ddmmaa_nombreCliente
            try:
                from services.history_service import history_service
                asyncio.run(
                    history_service.save_simulation(
                        id_corrida=id_corrida,
                        nombre_cliente=getattr(req, "nombre_cliente", None),
                        tipo="trayectoria",
                        motor="local_gdas",
                        parametros=req.model_dump(),
                        geojson_data=geojson_full
                    )
                )
            except Exception as e_hist:
                logger.warning(f"Error guardando simulación local en historial: {e_hist}")
        except Exception as e_gis:
            logger.warning(f"Error generando archivos GIS para {id_corrida}: {e_gis}")

        local_pyd_lines = []
        if gdf_lines is not None:
            for _, row in gdf_lines.iterrows():
                local_pyd_lines.append(
                    TrajectoryLine(
                        id_corrida=id_corrida,
                        id_trayectoria=int(row.get("id_trayectoria", 1)),
                        num_trayc=str(row.get("num_trayc", "T1")),
                        level_agl_m=float(row.get("level_agl_m", req.alt_agl)),
                        color=row.get("color"),
                        color_rgb=row.get("color_rgb"),
                        origen_lat=req.lat,
                        origen_lon=req.lon,
                        altura_inicio_m=float(row.get("altura_inicio_m", req.alt_agl)),
                        direccion=direccion_str,
                        duracion_h=req.duration_hours,
                        meteorologia=req.meteo_filename,
                        inicio_utc=req.start_time.isoformat(),
                        creado_en=datetime.now(timezone.utc).isoformat()
                    )
                )

        result = TrajectoryResult(
            id_corrida=id_corrida,
            task_id=self.request.id,
            status="SUCCESS",
            direccion=direccion_str,
            total_puntos=len(pyd_points),
            linea=pyd_line,
            lineas=local_pyd_lines if local_pyd_lines else [pyd_line],
            puntos=pyd_points,
            geojson_puntos=geojson_points,
            geojson_lineas=geojson_lines,
            shapefile_disponible=shapefile_zip.exists(),
        )

        return result.model_dump()

    except RuntimeError:
        raise
    except Exception as exc:
        friendly_err = format_trajectory_error_message(exc, req)
        logger.error(
            f"[{self.request.id}] Error inesperado en run_trajectory_task para corrida {id_corrida}: {friendly_err} | Detalle: {exc}",
            exc_info=True
        )
        self.update_state(
            state="FAILURE",
            meta={
                "id_corrida": id_corrida,
                "status": "FAILURE",
                "progress": 0,
                "message": friendly_err,
                "error": friendly_err,
                "technical_detail": str(exc),
            }
        )
        raise RuntimeError(friendly_err)


@celery_app.task(bind=True, name="sync_weekly_gdas1_task")
def sync_weekly_gdas1_task(self) -> Dict[str, Any]:
    """
    Tarea periódica de Celery Beat:
    1. Descarga el archivo GDAS1 de la semana actual desde NOAA ARL.
    2. Aplica la política de retención borrando archivos con más de METEO_RETENTION_WEEKS semanas.
    """
    now = datetime.now(timezone.utc)
    current_filename = get_gdas1_filename(now)
    logger.info(f"[{self.request.id}] Iniciando sincronización semanal de GDAS1 para: {current_filename}")

    self.update_state(state="STARTED", meta={"message": f"Descargando {current_filename}..."})
    
    # Ejecutar descarga asíncrona
    downloaded_path = asyncio.run(download_gdas1_file(current_filename))
    
    # Aplicar retención
    removed = clean_old_gdas1_files(retention_weeks=settings.METEO_RETENTION_WEEKS)
    
    msg = f"Archivo {current_filename} sincronizado ({downloaded_path.stat().st_size / (1024*1024):.1f} MB). Depurados: {len(removed)} archivos."
    logger.info(f"[{self.request.id}] {msg}")

    return {
        "status": "SUCCESS",
        "synced_file": current_filename,
        "size_mb": round(downloaded_path.stat().st_size / (1024 * 1024), 2),
        "cleaned_files": removed,
        "timestamp": now.isoformat(),
    }


@celery_app.task(bind=True, name="download_specific_gdas1_task")
def download_specific_gdas1_task(self, year: int, month: int, week: int) -> Dict[str, Any]:
    """Descarga a petición del usuario una semana histórica específica de GDAS1."""
    mon_str = MONTH_ABBRS[month]
    yy_str = f"{year % 100:02d}"
    filename = f"gdas1.{mon_str}{yy_str}.w{week}"

    logger.info(f"[{self.request.id}] Descargando a criterio del usuario: {filename}")
    self.update_state(state="STARTED", meta={"message": f"Descargando {filename} desde NOAA..."})

    downloaded_path = asyncio.run(download_gdas1_file(filename))

    return {
        "status": "SUCCESS",
        "file": filename,
        "size_mb": round(downloaded_path.stat().st_size / (1024 * 1024), 2),
    }


@celery_app.task(bind=True, name="run_concentration_task", throws=(RuntimeError, ValueError, TimeoutError))
def run_concentration_task(
    self,
    sources: list,
    duration_hours: int = 24,
    start_time_iso: str | None = None,
    meteo_filename: str | None = None,
    emission_rate: float = 1.0,
    emission_duration_hours: float | None = None,
    grid_resolution: float = 0.08,
    id_corrida: str | None = None,
    direction: str = "forward",
    release_top: float = 100.0,
    release_bottom: float = 0.0,
    release_units: str = "mass",
    averaging_interval_hours: int = 1,
    top_of_layer: float = 100.0,
    compute_center_of_mass: bool = False,
    gis_output: str = "kmz",
    **kwargs
) -> Dict[str, Any]:
    """
    Ejecuta el motor de concentración y dispersión atmosférica HYSPLIT (hycs_std)
    para múltiples fuentes de emisión y quemas simultáneas.
    Genera polígonos de isolíneas de calor GeoJSON estratificados por severidad
    y archivos GIS listos para descarga.
    """
    from services.hysplit_concentration_runner import run_hysplit_concentration_simulation

    if not id_corrida:
        dir_char = "B" if direction.lower() == "backward" else "F"
        id_corrida = f"smoke_{int(datetime.now(timezone.utc).timestamp())}_{int(release_top)}M_{duration_hours}{dir_char}"

    logger.info(
        f"[{self.request.id}] Iniciando tarea de concentración hycs_std para corrida {id_corrida} "
        f"con {len(sources)} fuentes, dir={direction}, top={release_top}m, dur={duration_hours}h"
    )

    try:
        self.update_state(
            state="STARTED",
            meta={
                "progress": 20,
                "message": "Configurando parámetros de emisión y malla de concentración NOAA READY...",
                "id_corrida": id_corrida,
            },
        )

        start_dt = None
        if start_time_iso:
            try:
                start_dt = datetime.fromisoformat(start_time_iso.replace("Z", "+00:00"))
            except Exception:
                start_dt = None

        self.update_state(
            state="STARTED",
            meta={
                "progress": 50,
                "message": "Ejecutando hycs_std y modelo advectivo-difusivo de humo...",
                "id_corrida": id_corrida,
            },
        )

        result = run_hysplit_concentration_simulation(
            sources=sources,
            duration_hours=duration_hours,
            start_time=start_dt,
            meteo_filename=meteo_filename,
            emission_rate=emission_rate,
            emission_duration_hours=emission_duration_hours,
            grid_resolution=grid_resolution,
            id_corrida=id_corrida,
            direction=direction,
            release_top=release_top,
            release_bottom=release_bottom,
            release_units=release_units,
            averaging_interval_hours=averaging_interval_hours,
            top_of_layer=top_of_layer,
            compute_center_of_mass=compute_center_of_mass,
            gis_output=gis_output,
        )

        result["task_id"] = self.request.id
        result["status"] = "SUCCESS"
        return result

    except Exception as exc:
        err_msg = f"Error en simulación de concentración HYSPLIT (hycs_std): {exc}"
        logger.error(f"[{self.request.id}] {err_msg}", exc_info=True)
        self.update_state(
            state="FAILURE",
            meta={
                "id_corrida": id_corrida,
                "status": "FAILURE",
                "progress": 0,
                "message": err_msg,
                "error": err_msg,
                "technical_detail": str(exc),
            }
        )
        raise RuntimeError(err_msg)

