import json
import logging
from pathlib import Path
from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse, HTMLResponse
from celery.result import AsyncResult

from typing import List, Optional, Literal, Dict, Any
from pydantic import BaseModel, Field

from core.config import settings
from core.celery_app import celery_app
from models.schemas import (
    TrajectoryRequest,
    TaskStatusResponse,
    TrajectoryResult,
    TrajectoryPoint,
)
from tasks.celery_tasks import run_trajectory_task
from services.tdump_parser import parse_tdump_file
from services.kmz_export import export_geojson_to_kmz
from services.shapefile_export import export_geojson_to_shapefile_zip

router = APIRouter(prefix="/trajectories", tags=["Trayectorias HYSPLIT Engine"])
logger = logging.getLogger(__name__)


class ReadyTrajectoryRequest(BaseModel):
    latitude: float = Field(..., ge=-90.0, le=90.0, description="Latitud WGS84")
    longitude: float = Field(..., ge=-180.0, le=180.0, description="Longitud WGS84")
    heights_agl: List[int] = Field(default=[100, 500, 1500], description="Niveles de altura m AGL")
    duration_hours: int = Field(default=24, ge=1, le=168, description="Duración en horas (1 a 168)")
    direction: Literal["forward", "backward"] = Field(default="backward", description="Dirección: backward (origen) o forward (dispersión)")
    met_model: str = Field(default="gfs0p25", description="Modelo meteorológico NOAA READY (ej. gfs0p25, nam, gdas1)")
    api_key: Optional[str] = Field(default=None, description="API Key de NOAA READY (opcional si está en .env)")
    start_time_utc: Optional[str] = Field(default=None, description="Fecha de inicio UTC (ISO)")
    nombre_cliente: Optional[str] = Field(default=None, description="Nombre personalizado para la consulta (ej. incendio_boyaca)")
    nom_dpto: Optional[str] = Field(default=None, description="Nombre del departamento oficial (ej. Boyacá)")
    nom_muni: Optional[str] = Field(default=None, description="Nombre del municipio oficial (ej. Villa de Leyva)")


@router.post(
    "/ready-run",
    summary="Consultar trayectoria directamente en NOAA READY HYSPLIT API"
)
async def run_ready_trajectory(req: ReadyTrajectoryRequest):
    """
    Ejecuta una consulta directa contra los servidores oficiales de NOAA READY HYSPLIT
    utilizando la API Key suministrada o la configurada en el servidor.
    Devuelve un GeoJSON FeatureCollection normalizado con líneas y puntos por altitud.
    """
    if not req.nombre_cliente or not str(req.nombre_cliente).strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El nombre personalizado de la consulta es obligatorio para identificar los archivos (.shp, .kmz, .zip) y el historial."
        )

    from services.hysplit_service import hysplit_service
    from models.hysplit_model import TrajectoryRequest as HysplitTrajReq, TrajectoryDirection
    
    dir_enum = TrajectoryDirection.FORWARD if req.direction == "forward" else TrajectoryDirection.BACKWARD
    traj_req = HysplitTrajReq(
        latitude=req.latitude,
        longitude=req.longitude,
        heights_agl=req.heights_agl,
        duration_hours=req.duration_hours,
        direction=dir_enum,
        engine="noaa_ready",
        met_model=req.met_model,
        api_key=req.api_key,
        start_time_utc=req.start_time_utc,
        nombre_cliente=req.nombre_cliente,
        nom_dpto=req.nom_dpto,
        nom_muni=req.nom_muni
    )
    try:
        result = await hysplit_service.run_trajectory(traj_req)
        return {
            "status": "success",
            "source": "NOAA READY HYSPLIT API",
            "cached": result.get("cached", False),
            "data": result
        }
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    except Exception as e:
        from datetime import datetime, timezone
        from tasks.celery_tasks import format_trajectory_error_message
        try:
            start_dt = datetime.fromisoformat(req.start_time_utc.replace("Z", "+00:00")) if req.start_time_utc else datetime.now(timezone.utc)
        except Exception:
            start_dt = datetime.now(timezone.utc)
        tmp_req = TrajectoryRequest(
            lat=req.latitude,
            lon=req.longitude,
            start_time=start_dt,
            duration_hours=-req.duration_hours if req.direction == "backward" else req.duration_hours,
            met_model=req.met_model,
            use_api=True,
            nombre_cliente=req.nombre_cliente,
            nom_dpto=req.nom_dpto,
            nom_muni=req.nom_muni,
        )
        friendly = format_trajectory_error_message(e, tmp_req)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=friendly
        )


@router.post(
    "/run", 
    response_model=TaskStatusResponse, 
    status_code=status.HTTP_202_ACCEPTED,
    summary="Iniciar simulacion de trayectoria"
)
async def run_trajectory(req: TrajectoryRequest):
    if not req.nombre_cliente or not str(req.nombre_cliente).strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El nombre personalizado de la consulta es obligatorio para identificar los archivos (.shp, .kmz, .zip) y el historial."
        )

    if not req.use_api:
        meteo_path = Path(settings.METEO_DIR) / req.meteo_filename
        if not meteo_path.exists():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Archivo meteorologico '{req.meteo_filename}' no encontrado en {settings.METEO_DIR}"
            )
        if req.meteo_filename.lower().startswith("gdas1."):
            from services.meteo_downloader import get_missing_gdas1_files
            required, missing = get_missing_gdas1_files(req.start_time, req.duration_hours)
            if missing:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"Faltan archivos GDAS1 para cubrir la simulación completa ({abs(req.duration_hours)}h "
                        f"{'hacia atrás' if req.duration_hours < 0 else 'hacia adelante'}): {', '.join(missing)}. "
                        f"Requeridos: {', '.join(required)}. Descárguelos para continuar."
                    ),
                )

    id_corrida = req.generate_id_corrida()

    try:
        task = run_trajectory_task.delay(req.model_dump())
        msg = "Simulación enviada a NOAA READY API." if req.use_api else "Simulacion encolada en Celery."
        return TaskStatusResponse(
            task_id=task.id,
            id_corrida=id_corrida,
            status="PENDING",
            progress=0,
            message=msg,
        )
    except Exception as e:
        logger.error(f"Error encolando tarea: {e}", exc_info=True)
        # Fallback directo síncrono si Celery no está activo y use_api=True
        if req.use_api:
            try:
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
                geo_res = await hysplit_service.run_trajectory(traj_req)
                u = geo_res.get("properties", {}).get("uuid", id_corrida)
                return TaskStatusResponse(
                    task_id=u,
                    id_corrida=u,
                    status="SUCCESS",
                    progress=100,
                    message="Simulación completada en NOAA READY.",
                    result=geo_res
                )
            except Exception as direct_err:
                raise HTTPException(status_code=500, detail=f"Error en NOAA READY API: {direct_err}")

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error conectando a Redis/Celery: {str(e)}"
        )


@router.get(
    "/{task_id}/status", 
    response_model=TaskStatusResponse,
    summary="Consultar estado de la tarea"
)
async def get_task_status(task_id: str):
    async_res = AsyncResult(task_id, app=celery_app)
    state = async_res.state

    if state == "PENDING":
        return TaskStatusResponse(
            task_id=task_id,
            status=state,
            progress=0,
            message="En espera de un worker.",
        )
    elif state == "STARTED":
        info = async_res.info or {}
        return TaskStatusResponse(
            task_id=task_id,
            id_corrida=info.get("id_corrida"),
            status=state,
            progress=info.get("progress", 20),
            message=info.get("message", "Ejecutando..."),
        )
    elif state == "SUCCESS":
        result_dict = async_res.result or {}
        traj_result = None
        if isinstance(result_dict, dict):
            try:
                traj_result = TrajectoryResult(**result_dict)
            except Exception:
                traj_result = result_dict
        else:
            traj_result = result_dict

        return TaskStatusResponse(
            task_id=task_id,
            id_corrida=result_dict.get("id_corrida") if isinstance(result_dict, dict) else None,
            status=state,
            progress=100,
            message="Finalizado con éxito.",
            result=traj_result,
        )
    elif state == "FAILURE":
        info = async_res.info or {}
        res = async_res.result
        err_msg = "Fallo durante la ejecución de la trayectoria."
        id_corrida_val = None

        if isinstance(info, dict) and info:
            err_msg = info.get("error") or info.get("message") or err_msg
            id_corrida_val = info.get("id_corrida")
        elif isinstance(res, dict) and res:
            err_msg = res.get("error") or res.get("message") or err_msg
            id_corrida_val = res.get("id_corrida")
        elif res:
            err_msg = str(res)

        return TaskStatusResponse(
            task_id=task_id,
            id_corrida=id_corrida_val,
            status=state,
            progress=0,
            message=err_msg,
            error=err_msg,
        )
    else:
        return TaskStatusResponse(
            task_id=task_id,
            status=state,
            message=f"Estado: {state}",
        )


class ExportGeoJsonRequest(BaseModel):
    geojson: dict = Field(..., description="FeatureCollection GeoJSON de la simulación")
    filename: Optional[str] = Field(default="simulacion_hysplit", description="Nombre base del archivo de salida")


@router.post("/export/kmz", summary="Exportar cualquier GeoJSON a KMZ (Google Earth)")
async def export_kmz_endpoint(req: ExportGeoJsonRequest):
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".kmz", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    clean_filename = f"{req.filename or 'simulacion_hysplit'}.kmz"
    export_geojson_to_kmz(req.geojson, tmp_path, title=req.filename or "AeroVision HYSPLIT")
    return FileResponse(
        path=tmp_path,
        media_type="application/vnd.google-earth.kmz",
        filename=clean_filename,
    )


@router.post("/export/shp", summary="Exportar cualquier GeoJSON a Shapefile (.zip)")
async def export_shp_endpoint(req: ExportGeoJsonRequest):
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    clean_filename = f"{req.filename or 'simulacion_hysplit'}_shp.zip"
    export_geojson_to_shapefile_zip(req.geojson, tmp_path)
    return FileResponse(
        path=tmp_path,
        media_type="application/zip",
        filename=clean_filename,
    )


def _get_or_create_geojson(id_corrida: str) -> Optional[Dict[str, Any]]:
    geojson_path = Path(settings.OUTPUT_DIR) / f"{id_corrida}.geojson"
    if geojson_path.exists():
        try:
            with open(geojson_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Error reading existing geojson for {id_corrida}: {e}")

    tdump_path = Path(settings.OUTPUT_DIR) / f"{id_corrida}.tdump"
    if tdump_path.exists():
        try:
            gdf_pts, gdf_lns, _, _ = parse_tdump_file(
                tdump_path=tdump_path,
                id_corrida=id_corrida,
            )
            features = []
            if gdf_lns is not None and not gdf_lns.empty:
                features.extend(json.loads(gdf_lns.to_json()).get("features", []))
            if gdf_pts is not None and not gdf_pts.empty:
                features.extend(json.loads(gdf_pts.to_json()).get("features", []))

            geojson_data = {
                "type": "FeatureCollection",
                "properties": {"id_corrida": id_corrida, "model": "HYSPLIT Trajectory (hyts_std)"},
                "features": features
            }
            with open(geojson_path, "w", encoding="utf-8") as f:
                json.dump(geojson_data, f)
            return geojson_data
        except Exception as e:
            logger.error(f"Error generating geojson from tdump for {id_corrida}: {e}")
            return None
    return None


@router.get(
    "/ready/{uuid}/download",
    summary="Descargar paquete ZIP oficial de NOAA READY HYSPLIT"
)
async def download_ready_zip(uuid: str):
    out_dir = Path(settings.OUTPUT_DIR)
    from services.history_service import history_service
    item = await history_service.get_history_item(uuid)
    nombre_base = item["nombre_base"] if item else uuid

    named_zip = out_dir / f"{nombre_base}.zip"
    if named_zip.exists():
        return FileResponse(path=named_zip, media_type="application/zip", filename=f"{nombre_base}.zip")

    zip_path = out_dir / f"{uuid}.zip"
    if not zip_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No se encontró el paquete ZIP oficial de NOAA para UUID: {uuid}"
        )
    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=f"{nombre_base}.zip"
    )


@router.get(
    "/{id_corrida}/download/zip",
    summary="Descargar paquete completo ZIP (NOAA READY o corrida local)"
)
async def download_full_zip(id_corrida: str):
    from services.history_service import history_service
    item = await history_service.get_history_item(id_corrida)
    nombre_base = item["nombre_base"] if item else id_corrida
    out_dir = Path(settings.OUTPUT_DIR)

    named_zip = out_dir / f"{nombre_base}.zip"
    if named_zip.exists():
        return FileResponse(
            path=named_zip,
            media_type="application/zip",
            filename=f"{nombre_base}.zip"
        )

    ready_zip = out_dir / f"{id_corrida}.zip"
    if ready_zip.exists():
        return FileResponse(
            path=ready_zip,
            media_type="application/zip",
            filename=f"{nombre_base}.zip"
        )
    
    local_shp = out_dir / f"{nombre_base}_shp.zip" if (out_dir / f"{nombre_base}_shp.zip").exists() else out_dir / f"{id_corrida}_shp.zip"
    if local_shp.exists():
        return FileResponse(
            path=local_shp,
            media_type="application/zip",
            filename=f"{nombre_base}_shp.zip"
        )

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"No se encontró archivo ZIP para la corrida: {id_corrida}"
    )


@router.get(
    "/{id_corrida}/download/shapefile",
    summary="Descargar Shapefile (.zip) para READY o corrida local"
)
async def download_shapefile(id_corrida: str):
    from services.history_service import history_service
    item = await history_service.get_history_item(id_corrida)
    nombre_base = item["nombre_base"] if item else id_corrida
    out_dir = Path(settings.OUTPUT_DIR)

    named_shp = out_dir / f"{nombre_base}_shp.zip"
    if named_shp.exists():
        return FileResponse(
            path=named_shp,
            media_type="application/zip",
            filename=f"{nombre_base}_shp.zip",
        )

    zip_path = out_dir / f"{id_corrida}_shp.zip"
    geojson_path = out_dir / f"{id_corrida}.geojson"

    # Si existe el GeoJSON de la corrida, regenerar/garantizar siempre la estructura oficial IDEAM
    if geojson_path.exists():
        try:
            with open(geojson_path, "r", encoding="utf-8") as f:
                geojson_data = json.load(f)
            export_geojson_to_shapefile_zip(geojson_data, named_shp, custom_prefix=nombre_base)
            return FileResponse(
                path=named_shp,
                media_type="application/zip",
                filename=f"{nombre_base}_shp.zip",
            )
        except Exception as e_shp:
            logger.warning(f"Error regenerando shapefile IDEAM para {id_corrida}: {e_shp}")

    if zip_path.exists():
        return FileResponse(
            path=zip_path,
            media_type="application/zip",
            filename=f"{nombre_base}_shp.zip",
        )

    cand = out_dir / id_corrida / "gis.zip"
    if cand.exists():
        return FileResponse(
            path=cand,
            media_type="application/zip",
            filename=f"{nombre_base}_shp.zip",
        )

    geojson_data = _get_or_create_geojson(id_corrida)
    if geojson_data:
        export_geojson_to_shapefile_zip(geojson_data, named_shp, custom_prefix=nombre_base)
        return FileResponse(
            path=named_shp,
            media_type="application/zip",
            filename=f"{nombre_base}_shp.zip",
        )

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"No se encontro Shapefile para corrida {id_corrida}."
    )


@router.get(
    "/{id_corrida}/download/kmz",
    summary="Descargar KMZ (Google Earth) para corrida"
)
async def download_kmz(id_corrida: str):
    from services.history_service import history_service
    item = await history_service.get_history_item(id_corrida)
    nombre_base = item["nombre_base"] if item else id_corrida
    out_dir = Path(settings.OUTPUT_DIR)

    named_kmz = out_dir / f"{nombre_base}.kmz"
    if named_kmz.exists():
        return FileResponse(
            path=named_kmz,
            media_type="application/vnd.google-earth.kmz",
            filename=f"{nombre_base}.kmz",
        )

    kmz_path = out_dir / f"{id_corrida}.kmz"
    geojson_path = out_dir / f"{id_corrida}.geojson"

    # Si existe el GeoJSON de la corrida, regenerar/garantizar siempre la estructura oficial IDEAM con ExtendedData
    if geojson_path.exists():
        try:
            with open(geojson_path, "r", encoding="utf-8") as f:
                geojson_data = json.load(f)
            export_geojson_to_kmz(geojson_data, named_kmz, title=nombre_base)
            return FileResponse(
                path=named_kmz,
                media_type="application/vnd.google-earth.kmz",
                filename=f"{nombre_base}.kmz",
            )
        except Exception as e_kmz:
            logger.warning(f"Error regenerando KMZ IDEAM para {id_corrida}: {e_kmz}")

    if kmz_path.exists():
        return FileResponse(
            path=kmz_path,
            media_type="application/vnd.google-earth.kmz",
            filename=f"{nombre_base}.kmz",
        )

    cand = Path(settings.OUTPUT_DIR) / id_corrida / "hysplit.kmz"
    if cand.exists():
        return FileResponse(
            path=cand,
            media_type="application/vnd.google-earth.kmz",
            filename=f"{id_corrida}.kmz",
        )

    geojson_data = _get_or_create_geojson(id_corrida)
    if geojson_data:
        export_geojson_to_kmz(geojson_data, kmz_path, title=id_corrida)
        return FileResponse(
            path=kmz_path,
            media_type="application/vnd.google-earth.kmz",
            filename=f"{id_corrida}.kmz",
        )

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"No se encontro corrida {id_corrida} para generar KMZ."
    )


@router.get(
    "/{id_corrida}/download/geojson",
    summary="Descargar GeoJSON para corrida"
)
async def download_geojson(id_corrida: str):
    geojson_path = Path(settings.OUTPUT_DIR) / f"{id_corrida}.geojson"
    geojson_data = _get_or_create_geojson(id_corrida)
    if geojson_data and geojson_path.exists():
        return FileResponse(
            path=geojson_path,
            media_type="application/geo+json",
            filename=f"{id_corrida}.geojson",
        )

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"No se encontro archivo GeoJSON para {id_corrida}."
    )


@router.get(
    "/{id_corrida}/download/tdump",
    summary="Descargar tdump crudo"
)
async def download_tdump(id_corrida: str):
    tdump_path = Path(settings.OUTPUT_DIR) / f"{id_corrida}.tdump"
    if not tdump_path.exists():
        cand = Path(settings.OUTPUT_DIR) / id_corrida / "tdump.txt"
        if cand.exists():
            tdump_path = cand
        else:
            cand2 = Path(settings.OUTPUT_DIR) / id_corrida / "tdump"
            if cand2.exists():
                tdump_path = cand2
            else:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"No se encontro tdump para corrida {id_corrida}."
                )

    return FileResponse(
        path=tdump_path,
        media_type="text/plain",
        filename=f"{id_corrida}.tdump",
    )


@router.get(
    "/{id_corrida}/view",
    response_class=HTMLResponse,
    summary="Visualizador web interactivo de la trayectoria o dispersión (Leaflet Map / NOAA concplot)"
)
async def view_trajectory_map(id_corrida: str):
    html_plot_path = Path(settings.OUTPUT_DIR) / f"{id_corrida}.html"
    if html_plot_path.exists():
        return HTMLResponse(content=html_plot_path.read_text(encoding="utf-8", errors="ignore"))

    tdump_path = Path(settings.OUTPUT_DIR) / f"{id_corrida}.tdump"
    geojson_path = Path(settings.OUTPUT_DIR) / f"{id_corrida}.geojson"

    geojson_points_json = "{\"type\": \"FeatureCollection\", \"features\": []}"
    geojson_lines_json = "{\"type\": \"FeatureCollection\", \"features\": []}"
    pyd_points = []
    is_backward = "B" in id_corrida

    if tdump_path.exists():
        try:
            gdf_points, gdf_lines, pyd_points, pyd_line = parse_tdump_file(
                tdump_path=tdump_path,
                id_corrida=id_corrida,
                origen_lat=0.0,
                origen_lon=0.0,
                altura_inicio_m=0.0,
                direccion="Atras" if "B" in id_corrida else "Adelante",
                duracion_h=24,
                meteorologia="ARL",
            )
            geojson_points_json = gdf_points.to_json()
            geojson_lines_json = gdf_lines.to_json()
            is_backward = "B" in id_corrida or any(p.edad_h < 0 for p in pyd_points)
        except Exception as e:
            logger.warning(f"Error parseando tdump ({tdump_path}): {e}")

    if not pyd_points and geojson_path.exists():
        try:
            with open(geojson_path, "r", encoding="utf-8") as f_gj:
                gj_data = json.load(f_gj)
            feats = gj_data.get("features", [])
            lns = [f for f in feats if f.get("geometry", {}).get("type") in ("LineString", "MultiLineString") or f.get("properties", {}).get("type") == "trajectory_line"]
            pts = [f for f in feats if f.get("geometry", {}).get("type") == "Point"]
            geojson_lines_json = json.dumps({"type": "FeatureCollection", "features": lns})
            geojson_points_json = json.dumps({"type": "FeatureCollection", "features": pts})
            is_backward = gj_data.get("properties", {}).get("direccion") == "Atras" or "B" in id_corrida
            for p in pts:
                props = p.get("properties", {})
                coords = p.get("geometry", {}).get("coordinates", [0, 0])
                alt = float(props.get("altura_agl_m") or props.get("altitude_agl_m") or 500.0)
                pres = float(props.get("presion_hpa") or props.get("pressure_hpa") or 1000.0)
                age = float(props.get("edad_h") or props.get("hour") or 0.0)
                pyd_points.append(
                    TrajectoryPoint(
                        id_corrida=id_corrida,
                        id_trayectoria=int(props.get("id_trayectoria", 1)),
                        num_trayc=str(props.get("num_trayc", "T1")),
                        level_agl_m=float(props.get("level_agl_m", alt)),
                        color=props.get("color"),
                        fecha_hora=str(props.get("fecha_hora") or props.get("time_utc") or ""),
                        latitud=coords[1] if len(coords) > 1 else 0.0,
                        longitud=coords[0] if len(coords) > 0 else 0.0,
                        altura_agl_m=alt,
                        presion_hpa=pres,
                        edad_h=age
                    )
                )
        except Exception as e_gj:
            logger.warning(f"Error parseando geojson alternativo: {e_gj}")

    if not pyd_points:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No se encontro el archivo tdump, geojson o visualizador para {id_corrida}."
        )

    receptor_pt = pyd_points[0]
    origen_pt = pyd_points[-1] if is_backward else pyd_points[0]
    destino_pt = pyd_points[0] if is_backward else pyd_points[-1]

    card_label_1 = "Punto Receptor (Llegada 0h)" if is_backward else "Punto de Emisión (Inicio 0h)"
    card_val_1 = f"{receptor_pt.latitud:.3f}, {receptor_pt.longitud:.3f}"
    card_label_2 = f"Punto Fuente (Origen {pyd_points[-1].edad_h:.0f}h)" if is_backward else f"Punto Destino (+{pyd_points[-1].edad_h:.0f}h)"
    card_val_2 = f"{pyd_points[-1].latitud:.3f}, {pyd_points[-1].longitud:.3f}"

    html_content = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <title>Visor HYSPLIT Multi-Nivel - {id_corrida}</title>
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
  <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
  <script src="https://unpkg.com/leaflet-polylinedecorator@1.6.0/dist/leaflet.polylineDecorator.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
  <style>
    body, html {{ margin: 0; padding: 0; height: 100%; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #0f172a; color: #f8fafc; }}
    #container {{ display: flex; flex-direction: column; height: 100vh; }}
    header {{ background: #0f172a; color: white; padding: 12px 20px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #1e293b; box-shadow: 0 2px 4px rgba(0,0,0,0.2); }}
    header h1 {{ margin: 0; font-size: 17px; font-weight: 700; display: flex; align-items: center; gap: 8px; }}
    .badge-group {{ display: flex; align-items: center; gap: 10px; }}
    .badge {{ background: #0284c7; color: white; padding: 4px 10px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
    .badge-retro {{ background: #7c3aed; color: white; padding: 4px 10px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
    #map {{ flex: 1.3; width: 100%; min-height: 280px; }}
    #bottom-panel {{ background: #0b1120; border-top: 1px solid #1e293b; display: flex; flex-direction: column; height: 260px; box-sizing: border-box; }}
    .panel-header {{ display: flex; align-items: center; justify-content: space-between; padding: 8px 18px 4px 18px; border-bottom: 1px solid rgba(255,255,255,0.06); font-size: 12px; font-weight: 600; color: #94a3b8; }}
    .panel-body {{ display: flex; flex: 1; padding: 6px 16px; gap: 16px; overflow: hidden; }}
    .chart-container {{ flex: 2; height: 100%; position: relative; }}
    .stats-container {{ flex: 1; display: grid; grid-template-columns: 1fr 1fr; gap: 8px; align-content: center; }}
    .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 8px 10px; }}
    .card .label {{ font-size: 10px; color: #94a3b8; text-transform: uppercase; font-weight: 700; }}
    .card .val {{ font-size: 13px; font-weight: 700; color: #38bdf8; margin-top: 3px; font-family: monospace; }}
    .legend {{ background: rgba(15, 23, 42, 0.92); color: white; padding: 8px 12px; border-radius: 8px; border: 1px solid #334155; box-shadow: 0 4px 12px rgba(0,0,0,0.4); font-size: 11px; line-height: 1.6; backdrop-filter: blur(4px); }}
  </style>
</head>
<body>
  <div id="container">
    <header>
      <div>
        <h1><span style="color: #38bdf8;">AeroVision</span> IDEAM • HYSPLIT Multi-Nivel</h1>
        <small style="color: #64748b;">ID: {id_corrida}</small>
      </div>
      <div class="badge-group">
        <span class="{'badge-retro' if is_backward else 'badge'}">{'Retrotrayectoria (Hacia Atrás)' if is_backward else 'Trayectoria (Hacia Adelante)'}</span>
        <span class="badge">Puntos: {len(pyd_points)}</span>
        <a href="/api/v1/trajectories/{id_corrida}/download/shapefile" style="color: #38bdf8; text-decoration: none; font-size: 12px; font-weight: 600; border: 1px solid #0284c7; padding: 4px 10px; border-radius: 6px;">Descargar Shapefile (.zip)</a>
      </div>
    </header>
    <div id="map"></div>
    <div id="bottom-panel">
      <div class="panel-header">
        <span>📈 Gráfica Altitudinal Superpuesta (Perfil Vertical de Capas AGL)</span>
        <span style="font-size: 11px; color: #38bdf8;">Superposición Simultánea T1 • T2 • T3</span>
      </div>
      <div class="panel-body">
        <div class="chart-container">
          <canvas id="profileChart"></canvas>
        </div>
        <div class="stats-container">
          <div class="card">
            <div class="label">{card_label_1}</div>
            <div class="val">{card_val_1}</div>
          </div>
          <div class="card">
            <div class="label">{card_label_2}</div>
            <div class="val">{card_val_2}</div>
          </div>
          <div class="card">
            <div class="label">Rango Altitud</div>
            <div class="val">{min(p.altura_agl_m for p in pyd_points):.0f} - {max(p.altura_agl_m for p in pyd_points):.0f} m AGL</div>
          </div>
          <div class="card">
            <div class="label">Rango Presión</div>
            <div class="val">{min(p.presion_hpa for p in pyd_points):.0f} - {max(p.presion_hpa for p in pyd_points):.0f} hPa</div>
          </div>
        </div>
      </div>
    </div>
  </div>

  <script>
    const isBackward = {str(is_backward).lower()};
    const map = L.map('map').setView([11.0, -74.8], 7);
    L.tileLayer('https://{{s}}.basemaps.cartocdn.com/rastertiles/voyager/{{z}}/{{x}}/{{y}}{{r}}.png', {{
      maxZoom: 19,
      attribution: '&copy; OpenStreetMap &copy; CARTO'
    }}).addTo(map);

    const geojsonLine = {geojson_lines_json};
    const geojsonPoints = {geojson_points_json};

    const palette = {{
      1: '#00E5FF', // Cyan T1
      2: '#FF9100', // Naranja T2
      3: '#7C4DFF'  // Violeta T3
    }};

    // 1. Renderizar todas las líneas superpuestas con su respectivo color institucional
    const lineLayer = L.geoJSON(geojsonLine, {{
      style: function(feature) {{
        const idTr = feature.properties.id_trayectoria || 1;
        const col = feature.properties.color || palette[idTr] || '#00E5FF';
        return {{
          color: col,
          weight: idTr === 1 ? 4.0 : (idTr === 2 ? 3.5 : 3.0),
          opacity: 0.92
        }};
      }},
      onEachFeature: function(feature, layer) {{
        const p = feature.properties;
        layer.bindPopup(
          `<b>Trayectoria ${{p.num_trayc || ('T' + (p.id_trayectoria || 1))}}</b><br>` +
          `<b>Nivel Altitud:</b> ${{p.level_agl_m || p.altura_inicio_m || 'N/A'}} m AGL<br>` +
          `<b>Dirección:</b> ${{p.direccion || p.direction}}<br>` +
          `<b>Duración:</b> ${{p.duration_hours || p.duracion_h}} h`
        );
      }}
    }}).addTo(map);

    // Decorador de flechas direccionales a lo largo de cada línea
    try {{
      if (typeof L.polylineDecorator === 'function') {{
        lineLayer.eachLayer(function(layer) {{
          const idTr = (layer.feature && layer.feature.properties) ? (layer.feature.properties.id_trayectoria || 1) : 1;
          const arrowCol = (layer.feature && layer.feature.properties && layer.feature.properties.color) ? layer.feature.properties.color : (palette[idTr] || '#00E5FF');
          L.polylineDecorator(layer, {{
            patterns: [
              {{ offset: '12%', repeat: '22%', symbol: L.Symbol.arrowHead({{ pixelSize: 10, polygon: false, pathOptions: {{ stroke: true, color: arrowCol, weight: 2.5 }} }}) }}
            ]
          }}).addTo(map);
        }});
      }}
    }} catch (e) {{
      console.warn("PolylineDecorator no disponible:", e);
    }}

    // 2. Renderizar nodos horarios coloreados por trayectoria y nivel
    const pointsLayer = L.geoJSON(geojsonPoints, {{
      pointToLayer: function (feature, latlng) {{
        const p = feature.properties;
        const edad = p.edad_h !== undefined ? p.edad_h : (p.hour || 0);
        const idTr = p.id_trayectoria || 1;
        const baseCol = p.color || palette[idTr] || '#00E5FF';
        let radius = 5;
        let fillColor = baseCol;

        if (edad === 0) {{
          fillColor = isBackward ? '#ef4444' : '#22c55e'; // Rojo receptor o Verde emision
          radius = 8;
        }}

        return L.circleMarker(latlng, {{
          radius: radius,
          fillColor: fillColor,
          color: '#ffffff',
          weight: 1.5,
          opacity: 1,
          fillOpacity: 0.95
        }});
      }},
      onEachFeature: function (feature, layer) {{
        const p = feature.properties;
        const edad = p.edad_h !== undefined ? p.edad_h : (p.hour || 0);
        const idTr = p.id_trayectoria || 1;
        const tNum = p.num_trayc || ('T' + idTr);
        let tipoPunto = edad === 0
          ? (isBackward ? '<b style="color: #ef4444;">🎯 PUNTO RECEPTOR / LLEGADA (0h)</b><br>' : '<b style="color: #22c55e;">🚩 PUNTO DE EMISIÓN / ORIGEN (0h)</b><br>')
          : `<b>Nodo Horario: ${{tNum}} (${{edad > 0 ? '+' : ''}}${{edad}} h)</b><br>`;

        layer.bindPopup(
          `<div style="font-size: 12.5px; line-height: 1.45; color: #0f172a;">` +
          tipoPunto +
          `<b>Trayectoria:</b> ${{tNum}} (Nivel ${{p.level_agl_m || ''}} m)<br>` +
          `<b>Fecha/Hora UTC:</b> ${{p.fecha_hora || p.time_utc}}<br>` +
          `<b>Altura:</b> ${{Number(p.altura_agl_m || p.altitude_agl_m || 0).toFixed(1)}} m AGL<br>` +
          `<b>Presión:</b> ${{Number(p.presion_hpa || p.pressure_hpa || 0).toFixed(1)}} hPa<br>` +
          `<b>Coordenadas:</b> ${{Number(p.latitud || latlng.lat).toFixed(4)}}°, ${{Number(p.longitud || latlng.lng).toFixed(4)}}°` +
          `</div>`
        );
      }}
    }}).addTo(map);

    // Leyenda institucional en el mapa
    const legend = L.control({{ position: 'bottomright' }});
    legend.onAdd = function () {{
      const div = L.DomUtil.create('div', 'legend');
      div.innerHTML = `
        <div style="font-weight: 700; margin-bottom: 4px; border-bottom: 1px solid rgba(255,255,255,0.15); padding-bottom: 2px;">Capas Superpuestas</div>
        <div><span style="color:#00E5FF; font-weight:bold;">━</span> <b>T1:</b> Nivel 1 (Cyan)</div>
        <div><span style="color:#FF9100; font-weight:bold;">━</span> <b>T2:</b> Nivel 2 (Naranja)</div>
        <div><span style="color:#7C4DFF; font-weight:bold;">━</span> <b>T3:</b> Nivel 3 (Violeta)</div>
        <div style="margin-top: 4px; font-size: 10px; color: #94a3b8;">● Verde: Origen | ● Rojo: Receptor</div>
      `;
      return div;
    }};
    legend.addTo(map);

    if (lineLayer.getBounds().isValid()) {{
      map.fitBounds(lineLayer.getBounds(), {{ padding: [40, 40] }});
    }}

    // 3. Renderizar la Gráfica Altitudinal Superpuesta con Chart.js
    const byTraj = {{}};
    geojsonPoints.features.forEach(f => {{
      const p = f.properties;
      const tId = p.id_trayectoria || 1;
      if (!byTraj[tId]) byTraj[tId] = [];
      byTraj[tId].push({{
        age: p.edad_h !== undefined ? p.edad_h : (p.hour || 0),
        alt: p.altura_agl_m !== undefined ? p.altura_agl_m : (p.altitude_agl_m || 0)
      }});
    }});

    // Ordenar cronológicamente cada serie
    Object.keys(byTraj).forEach(tId => {{
      byTraj[tId].sort((a, b) => a.age - b.age);
    }});

    // Generar etiquetas comunes de horas
    const firstTrajKey = Object.keys(byTraj)[0];
    const labels = firstTrajKey ? byTraj[firstTrajKey].map(item => (item.age > 0 ? '+' : '') + item.age + 'h') : [];

    const datasets = Object.keys(byTraj).map(tId => {{
      const col = palette[tId] || '#00E5FF';
      return {{
        label: 'T' + tId + ' (' + (geojsonPoints.features.find(f => (f.properties.id_trayectoria || 1) == tId)?.properties.level_agl_m || '') + 'm)',
        data: byTraj[tId].map(item => item.alt),
        borderColor: col,
        backgroundColor: col,
        borderWidth: 2.2,
        pointRadius: 2.5,
        tension: 0.25
      }};
    }});

    const ctx = document.getElementById('profileChart').getContext('2d');
    new Chart(ctx, {{
      type: 'line',
      data: {{
        labels: labels,
        datasets: datasets
      }},
      options: {{
        responsive: true,
        maintainAspectRatio: false,
        plugins: {{
          legend: {{
            display: true,
            position: 'top',
            labels: {{
              color: '#cbd5e1',
              boxWidth: 12,
              font: {{ size: 10, weight: 'bold' }}
            }}
          }},
          tooltip: {{
            callbacks: {{
              label: function(context) {{
                return context.dataset.label + ': ' + context.parsed.y.toFixed(0) + ' m AGL';
              }}
            }}
          }}
        }},
        scales: {{
          x: {{
            grid: {{ color: 'rgba(255, 255, 255, 0.05)' }},
            ticks: {{ color: '#94a3b8', font: {{ size: 9.5 }} }}
          }},
          y: {{
            grid: {{ color: 'rgba(255, 255, 255, 0.08)' }},
            ticks: {{
              color: '#94a3b8',
              font: {{ size: 9.5 }},
              callback: function(val) {{ return val + ' m'; }}
            }}
          }}
        }}
      }}
    }});
  </script>
</body>
</html>"""
    return HTMLResponse(content=html_content)


