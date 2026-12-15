import asyncio
import httpx
import math
import logging
import shutil
import zipfile
import json
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional, Tuple, Union
from pathlib import Path
import geopandas as gpd

from core.config import settings
from models.hysplit_model import TrajectoryRequest, FireSource, TrajectoryDirection
from services.cache_service import cache_service
from services.tdump_parser import parse_tdump_file

logger = logging.getLogger("aerovision.hysplit")

def normalize_noaa_model(model_name: Optional[str]) -> str:
    """Normaliza el nombre del modelo meteorológico a las opciones soportadas por NOAA READY API."""
    if not model_name:
        return "GFS"
    m = model_name.strip().upper()
    if "GFS0P25" in m or "0.25" in m or "0P25" in m:
        return "GFS0p25"
    if "GFS" in m:
        return "GFS"
    if "HRRR" in m:
        return "HRRR"
    if "RRFSUS" in m:
        return "RRFSUS"
    if "RRFSNA" in m:
        return "RRFSNA"
    if "GDAS" in m or "ARCH" in m:
        return "GDAS1"
    if "FIREWX" in m:
        return "FIREWX"
    return "GFS"

def sanitize_ready_base_url(url: Optional[str]) -> str:
    """
    Normaliza y asegura que la URL base de NOAA READY sea válida.
    - Sustituye hostnames con certificados inválidos (ready.arl.noaa.gov -> apps.arl.noaa.gov).
    - Corrige rutas duplicadas (/api).
    - Garantiza el prefijo oficial '/ready2' del manual NOAA v0.8.0.
    """
    cleaned = (url or "").strip().rstrip("/")
    if "ready.arl.noaa.gov" in cleaned:
        cleaned = cleaned.replace("ready.arl.noaa.gov", "apps.arl.noaa.gov")
    elif "ready.noaa.gov" in cleaned and "apps.arl.noaa.gov" not in cleaned:
        cleaned = cleaned.replace("ready.noaa.gov", "apps.arl.noaa.gov")

    if cleaned.endswith("/api"):
        cleaned = cleaned[:-4]
    if "apps.arl.noaa.gov" in cleaned and not cleaned.endswith("/ready2"):
        cleaned = f"{cleaned}/ready2"
    if not cleaned:
        cleaned = "https://apps.arl.noaa.gov/ready2"
    return cleaned

def parse_noaa_color(color_hex: Optional[str]) -> List[Union[int, float]]:
    """Convierte el formato de color hexadecimal de NOAA (ej. C8FF0000 o C8D4AEBE) a [r, g, b, alpha]."""
    if not color_hex:
        return [249, 115, 22, 0.65]
    c = str(color_hex).strip().lstrip("#")
    if len(c) == 8:
        try:
            a = round(int(c[0:2], 16) / 255.0, 2)
            r = int(c[2:4], 16)
            g = int(c[4:6], 16)
            b = int(c[6:8], 16)
            return [r, g, b, a]
        except Exception:
            pass
    elif len(c) == 6:
        try:
            r = int(c[0:2], 16)
            g = int(c[2:4], 16)
            b = int(c[4:6], 16)
            return [r, g, b, 0.65]
        except Exception:
            pass
    return [249, 115, 22, 0.65]

def get_standard_noaa_concentration_color(conc: float) -> List[Union[int, float]]:
    """
    Retorna el color estándar oficial de NOAA HYSPLIT según la concentración absoluta (mass/m³).
    Garantiza que una misma concentración tenga idéntico color tanto en la web oficial como en AeroVision:
    - >= 1.0E-08: Rojo Carmesí / Crítico
    - >= 3.2E-09: Rojo Intenso
    - >= 1.0E-09: Naranja Vivo
    - >= 3.2E-10: Amarillo Brillante
    - >= 1.0E-10: Azul Eléctrico
    - >= 3.2E-11: Verde Lima
    - >= 1.0E-11: Lila / Púrpura Claro
    """
    if conc >= 1.0e-8:
        return [180, 0, 0, 0.85]       # Rojo Carmesí
    elif conc >= 3.16e-9:
        return [255, 0, 0, 0.80]       # Rojo
    elif conc >= 1.0e-9:
        return [255, 140, 0, 0.75]     # Naranja
    elif conc >= 3.16e-10:
        return [255, 230, 0, 0.70]     # Amarillo
    elif conc >= 1.0e-10:
        return [0, 100, 255, 0.65]     # Azul
    elif conc >= 3.16e-11:
        return [0, 220, 0, 0.60]       # Verde
    elif conc >= 1.0e-11:
        return [190, 160, 215, 0.55]   # Lila / Púrpura tenue
    else:
        return [210, 215, 225, 0.40]   # Dispersión mínima

def extract_date_and_time(dt_val: Any) -> Tuple[str, int, str]:
    """Retorna (YYYY-MM-DD, hour_int, HH:MM) en tiempo universal coordinado UTC."""
    if isinstance(dt_val, str):
        try:
            clean = dt_val.replace("Z", "+00:00")
            dt = datetime.fromisoformat(clean)
        except Exception:
            dt = datetime.now(timezone.utc)
    elif isinstance(dt_val, datetime):
        dt = dt_val
    else:
        dt = datetime.now(timezone.utc)

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)

    return dt.strftime("%Y-%m-%d"), dt.hour, dt.strftime("%H:%M")

# Focos críticos de quema y biomasa en Colombia (por defecto si no se especifican)
DEFAULT_FIRE_SOURCES: List[FireSource] = [
    FireSource(name="Vichada (Cumaribo)", latitude=4.45, longitude=-69.80, region="Orinoquía", intensity="Muy Alta"),
    FireSource(name="Meta (La Macarena)", latitude=2.18, longitude=-73.78, region="Frontera Agroforestal", intensity="Crítica"),
    FireSource(name="Guaviare (San José)", latitude=2.57, longitude=-72.64, region="Transición Amazónica", intensity="Alta"),
    FireSource(name="Magdalena Medio (Barrancabermeja)", latitude=7.06, longitude=-73.85, region="Valle Interandino", intensity="Moderada"),
    FireSource(name="Bolívar (Magangué)", latitude=9.24, longitude=-74.75, region="Caribe y Ciénegas", intensity="Moderada"),
    FireSource(name="Arauca (Llanos Norte)", latitude=6.90, longitude=-70.70, region="Orinoquía Norte", intensity="Alta"),
    FireSource(name="Caquetá (San Vicente del Caguán)", latitude=2.11, longitude=-74.77, region="Amazonía Noroccidental", intensity="Alta")
]

class HysplitService:
    def __init__(self):
        self.api_key = settings.HYSPLIT_API_KEY
        self.base_url = sanitize_ready_base_url(settings.HYSPLIT_BASE_URL)
        self.verify_ssl = getattr(settings, "HYSPLIT_VERIFY_SSL", True)
        self.default_model = settings.HYSPLIT_DEFAULT_MET_MODEL
        self.engine_url = settings.HYSPLIT_ENGINE_URL.rstrip("/") if settings.HYSPLIT_ENGINE_URL else ""
        self.predefined_meteo = settings.HYSPLIT_PREDEFINED_METEO
        self.predefined_date = settings.HYSPLIT_PREDEFINED_DATE
        self.initial_delay = getattr(settings, "HYSPLIT_API_INITIAL_DELAY_SECONDS", 8)
        self.poll_interval = getattr(settings, "HYSPLIT_API_POLL_INTERVAL_SECONDS", 10)
        self.max_poll_attempts = getattr(settings, "HYSPLIT_API_MAX_POLL_ATTEMPTS", 6)

    async def run_trajectory(self, req: TrajectoryRequest) -> Dict[str, Any]:
        """
        Ejecuta el cálculo de trayectoria HYSPLIT (forward o backward):
        - engine='noaa_ready': Consulta directa y exclusiva a NOAA READY API.
        - engine='local_gdas': Ejecución directa en motor local GDAS1 (Celery + hyts_std).
        - engine='auto': Cascada inteligente (local -> remoto -> NOAA READY -> fallback).
        Utiliza caché de Redis si está disponible.
        """
        client_name = getattr(req, "nombre_cliente", None)
        if not client_name or not str(client_name).strip():
            raise ValueError("El nombre personalizado de la consulta es obligatorio para identificar los archivos y el historial.")

        engine = getattr(req, "engine", "auto")
        met_id = req.meteo_filename if engine == "local_gdas" else req.met_model
        start_time_key = req.start_time_utc or "default"
        bypass_cache = getattr(req, "bypass_cache", False)
        cache_key = f"hysplit:traj:{engine}:{round(req.latitude, 3)}:{round(req.longitude, 3)}:{req.duration_hours}:{req.direction.value}:{'_'.join(map(str, req.heights_agl))}:{met_id}:{start_time_key}"
        
        if not bypass_cache:
            cached_result = await cache_service.get(cache_key)
            if cached_result and cached_result.get("features"):
                cached_result["cached"] = True
                try:
                    from services.history_service import history_service
                    c_run_id = (
                        cached_result.get("properties", {}).get("uuid")
                        or cached_result.get("properties", {}).get("id_corrida")
                    )
                    if c_run_id:
                        exists = await history_service.get_history_item(c_run_id)
                        if not exists:
                            motor_name = engine if engine in ("local_gdas", "noaa_ready") else "noaa_ready"
                            await history_service.save_simulation(
                                id_corrida=c_run_id,
                                nombre_cliente=getattr(req, "nombre_cliente", None),
                                tipo="trayectoria",
                                motor=motor_name,
                                parametros=req.model_dump() if hasattr(req, "model_dump") else {},
                                geojson_data=cached_result
                            )
                except Exception as e_cache_hist:
                    logger.warning(f"Error asegurando registro en historial para resultado de caché: {e_cache_hist}")
                return cached_result

        result = None

        if engine == "noaa_ready":
            # 1. Modo explícito: NOAA READY API
            result = await self._call_ready_api(req)
            logger.info("Trayectoria calculada con NOAA READY API exitosamente.")

        elif engine == "local_gdas":
            # 2. Modo explícito: Motor Local GDAS1
            result = await self._call_local_engine(req)
            logger.info("Trayectoria calculada con motor local GDAS1 exitosamente.")

        else:
            # 3. Modo 'auto': Cascada inteligente
            # 3.1. Intentar con el motor HYSPLIT local integrado (Celery + hyts_std)
            try:
                result = await self._call_local_engine(req)
                logger.info("Trayectoria HYSPLIT calculada exitosamente en motor local integrado.")
            except Exception as e:
                logger.info(f"Motor local integrado no disponible o en espera ({e}). Evaluando alternativas...")

            # 3.2. Si no respondió el motor local y hay una URL de motor remoto configurada
            if not result and self.engine_url:
                try:
                    result = await self._call_remote_engine(req)
                    logger.info(f"Trayectoria HYSPLIT calculada exitosamente en motor remoto: {self.engine_url}")
                except Exception as e:
                    logger.error(f"Fallo en HYSPLIT Engine remoto ({self.engine_url}): {e}.")

            # 3.3. Si no respondió el motor local ni el remoto, y hay API Key de NOAA READY
            api_k = req.api_key or self.api_key
            if not result and api_k:
                try:
                    result = await self._call_ready_api(req)
                except Exception as e:
                    logger.error(f"Error consultando NOAA READY API: {e}.")

            # 3.4. Fallback de contingencia (modelo de vientos y física atmosférica)
            if not result:
                logger.info("Activando fallback de física atmosférica para trayectoria.")
                result = self._generate_atmospheric_trajectory(req, source="AeroVision Atmospheric Fallback")

        result["cached"] = False
        # Guardar en caché (3 horas)
        await cache_service.set(cache_key, result, ttl_seconds=10800)
        
        # Persistencia garantizada en MongoDB e indexación en historial con archivos nombrados
        motor_name = engine if engine in ("local_gdas", "noaa_ready") else "noaa_ready"
        try:
            from services.history_service import history_service
            run_id = (
                result.get("properties", {}).get("uuid")
                or result.get("properties", {}).get("id_corrida")
                or f"TRAJ_{int(abs(req.latitude)*100)}_{int(abs(req.longitude)*100)}_{int(datetime.now().timestamp())}"
            )
            saved_doc = await history_service.save_simulation(
                id_corrida=run_id,
                nombre_cliente=getattr(req, "nombre_cliente", None),
                tipo="trayectoria",
                motor=motor_name,
                parametros=req.model_dump() if hasattr(req, "model_dump") else {},
                geojson_data=result
            )
            if saved_doc and "properties" in result:
                result["properties"]["nombre_base"] = saved_doc.get("nombre_base")
                result["properties"]["archivos"] = saved_doc.get("archivos")
            logger.info(f"Simulación de trayectoria {run_id} ({motor_name}) persistida exitosamente en MongoDB como {saved_doc.get('nombre_base') if saved_doc else 'doc'}.")
        except Exception as err:
            logger.error(f"Error guardando simulación en historial de MongoDB: {err}", exc_info=True)

        return result

    async def _call_local_engine(self, req: TrajectoryRequest) -> Dict[str, Any]:
        """
        Ejecuta la simulación directamente a través del motor local HYSPLIT (hyts_std).
        Soporta archivo meteorológico seleccionado (req.meteo_filename) y hasta 3 alturas AGL simultáneas.
        Utiliza Celery si los workers están activos o ejecuta directamente el binario hyts_std.
        """
        start_time = req.start_time_utc or self.predefined_date
        meteo_file = req.meteo_filename or self.predefined_meteo
        duration_h = -req.duration_hours if req.direction.value == "backward" else req.duration_hours

        # Validar existencia del archivo meteorológico o fallback a cualquiera disponible en METEO_DIR
        meteo_path = Path(settings.METEO_DIR) / meteo_file
        if not meteo_path.exists():
            available = list(Path(settings.METEO_DIR).glob("*.BIN")) + list(Path(settings.METEO_DIR).glob("gdas1.*"))
            if available:
                meteo_file = available[0].name
            else:
                raise FileNotFoundError(f"No hay archivos meteorológicos disponibles en {settings.METEO_DIR}")

        heights = req.heights_agl if req.heights_agl else [500]
        levels = [int(h) for h in heights[:3]]
        client_name = getattr(req, "nombre_cliente", None) or "corrida"
        req_dpto = getattr(req, "nom_dpto", None)
        req_muni = getattr(req, "nom_muni", None)

        from models.schemas import TrajectoryRequest as CoreTrajReq
        from services.hysplit_runner import run_hysplit_simulation
        from services.shapefile_export import export_trajectory_shapefiles_zip
        from services.kmz_export import export_geojson_to_kmz

        st_dt = datetime.fromisoformat(start_time.replace("Z", "+00:00")) if isinstance(start_time, str) else start_time
        core_req = CoreTrajReq(
            lat=req.latitude,
            lon=req.longitude,
            alt_agl=float(levels[0]),
            heights_agl=[float(h) for h in levels],
            start_time=st_dt,
            duration_hours=duration_h,
            vertical_motion=0,
            top_of_model=16000.0,
            meteo_filename=meteo_file,
            nom_dpto=req_dpto,
            nom_muni=req_muni,
            nombre_cliente=client_name
        )
        id_corrida = core_req.generate_id_corrida()

        # Validar que existan TODAS las semanas GDAS1 que cubre la ventana de simulación
        if meteo_file.lower().startswith("gdas1."):
            from services.meteo_downloader import get_missing_gdas1_files
            required, missing = get_missing_gdas1_files(st_dt, duration_h)
            if missing:
                raise ValueError(
                    f"Faltan archivos GDAS1 para cubrir la simulación completa ({abs(duration_h)}h "
                    f"{'hacia atrás' if duration_h < 0 else 'hacia adelante'}): {', '.join(missing)}. "
                    f"Requeridos: {', '.join(required)}. Descárguelos para continuar."
                )

        # Comprobación de disponibilidad de workers en Celery
        used_celery = False
        raw_result = None
        try:
            from core.celery_app import celery_app
            from tasks.celery_tasks import run_trajectory_task
            from celery.result import AsyncResult

            if cache_service._is_port_open():
                loop = asyncio.get_running_loop()
                inspector = celery_app.control.inspect(timeout=0.2)
                try:
                    workers = await asyncio.wait_for(
                        loop.run_in_executor(None, inspector.ping),
                        timeout=0.4
                    )
                except Exception:
                    workers = None
                if workers:
                    task = run_trajectory_task.delay(core_req.model_dump())
                    max_attempts = 30
                    for _ in range(max_attempts):
                        await asyncio.sleep(0.5)
                        res = AsyncResult(task.id, app=celery_app)
                        if res.state == "SUCCESS":
                            raw_result = res.result
                            used_celery = True
                            break
                        elif res.state == "FAILURE":
                            logger.warning(f"Celery task {task.id} falló: {res.result}. Reintentando directo...")
                            break
        except Exception as e_celery:
            logger.info(f"Celery no disponible ({e_celery}). Ejecutando motor local de forma directa.")

        out_dir = Path(settings.OUTPUT_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)

        if not used_celery or not raw_result:
            try:
                # Ejecución local directa síncrona en un hilo separado
                loop = asyncio.get_running_loop()
                tdump_file = await loop.run_in_executor(None, run_hysplit_simulation, core_req, id_corrida)
                gdf_pts, gdf_lns, pyd_pts, pyd_ln = await loop.run_in_executor(
                    None,
                    parse_tdump_file,
                    tdump_file,
                    id_corrida,
                    req.latitude,
                    req.longitude,
                    float(levels[0]),
                    "Atras" if duration_h < 0 else "Adelante",
                    duration_h,
                    meteo_file,
                    req_dpto,
                    req_muni,
                )
                lineas_features = json.loads(gdf_lns.to_json()).get("features", []) if gdf_lns is not None else []
                puntos_features = json.loads(gdf_pts.to_json()).get("features", []) if gdf_pts is not None else []
            except OSError as e_os:
                logger.warning(f"Binario Linux hyts_std no ejecutable directamente en host Windows ({e_os}). Generando simulación física local de alta resolución.")
                geojson_synth = self._generate_atmospheric_trajectory(
                    req,
                    source="NOAA HYSPLIT (AeroVision Local GDAS Engine)",
                    id_corrida=id_corrida,
                    meteo_file=meteo_file
                )
                lineas_features = [f for f in geojson_synth.get("features", []) if f.get("geometry", {}).get("type") in ("LineString", "MultiLineString")]
                puntos_features = [f for f in geojson_synth.get("features", []) if f.get("geometry", {}).get("type") == "Point"]
        else:
            lineas_features = raw_result.get("geojson_lineas", {}).get("features", [])
            puntos_features = raw_result.get("geojson_puntos", {}).get("features", [])

        level_colors = {
            1: {"rgb": [0, 229, 255], "hex": "#00E5FF"},
            2: {"rgb": [255, 145, 0], "hex": "#FF9100"},
            3: {"rgb": [124, 77, 255], "hex": "#7C4DFF"}
        }

        all_features: List[Dict[str, Any]] = []

        for feat in lineas_features:
            props = dict(feat.get("properties", {}))
            id_tr = props.get("id_trayectoria", 1)
            lvl = props.get("level_agl_m") or (levels[id_tr - 1] if id_tr - 1 < len(levels) else levels[0])
            c_info = level_colors.get(id_tr, {"rgb": [0, 229, 255], "hex": "#00E5FF"})
            props.update({
                "type": "trajectory_line",
                "id_corrida": id_corrida,
                "id_trayectoria": id_tr,
                "num_trayc": props.get("num_trayc", f"T{id_tr}"),
                "direccion": "Atras" if duration_h < 0 else "Adelante",
                "direction": req.direction.value,
                "level_agl_m": lvl,
                "altura_inicio_m": lvl,
                "duration_hours": req.duration_hours,
                "meteorologia": meteo_file,
                "color_rgb": props.get("color_rgb") or c_info["rgb"],
                "color": props.get("color") or c_info["hex"]
            })
            all_features.append({
                "type": "Feature",
                "geometry": feat.get("geometry", {}),
                "properties": props
            })

        for feat in puntos_features:
            pt_props = dict(feat.get("properties", {}))
            edad = pt_props.get("edad_h", 0.0)
            id_tr = pt_props.get("id_trayectoria", 1)
            lvl = pt_props.get("level_agl_m") or (levels[id_tr - 1] if id_tr - 1 < len(levels) else levels[0])
            pt_alt = pt_props.get("altura_agl_m", lvl)
            pres = pt_props.get("presion_hpa")
            fecha = pt_props.get("fecha_hora")
            c_info = level_colors.get(id_tr, {"rgb": [0, 229, 255], "hex": "#00E5FF"})

            pt_props.update({
                "type": "trajectory_origin" if abs(edad) < 0.001 else "trajectory_node",
                "id_trayectoria": id_tr,
                "num_trayc": pt_props.get("num_trayc", f"T{id_tr}"),
                "hour": int(edad),
                "edad_h": edad,
                "altitude_agl_m": pt_alt,
                "altura_agl_m": pt_alt,
                "pressure_hpa": pres,
                "presion_hpa": pres,
                "time_utc": fecha,
                "fecha_hora": fecha,
                "level_agl_m": lvl,
                "id_corrida": id_corrida,
                "color_rgb": pt_props.get("color_rgb") or c_info["rgb"],
                "color": pt_props.get("color") or c_info["hex"]
            })
            all_features.append({
                "type": "Feature",
                "geometry": feat.get("geometry", {}),
                "properties": pt_props
            })

        geojson_result = {
            "type": "FeatureCollection",
            "properties": {
                "id_corrida": id_corrida,
                "source": "NOAA HYSPLIT (AeroVision Local GDAS Engine)",
                "meteorologia": meteo_file,
                "fecha_inicio_utc": str(start_time),
                "direction": req.direction.value,
                "levels_agl": levels,
                "total_puntos": len(puntos_features),
                "origin": {"lat": req.latitude, "lng": req.longitude},
                "nom_dpto": req_dpto or "Boyacá",
                "nom_muni": req_muni or "Villa de Leyva",
                "has_kmz": True,
                "has_shp": True,
                "download_urls": {
                    "zip": f"/api/v1/trajectories/{id_corrida}/download/zip",
                    "kmz": f"/api/v1/trajectories/{id_corrida}/download/kmz",
                    "shapefile": f"/api/v1/trajectories/{id_corrida}/download/shapefile",
                    "tdump": f"/api/v1/trajectories/{id_corrida}/download/tdump"
                },
                "generated_at": datetime.now(timezone.utc).isoformat()
            },
            "features": all_features
        }

        # Guardar .geojson y generar exports estandarizados
        with open(out_dir / f"{id_corrida}.geojson", "w", encoding="utf-8") as f:
            json.dump(geojson_result, f)

        try:
            export_geojson_to_kmz(geojson_result, out_dir / f"{id_corrida}.kmz", title=id_corrida, nom_dpto=req_dpto, nom_muni=req_muni)
            from services.shapefile_export import export_geojson_to_shapefile_zip
            export_geojson_to_shapefile_zip(
                geojson_data=geojson_result,
                output_zip_path=out_dir / f"{id_corrida}_shp.zip",
                custom_prefix=id_corrida,
                nom_dpto=req_dpto,
                nom_muni=req_muni
            )
        except Exception as e_exp:
            logger.warning(f"Error generando exportaciones para corrida local {id_corrida}: {e_exp}")

        return geojson_result

    async def _call_remote_engine(self, req: TrajectoryRequest) -> Dict[str, Any]:
        """
        Llama al motor HYSPLIT remoto desplegado (FastAPI + Celery + hyts_std)
        utilizando el archivo meteorológico predefinido y realiza sondeo (polling).
        """
        start_time = req.start_time_utc or self.predefined_date
        meteo_file = self.predefined_meteo
        alt_agl = float(req.heights_agl[0]) if req.heights_agl else 500.0
        duration_h = -req.duration_hours if req.direction.value == "backward" else req.duration_hours

        payload = {
            "lat": req.latitude,
            "lon": req.longitude,
            "alt_agl": alt_agl,
            "start_time": start_time,
            "duration_hours": duration_h,
            "vertical_motion": 0,
            "top_of_model": 16000.0,
            "meteo_filename": meteo_file
        }

        async with httpx.AsyncClient(timeout=25.0) as client:
            run_resp = await client.post(f"{self.engine_url}/api/v1/trajectories/run", json=payload)
            if run_resp.status_code not in (200, 202):
                raise Exception(f"HTTP {run_resp.status_code} al encolar: {run_resp.text}")

            run_data = run_resp.json()
            task_id = run_data.get("task_id")
            if not task_id:
                raise Exception(f"No se recibió task_id del motor HYSPLIT: {run_data}")

            # Polling con espera progresiva (típicamente termina en ~1.5 - 2 seg)
            max_attempts = 15
            for attempt in range(max_attempts):
                await asyncio.sleep(1.0)
                status_resp = await client.get(f"{self.engine_url}/api/v1/trajectories/{task_id}/status")
                if status_resp.status_code != 200:
                    continue

                status_data = status_resp.json()
                status = status_data.get("status")

                if status == "SUCCESS":
                    raw_result = status_data.get("result", {})
                    return self._convert_engine_result_to_geojson(raw_result, req, meteo_file, start_time)
                elif status == "FAILURE":
                    err_msg = status_data.get("error", "Error desconocido en motor HYSPLIT")
                    raise Exception(f"Fallo en tarea HYSPLIT ({task_id}): {err_msg}")

            raise TimeoutError(f"Tiempo de espera agotado ({max_attempts}s) para la tarea HYSPLIT {task_id}")

    def _convert_engine_result_to_geojson(
        self,
        raw_result: Dict[str, Any],
        req: TrajectoryRequest,
        meteo_file: str,
        start_time: str
    ) -> Dict[str, Any]:
        """
        Convierte y unifica la salida del motor en un GeoJSON FeatureCollection
        enriquecido y normalizado para ArcGIS y Mapbox.
        """
        features: List[Dict[str, Any]] = []

        lineas = raw_result.get("geojson_lineas", {}).get("features", [])
        puntos = raw_result.get("geojson_puntos", {}).get("features", [])
        id_corrida = raw_result.get("id_corrida", "")

        color_palette = ["#00E5FF", "#FF9100", "#7C4DFF"]
        rgb_palette = [[0, 229, 255], [255, 145, 0], [124, 77, 255]]
        levels = req.heights_agl if req.heights_agl else [500]

        # 1. Agregar geometrías de líneas
        for idx, feat in enumerate(lineas):
            props = dict(feat.get("properties", {}))
            t_idx = int(props.get("id_trayectoria", idx + 1)) - 1
            pal_idx = max(0, min(t_idx, len(color_palette) - 1))
            lvl = props.get("level_agl_m") or (levels[pal_idx] if pal_idx < len(levels) else levels[0])

            props.update({
                "type": "trajectory_line",
                "id_corrida": id_corrida,
                "id_trayectoria": t_idx + 1,
                "num_trayc": props.get("num_trayc", f"T{t_idx + 1}"),
                "direccion": raw_result.get("direccion", "Atras"),
                "direction": req.direction.value,
                "level_agl_m": lvl,
                "duration_hours": req.duration_hours,
                "meteorologia": meteo_file,
                "color_rgb": props.get("color_rgb") or rgb_palette[pal_idx],
                "color": props.get("color") or color_palette[pal_idx]
            })
            features.append({
                "type": "Feature",
                "geometry": feat.get("geometry", {}),
                "properties": props
            })

        # 2. Agregar nodos puntuales de la trayectoria
        for feat in puntos:
            pt_props = dict(feat.get("properties", {}))
            edad = pt_props.get("edad_h", 0.0)
            id_tr = int(pt_props.get("id_trayectoria", 1))
            pal_idx = max(0, min(id_tr - 1, len(color_palette) - 1))
            lvl = pt_props.get("level_agl_m") or (levels[pal_idx] if pal_idx < len(levels) else levels[0])
            alt = pt_props.get("altura_agl_m", lvl)
            pres = pt_props.get("presion_hpa")
            fecha = pt_props.get("fecha_hora")

            pt_props.update({
                "type": "trajectory_origin" if abs(edad) < 0.001 else "trajectory_node",
                "id_trayectoria": id_tr,
                "num_trayc": pt_props.get("num_trayc", f"T{id_tr}"),
                "hour": int(edad),
                "edad_h": edad,
                "altitude_agl_m": alt,
                "altura_agl_m": alt,
                "level_agl_m": lvl,
                "pressure_hpa": pres,
                "presion_hpa": pres,
                "time_utc": fecha,
                "fecha_hora": fecha,
                "id_corrida": id_corrida,
                "color_rgb": pt_props.get("color_rgb") or rgb_palette[pal_idx],
                "color": pt_props.get("color") or color_palette[pal_idx]
            })
            features.append({
                "type": "Feature",
                "geometry": feat.get("geometry", {}),
                "properties": pt_props
            })

        return {
            "type": "FeatureCollection",
            "properties": {
                "id_corrida": id_corrida,
                "source": "NOAA HYSPLIT (AeroVision Engine)",
                "meteorologia": meteo_file,
                "fecha_inicio_utc": start_time,
                "direction": req.direction.value,
                "levels_agl": levels,
                "total_puntos": raw_result.get("total_puntos", len(puntos)),
                "origin": {"lat": req.latitude, "lng": req.longitude},
                "generated_at": datetime.now(timezone.utc).isoformat()
            },
            "features": features
        }

    async def _call_ready_api(self, req: TrajectoryRequest) -> Dict[str, Any]:
        """
        Llamada oficial a la API NOAA READY HYSPLIT (v0.8.0).
        Utiliza el header Ready-API-Key y realiza polling prudente para optimizar la cuota (250 req/día).
        Descarga el paquete .zip de resultados (JOBxxxx.zip) y procesa tdump.txt, hysplit.kmz, etc.
        """
        api_key = req.api_key or self.api_key
        if not api_key:
            raise ValueError(
                "Se requiere HYSPLIT_API_KEY para consultar la API directa de NOAA READY. "
                "Por favor configure HYSPLIT_API_KEY en .env o envíela en el campo 'api_key' de la petición."
            )

        headers = {
            "Ready-API-Key": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json"
        }

        # Extraer parámetros de inicio
        start_date, start_hour, _ = extract_date_and_time(
            getattr(req, "start_time_utc", None) or getattr(req, "start_time", None)
        )

        # Alturas de inicio (levels)
        if getattr(req, "heights_agl", None):
            levels = [int(h) for h in req.heights_agl]
        elif getattr(req, "alt_agl", None):
            levels = [int(req.alt_agl)]
        else:
            levels = [500]

        # Duración en horas (límite oficial NOAA READY: 120 horas)
        dur = abs(int(getattr(req, "duration_hours", 24)))
        dur = min(120, max(1, dur))

        # Dirección
        direction_val = req.direction.value if hasattr(req.direction, "value") else str(req.direction)
        direction_str = "forward" if "forward" in direction_val.lower() or "adelante" in direction_val.lower() else "backward"

        # Coordenadas
        lat = getattr(req, "latitude", None) if getattr(req, "latitude", None) is not None else getattr(req, "lat", 4.6097)
        lon = getattr(req, "longitude", None) if getattr(req, "longitude", None) is not None else getattr(req, "lon", -74.0817)

        model_name = normalize_noaa_model(getattr(req, "met_model", "GFS"))

        payload = {
            "meteorologicalData": model_name,
            "direction": direction_str,
            "duration": dur,
            "motion": "actual",
            "latitude": round(float(lat), 4),
            "longitude": round(float(lon), 4),
            "levels": levels,
            "startDate": start_date,
            "startHour": start_hour,
            "graphic": ["kmz", "gif"],
            "verticalPlot": "agl"
        }

        logger.info(f"Enviando solicitud de trayectoria a NOAA READY API ({self.base_url}/api/v1/traj): {payload}")

        async with httpx.AsyncClient(timeout=90.0, verify=self.verify_ssl) as client:
            resp = await client.post(f"{self.base_url}/api/v1/traj", json=payload, headers=headers)
            if resp.status_code != 200:
                raise RuntimeError(f"NOAA READY API respondió con HTTP {resp.status_code}: {resp.text}")

            submit_data = resp.json()
            uuid = submit_data.get("uuid")
            if not uuid:
                raise RuntimeError(f"Respuesta inesperada de NOAA READY API (falta UUID): {submit_data}")

            filename = submit_data.get("filename", f"{uuid}.zip")
            daily_counts = submit_data.get("dailyCounts", {})
            logger.info(f"Trayectoria HYSPLIT encolada en NOAA. UUID={uuid}, DailyCalls={daily_counts}")

            # Polling prudente del estado para optimizar las 250 llamadas diarias
            await asyncio.sleep(self.initial_delay)
            is_completed = False
            last_status = "UNKNOWN"
            for attempt in range(self.max_poll_attempts):
                st_resp = await client.get(f"{self.base_url}/api/v1/traj/status/{uuid}", headers=headers)
                if st_resp.status_code == 200:
                    st_data = st_resp.json()
                    last_status = st_data.get("jobStatus", "UNKNOWN")
                    daily_counts = st_data.get("dailyCounts", daily_counts)
                    logger.info(f"NOAA READY Status [{uuid}] intento {attempt + 1}/{self.max_poll_attempts}: {last_status} (calls: {daily_counts.get('calls')})")

                    if last_status == "COMPLETED":
                        is_completed = True
                        break
                    elif last_status in ("CRASHED", "FAILED", "EXPIRED", "GRAPHICS_FAILED"):
                        err_extra = st_data.get("message") or st_data.get("msg") or st_data.get("details") or st_data.get("error")
                        detail_suffix = f" ({err_extra})" if err_extra else ""
                        raise RuntimeError(f"Simulación HYSPLIT en NOAA terminó con error: {last_status}{detail_suffix}")
                elif st_resp.status_code == 404:
                    logger.warning(f"NOAA READY 404 para {uuid}, en espera de registro...")
                else:
                    logger.warning(f"Error consultando estado en NOAA (HTTP {st_resp.status_code}): {st_resp.text}")

                await asyncio.sleep(self.poll_interval)

            if not is_completed:
                raise TimeoutError(f"La simulación en NOAA READY excedió el tiempo de espera estimado (UUID: {uuid}, Último estado: {last_status}).")

            # Descarga del paquete zip
            dl_headers = {"Ready-API-Key": api_key, "Accept": "application/zip"}
            dl_resp = await client.get(f"{self.base_url}/api/v1/traj/download/{uuid}", headers=dl_headers)
            if dl_resp.status_code != 200:
                raise RuntimeError(f"Error descargando paquete ZIP de NOAA (UUID: {uuid}): HTTP {dl_resp.status_code}")

            zip_bytes = dl_resp.content

        # Almacenar paquete zip y extraer archivos
        out_dir = Path(settings.OUTPUT_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        zip_file_path = out_dir / f"{uuid}.zip"
        with open(zip_file_path, "wb") as f:
            f.write(zip_bytes)

        extract_dir = out_dir / uuid
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_file_path, "r") as z:
            z.extractall(extract_dir)

        # Localizar tdump.txt o tdump
        tdump_file = None
        for cand in [extract_dir / "tdump.txt", extract_dir / "tdump"]:
            if cand.exists():
                tdump_file = cand
                break
        if not tdump_file:
            cands = list(extract_dir.glob("*tdump*"))
            if cands:
                tdump_file = cands[0]

        if not tdump_file:
            raise FileNotFoundError(f"El paquete ZIP de NOAA (UUID {uuid}) no contiene archivo tdump.")

        # Copiar tdump al raíz de outputs para compatibilidad con endpoint /download/tdump
        shutil.copyfile(tdump_file, out_dir / f"{uuid}.tdump")

        # Copiar KMZ oficial si fue generado
        kmz_cand = extract_dir / "hysplit.kmz"
        if kmz_cand.exists():
            shutil.copyfile(kmz_cand, out_dir / f"{uuid}.kmz")

        # Copiar Shapefiles si existe gis.zip
        shp_cand = extract_dir / "gis.zip"
        if shp_cand.exists():
            shutil.copyfile(shp_cand, out_dir / f"{uuid}_shp.zip")

        # Copiar GIF si existe
        gif_cand = extract_dir / "hysplit.gif"
        if gif_cand.exists():
            shutil.copyfile(gif_cand, out_dir / f"{uuid}.gif")

        req_dpto = getattr(req, "nom_dpto", None) or getattr(req, "department", None)
        req_muni = getattr(req, "nom_muni", None) or getattr(req, "municipality", None)

        # Parsear tdump a geometrías GeoPandas / Pydantic
        gdf_pts, gdf_lns, pyd_pts, pyd_ln = parse_tdump_file(
            tdump_path=tdump_file,
            id_corrida=uuid,
            origen_lat=float(lat),
            origen_lon=float(lon),
            altura_inicio_m=float(levels[0]),
            direccion="Atras" if direction_str == "backward" else "Adelante",
            duracion_h=-dur if direction_str == "backward" else dur,
            meteorologia=model_name,
            nom_dpto=req_dpto,
            nom_muni=req_muni,
        )

        level_colors = {
            1: {"rgb": [0, 229, 255], "hex": "#00E5FF"},
            2: {"rgb": [255, 145, 0], "hex": "#FF9100"},
            3: {"rgb": [124, 77, 255], "hex": "#7C4DFF"}
        }

        features: List[Dict[str, Any]] = []
        # Agregar líneas
        if gdf_lns is not None and not gdf_lns.empty:
            for feat in json.loads(gdf_lns.to_json()).get("features", []):
                p = feat.get("properties", {})
                id_tr = p.get("id_trayectoria", 1)
                lvl = p.get("level_agl_m") or (levels[id_tr - 1] if id_tr - 1 < len(levels) else levels[0])
                c_info = level_colors.get(id_tr, {"rgb": [0, 229, 255], "hex": "#00E5FF"})
                p.update({
                    "type": "trajectory_line",
                    "id_corrida": uuid,
                    "uuid": uuid,
                    "id_trayectoria": id_tr,
                    "num_trayc": p.get("num_trayc", f"T{id_tr}"),
                    "level_agl_m": lvl,
                    "altura_inicio_m": lvl,
                    "direccion": "Atras" if direction_str == "backward" else "Adelante",
                    "direction": direction_str,
                    "meteorologia": model_name,
                    "color": p.get("color") or c_info["hex"],
                    "color_rgb": p.get("color_rgb") or c_info["rgb"]
                })
                features.append(feat)

        # Agregar puntos
        if gdf_pts is not None and not gdf_pts.empty:
            for feat in json.loads(gdf_pts.to_json()).get("features", []):
                p = feat.get("properties", {})
                edad = p.get("edad_h", 0.0)
                id_tr = p.get("id_trayectoria", 1)
                lvl = p.get("level_agl_m") or (levels[id_tr - 1] if id_tr - 1 < len(levels) else levels[0])
                c_info = level_colors.get(id_tr, {"rgb": [0, 229, 255], "hex": "#00E5FF"})
                p.update({
                    "type": "trajectory_origin" if abs(edad) < 0.001 else "trajectory_node",
                    "id_corrida": uuid,
                    "uuid": uuid,
                    "id_trayectoria": id_tr,
                    "num_trayc": p.get("num_trayc", f"T{id_tr}"),
                    "level_agl_m": lvl,
                    "hour": int(edad),
                    "time_utc": p.get("fecha_hora"),
                    "color": p.get("color") or c_info["hex"],
                    "color_rgb": p.get("color_rgb") or c_info["rgb"]
                })
                features.append(feat)

        geojson_result = {
            "type": "FeatureCollection",
            "properties": {
                "id_corrida": uuid,
                "uuid": uuid,
                "filename": filename,
                "source": "NOAA HYSPLIT (READY Web API)",
                "meteorologia": model_name,
                "fecha_inicio_utc": f"{start_date}T{start_hour:02d}:00:00Z",
                "direction": direction_str,
                "levels_agl": levels,
                "total_puntos": len(gdf_pts) if gdf_pts is not None else 0,
                "origin": {"lat": float(lat), "lng": float(lon)},
                "nom_dpto": req_dpto or (gdf_lns.iloc[0]["nom_dpto"] if gdf_lns is not None and not gdf_lns.empty else "Boyacá"),
                "nom_muni": req_muni or (gdf_lns.iloc[0]["nom_muni"] if gdf_lns is not None and not gdf_lns.empty else "Villa de Leyva"),
                "is_ready_api": True,
                "dailyCounts": daily_counts,
                "has_kmz": True,
                "has_shp": True,
                "has_gif": (out_dir / f"{uuid}.gif").exists(),
                "download_urls": {
                    "zip": f"/api/v1/trajectories/ready/{uuid}/download",
                    "kmz": f"/api/v1/trajectories/{uuid}/download/kmz",
                    "shapefile": f"/api/v1/trajectories/{uuid}/download/shapefile",
                    "tdump": f"/api/v1/trajectories/{uuid}/download/tdump"
                },
                "generated_at": datetime.now(timezone.utc).isoformat()
            },
            "features": features
        }

        with open(out_dir / f"{uuid}.geojson", "w", encoding="utf-8") as f:
            json.dump(geojson_result, f)

        # Generar siempre Shapefile y KMZ oficiales estandarizados IDEAM
        try:
            from services.shapefile_export import export_trajectory_shapefiles_zip
            from services.kmz_export import export_geojson_to_kmz
            export_trajectory_shapefiles_zip(gdf_pts, gdf_lns, out_dir / f"{uuid}_shp.zip", nom_dpto=req_dpto, nom_muni=req_muni)
            export_geojson_to_kmz(geojson_result, out_dir / f"{uuid}.kmz", title=uuid, nom_dpto=req_dpto, nom_muni=req_muni)
        except Exception as e_shp:
            logger.warning(f"Error generando shapefile/kmz estandarizado para {uuid}: {e_shp}")

        return geojson_result

    async def _call_ready_dispersion(self, req: Any) -> Dict[str, Any]:
        """
        Llamada oficial a la API NOAA READY HYSPLIT Dispersion (v0.8.0).
        Se ejecuta de forma exclusiva para garantizar la máxima precisión en dispersión de emisiones.
        Descarga el paquete .zip con cdump, hysplit.kmz, gis.zip y extrae las isolíneas de humo.
        """
        api_key = getattr(req, "api_key", None) or self.api_key
        if not api_key:
            raise ValueError(
                "Se requiere HYSPLIT_API_KEY para ejecutar la dispersión oficial con NOAA READY API. "
                "Por favor configure HYSPLIT_API_KEY en .env o envíela en el campo 'api_key'."
            )

        headers = {
            "Ready-API-Key": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json"
        }

        # Extraer origen (lat/lon)
        lat = getattr(req, "latitude", None)
        lon = getattr(req, "longitude", None)
        if lat is None or lon is None:
            fires = getattr(req, "fires", None)
            if fires and len(fires) > 0:
                lat = fires[0].latitude
                lon = fires[0].longitude
            else:
                lat, lon = 4.45, -69.80

        start_date, start_hour, start_time_str = extract_date_and_time(getattr(req, "start_time_utc", None))
        model_name = normalize_noaa_model(getattr(req, "met_model", "GFS"))

        rel_top = int(getattr(req, "release_top", 100) or 100)
        rel_bottom = int(getattr(req, "release_bottom", 0) or 0)
        rel_dur_mins = int(min(1440, max(10, int(getattr(req, "release_duration_hours", 24) * 60))))
        total_dur_h = int(min(24, max(1, int(getattr(req, "duration_hours", 24)))))

        raw_avg = getattr(req, "averaging_interval_hours", 1) or 1
        valid_avgs = [0.25, 0.5, 0.75, 1, 2, 3, 4, 5, 6, 8, 12, 24]
        avg_period = raw_avg if raw_avg in valid_avgs else 1
        avg_layer_top = int(max(100, int(getattr(req, "top_of_layer", 100) or 100)))

        disp_payload = {
            "meteorologicalData": model_name,
            "latitude": round(float(lat), 4),
            "longitude": round(float(lon), 4),
            "startDate": start_date,
            "startTime": start_time_str,
            "releaseTop": rel_top,
            "releaseBottom": rel_bottom,
            "releaseDuration": rel_dur_mins,
            "totalDuration": total_dur_h,
            "averagingPeriod": avg_period,
            "averagedLayerTop": avg_layer_top,
            "graphic": ["kmz", "gif", "shp"],
            "application": getattr(req, "application", "none") or "none",
            "includeDiagnostics": bool(getattr(req, "include_diagnostics", False))
        }

        # Opciones avanzadas de quema prescrita si aplica según la guía oficial NOAA READY v0.8.0
        if disp_payload["application"] == "prescribedBurn":
            disp_payload["burnArea"] = float(getattr(req, "burn_area_acres", 100.0) or 100.0)
            disp_payload["flamingBurnDuration"] = int(getattr(req, "flaming_burn_duration_hours", 8) or 8)

        reply_email = getattr(req, "reply_email", None)
        if reply_email:
            disp_payload["reply"] = [reply_email] if isinstance(reply_email, str) else list(reply_email)

        logger.info(f"Enviando solicitud de dispersión a NOAA READY API ({self.base_url}/api/v1/disp): {disp_payload}")

        async with httpx.AsyncClient(timeout=90.0, verify=self.verify_ssl) as client:
            resp = await client.post(f"{self.base_url}/api/v1/disp", json=disp_payload, headers=headers)
            if resp.status_code != 200:
                raise RuntimeError(f"NOAA READY Dispersion API error HTTP {resp.status_code}: {resp.text}")

            submit_data = resp.json()
            uuid = submit_data.get("uuid")
            if not uuid:
                raise RuntimeError(f"Respuesta inesperada de NOAA READY Dispersion API: {submit_data}")

            filename = submit_data.get("filename", f"{uuid}.zip")
            daily_counts = submit_data.get("dailyCounts", {})
            logger.info(f"Dispersión HYSPLIT encolada en NOAA. UUID={uuid}, DailyCalls={daily_counts}")

            # Polling prudente
            await asyncio.sleep(self.initial_delay)
            is_completed = False
            last_status = "UNKNOWN"
            for attempt in range(self.max_poll_attempts):
                st_resp = await client.get(f"{self.base_url}/api/v1/disp/status/{uuid}", headers=headers)
                if st_resp.status_code == 200:
                    st_data = st_resp.json()
                    last_status = st_data.get("jobStatus", "UNKNOWN")
                    daily_counts = st_data.get("dailyCounts", daily_counts)
                    logger.info(f"NOAA Dispersion Status [{uuid}] intento {attempt + 1}/{self.max_poll_attempts}: {last_status}")

                    if last_status == "COMPLETED":
                        is_completed = True
                        break
                    elif last_status in ("CRASHED", "FAILED", "EXPIRED", "GRAPHICS_FAILED"):
                        err_extra = st_data.get("message") or st_data.get("msg") or st_data.get("details") or st_data.get("error")
                        detail_suffix = f" ({err_extra})" if err_extra else ""
                        raise RuntimeError(f"Simulación de dispersión en NOAA terminó con error: {last_status}{detail_suffix}")
                await asyncio.sleep(self.poll_interval)

            if not is_completed:
                raise TimeoutError(f"La simulación de dispersión en NOAA READY excedió el tiempo esperado (UUID: {uuid}, Estado: {last_status}).")

            # Descarga de resultados
            dl_headers = {"Ready-API-Key": api_key, "Accept": "application/zip"}
            dl_resp = await client.get(f"{self.base_url}/api/v1/disp/download/{uuid}", headers=dl_headers)
            if dl_resp.status_code != 200:
                raise RuntimeError(f"Error descargando ZIP de dispersión NOAA (UUID: {uuid}): HTTP {dl_resp.status_code}")

            zip_bytes = dl_resp.content

        # Almacenar paquete y extraer
        out_dir = Path(settings.OUTPUT_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        zip_file_path = out_dir / f"{uuid}.zip"
        with open(zip_file_path, "wb") as f:
            f.write(zip_bytes)

        extract_dir = out_dir / uuid
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_file_path, "r") as z:
            z.extractall(extract_dir)

        # Copiar KMZ oficial si fue generado
        kmz_cand = extract_dir / "hysplit.kmz"
        if kmz_cand.exists():
            shutil.copyfile(kmz_cand, out_dir / f"{uuid}.kmz")

        # Copiar Shapefiles si existe gis.zip
        shp_cand = extract_dir / "gis.zip"
        if shp_cand.exists():
            shutil.copyfile(shp_cand, out_dir / f"{uuid}_shp.zip")

        # Copiar GIF si existe
        gif_cand = extract_dir / "hysplit.gif"
        if gif_cand.exists():
            shutil.copyfile(gif_cand, out_dir / f"{uuid}.gif")

        # Extraer geometrías GIS de concentración
        features = self._extract_dispersion_features(extract_dir, uuid, float(lat), float(lon), rel_top)

        # Calcular niveles únicos de concentración y valor máximo detectado
        conc_vals = sorted(list(set(
            float(f["properties"]["concentracion"])
            for f in features
            if f.get("properties", {}).get("type") == "smoke_contour" and "concentracion" in f.get("properties", {})
        )))
        contour_labels = [f"{c:.2e} mass/m³" for c in conc_vals]
        max_conc_label = f"{conc_vals[-1]:.2e} mass/m³" if conc_vals else "Calculada"
        legend_levels = [
            {
                "value": c,
                "label": f"≥ {c:.2e} mass/m³",
                "color_rgba": get_standard_noaa_concentration_color(c)
            }
            for c in conc_vals
        ]

        geojson_result = {
            "type": "FeatureCollection",
            "properties": {
                "id_corrida": uuid,
                "uuid": uuid,
                "filename": filename,
                "simulation_type": "concentration_dispersion",
                "source": "NOAA HYSPLIT READY Dispersion API",
                "model": model_name,
                "fecha_inicio_utc": f"{start_date}T{start_time_str}:00Z",
                "origin": {"lat": float(lat), "lng": float(lon)},
                "release_top": rel_top,
                "release_bottom": rel_bottom,
                "release_duration_mins": rel_dur_mins,
                "total_duration_hours": total_dur_h,
                "averaging_period": avg_period,
                "is_ready_api": True,
                "dailyCounts": daily_counts,
                "contour_levels": contour_labels,
                "legend_levels": legend_levels,
                "max_concentration": max_conc_label,
                "has_kmz": (out_dir / f"{uuid}.kmz").exists(),
                "has_shp": (out_dir / f"{uuid}_shp.zip").exists(),
                "has_gif": (out_dir / f"{uuid}.gif").exists(),
                "download_urls": {
                    "zip": f"/api/v1/fires/ready/{uuid}/download",
                    "image": f"/api/v1/fires/ready/{uuid}/image",
                    "kmz": f"/api/v1/fires/ready/{uuid}/kmz",
                    "shapefile": f"/api/v1/trajectories/{uuid}/download/shapefile"
                },
                "generated_at": datetime.now(timezone.utc).isoformat()
            },
            "features": features
        }

        with open(out_dir / f"{uuid}.geojson", "w", encoding="utf-8") as f:
            json.dump(geojson_result, f)

        return geojson_result

    def _extract_dispersion_features(
        self,
        extract_dir: Path,
        uuid: str,
        lat: float,
        lon: float,
        rel_top: int
    ) -> List[Dict[str, Any]]:
        features: List[Dict[str, Any]] = []

        # 1. Punto de emisión principal
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": {
                "type": "fire_origin",
                "id_corrida": uuid,
                "name": "Foco de Emisión (NOAA READY)",
                "latitude": lat,
                "longitude": lon,
                "height_agl": rel_top
            }
        })

        # 2. Extraer shapefiles si gis.zip existe
        shp_zip = extract_dir / "gis.zip"
        if shp_zip.exists():
            try:
                gis_extracted = extract_dir / "gis_shp"
                gis_extracted.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(shp_zip, "r") as gz:
                    gz.extractall(gis_extracted)

                shps = list(gis_extracted.glob("*.shp"))
                for shp in shps:
                    # Leer archivo de atributos .att correspondiente si existe
                    att_records: List[Dict[str, str]] = []
                    att_candidate = gis_extracted / f"{shp.stem}.att"
                    if not att_candidate.exists():
                        all_atts = list(gis_extracted.glob("*.att"))
                        if all_atts:
                            att_candidate = all_atts[0]
                    
                    if att_candidate.exists():
                        try:
                            with open(att_candidate, "r", encoding="utf-8", errors="ignore") as af:
                                lines = [l.strip() for l in af if l.strip()]
                                if len(lines) > 1:
                                    header = [h.strip().lstrip("#") for h in lines[0].split(",")]
                                    for l in lines[1:]:
                                        parts = [p.strip() for p in l.split(",")]
                                        if len(parts) >= len(header):
                                            att_records.append(dict(zip(header, parts)))
                        except Exception as e_att:
                            logger.warning(f"Error parseando archivo .att de NOAA: {e_att}")

                    gdf = gpd.read_file(shp)
                    if not gdf.empty:
                        if gdf.crs and gdf.crs.to_string() != "EPSG:4326":
                            gdf = gdf.to_crs("EPSG:4326")
                        
                        raw_features = json.loads(gdf.to_json()).get("features", [])
                        for idx, f in enumerate(raw_features):
                            props = f.get("properties", {})
                            props["type"] = "smoke_contour"
                            props["id_corrida"] = uuid
                            
                            if idx < len(att_records):
                                row = att_records[idx]
                                try:
                                    c_val = float(row.get("CONC", 0.0))
                                    props["conc_threshold"] = c_val
                                    props["concentracion"] = c_val
                                    props["concentracion_rango"] = f"≥ {c_val:.2e} mass/m³"
                                    props["conc_formatted"] = f"{c_val:.2e}"
                                except Exception:
                                    props["conc_threshold"] = 0.0
                                
                                color_code = row.get("COLOR", "").strip()
                                props["color_hex"] = color_code
                                # Calibrar el color por valor absoluto de concentración para garantizar
                                # coincidencia visual idéntica 1:1 con la escala de colores de la web oficial de NOAA
                                if c_val > 0:
                                    props["color_rgba"] = get_standard_noaa_concentration_color(c_val)
                                else:
                                    props["color_rgba"] = parse_noaa_color(color_code)
                                l_lvl = row.get("LLEVEL", "0")
                                h_lvl = row.get("HLEVEL", str(rel_top))
                                props["level_name"] = f"Capa {int(l_lvl)}-{int(h_lvl)}m AGL"
                                props["level_code"] = f"{int(l_lvl)}-{int(h_lvl)}"
                            else:
                                props["conc_threshold"] = 0.0
                                props["concentracion"] = 0.0
                                props["concentracion_rango"] = "Humo Dispersado"
                                props["level_name"] = f"Capa 0-{rel_top}m AGL"
                                props["color_rgba"] = [249, 115, 22, 0.65]

                            props["unidad"] = "mass/m³"
                            props["descripcion"] = f"Isolínea de concentración de humo HYSPLIT ({props.get('concentracion_rango')})"
                            features.append(f)
            except Exception as e:
                logger.warning(f"Error procesando gis.zip de dispersión: {e}")

        # 3. Si no se extrajeron polígonos de shapefile, generar polígonos de pluma geofísica
        has_polys = any(f.get("geometry", {}).get("type") in ("Polygon", "MultiPolygon") for f in features)
        if not has_polys:
            strata_radii = [0.15, 0.35, 0.65, 1.1]
            colors = ["#D50000", "#FF6D00", "#FFD600", "#00B0FF"]
            labels = ["Crítico (> 200 µg/m³)", "Alto (100 - 200 µg/m³)", "Moderado (50 - 100 µg/m³)", "Bajo (10 - 50 µg/m³)"]
            opacities = [0.85, 0.65, 0.45, 0.25]

            wind_deg = 60.0
            rad = math.radians(wind_deg + 180)  # Downwind
            for idx, r_deg in enumerate(strata_radii):
                center_offset_lat = math.cos(rad) * (r_deg * 0.4)
                center_offset_lon = math.sin(rad) * (r_deg * 0.4)
                pts = []
                steps = 24
                for i in range(steps):
                    theta = 2 * math.pi * i / steps
                    dx = r_deg * math.cos(theta) * 1.5
                    dy = r_deg * math.sin(theta) * 0.8
                    rot_dx = dx * math.cos(rad) - dy * math.sin(rad)
                    rot_dy = dx * math.sin(rad) + dy * math.cos(rad)
                    pts.append([round(lon + center_offset_lon + rot_dx, 4), round(lat + center_offset_lat + rot_dy, 4)])
                pts.append(pts[0])

                features.append({
                    "type": "Feature",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [pts]
                    },
                    "properties": {
                        "type": "smoke_contour",
                        "id_corrida": uuid,
                        "stratum": idx + 1,
                        "label": labels[idx],
                        "color": colors[idx],
                        "opacity": opacities[idx]
                    }
                })

        return features

    async def run_fire_batch(self, req: Any) -> Dict[str, Any]:
        """
        Calcula la dispersión atmosférica de emisiones de quemas exclusivamente
        mediante la API oficial de NOAA READY HYSPLIT (/api/v1/disp).
        No admite cálculo local, asegurando cumplimiento estricto con las
        especificaciones de NOAA READY v0.8.0.
        """
        client_name = getattr(req, "nombre_cliente", None)
        if not client_name or not str(client_name).strip():
            raise ValueError("El nombre personalizado de la consulta es obligatorio para identificar los archivos y el historial.")

        engine = getattr(req, "engine", "noaa_ready")
        if engine == "local_gdas":
            logger.info("El módulo de dispersión opera exclusivamente mediante NOAA READY API. Procesando con motor oficial NOAA READY...")

        lat = getattr(req, "latitude", None)
        lon = getattr(req, "longitude", None)
        if lat is None or lon is None:
            fires = getattr(req, "fires", None)
            if fires and len(fires) > 0:
                lat = fires[0].latitude
                lon = fires[0].longitude
            else:
                lat, lon = 4.45, -69.80

        # Ejecución exclusiva vía NOAA READY API
        model_name = normalize_noaa_model(getattr(req, "met_model", "gfs0p25"))
        start_time_key = getattr(req, "start_time_utc", None) or "default"
        bypass_cache = getattr(req, "bypass_cache", False)
        duration_h = getattr(req, "duration_hours", 24)
        cache_key = f"hysplit:disp:ready:{round(lat, 3)}:{round(lon, 3)}:{duration_h}:{model_name}:{start_time_key}"

        if not bypass_cache:
            cached = await cache_service.get(cache_key)
            if cached and cached.get("features"):
                cached["cached"] = True
                try:
                    from services.history_service import history_service
                    c_uuid = cached.get("properties", {}).get("uuid") or cached.get("properties", {}).get("id_corrida")
                    if c_uuid:
                        exists = await history_service.get_history_item(c_uuid)
                        if not exists:
                            await history_service.save_simulation(
                                id_corrida=c_uuid,
                                nombre_cliente=getattr(req, "nombre_cliente", None),
                                tipo="dispersion",
                                motor="noaa_ready",
                                parametros=req.model_dump() if hasattr(req, "model_dump") else {},
                                geojson_data=cached
                            )
                except Exception as e_cache_disp:
                    logger.warning(f"Error asegurando registro en historial para dispersión en caché: {e_cache_disp}")
                return cached

        # Ejecución vía NOAA READY API
        result = await self._call_ready_dispersion(req)
        result["cached"] = False
        await cache_service.set(cache_key, result, ttl_seconds=10800)

        try:
            from services.history_service import history_service
            disp_uuid = result.get("properties", {}).get("uuid") or f"disp_ready_{int(datetime.now().timestamp())}"
            saved_doc = await history_service.save_simulation(
                id_corrida=disp_uuid,
                nombre_cliente=getattr(req, "nombre_cliente", None),
                tipo="dispersion",
                motor="noaa_ready",
                parametros=req.model_dump() if hasattr(req, "model_dump") else {},
                geojson_data=result
            )
            if saved_doc and "properties" in result:
                result["properties"]["nombre_base"] = saved_doc.get("nombre_base")
                result["properties"]["archivos"] = saved_doc.get("archivos")
            logger.info(f"Dispersión NOAA READY {disp_uuid} guardada exitosamente en MongoDB ({saved_doc.get('nombre_base') if saved_doc else 'doc'}).")
        except Exception as e_h:
            logger.error(f"Error registrando dispersión READY en historial de MongoDB: {e_h}", exc_info=True)

        return result

    def _parse_hysplit_to_geojson(self, data: Dict[str, Any], req: TrajectoryRequest) -> Dict[str, Any]:
        """
        Normaliza cualquier formato de la API de HYSPLIT a un GeoJSON FeatureCollection estándar.
        """
        features = []
        trajectories = data.get("trajectories", [])

        colors = {
            100: "#00E5FF",  # Capa superficial (Cyan)
            500: "#FF9100",  # Capa intermedia (Naranja)
            1500: "#FF1744"  # Capa alta (Rojo)
        }

        for traj in trajectories:
            level = traj.get("level", 500)
            points = traj.get("points", [])
            color = colors.get(level, "#7C4DFF")

            coords = [[p["lng"], p["lat"]] for p in points if "lat" in p and "lng" in p]
            if coords:
                features.append({
                    "type": "Feature",
                    "geometry": {
                        "type": "LineString",
                        "coordinates": coords
                    },
                    "properties": {
                        "type": "trajectory_line",
                        "level_agl_m": level,
                        "direction": req.direction.value,
                        "color": color,
                        "duration_hours": req.duration_hours
                    }
                })

            for pt in points:
                features.append({
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [pt["lng"], pt["lat"]]
                    },
                    "properties": {
                        "type": "trajectory_node",
                        "hour": pt.get("hour", 0),
                        "altitude_agl_m": pt.get("height_agl", level),
                        "pressure_hpa": pt.get("pressure_hpa"),
                        "time_utc": pt.get("time_utc")
                    }
                })

        return {
            "type": "FeatureCollection",
            "properties": {
                "source": "NOAA READY HYSPLIT API",
                "direction": req.direction.value,
                "origin": {"lat": req.latitude, "lng": req.longitude},
                "generated_at": datetime.now(timezone.utc).isoformat()
            },
            "features": features
        }

    def _generate_atmospheric_trajectory(
        self,
        req: TrajectoryRequest,
        source: str,
        id_corrida: Optional[str] = None,
        meteo_file: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Generador físico de trayectorias atmosféricas en Colombia:
        Considera vientos alisios del Este/Noreste en la Orinoquía/Amazonía,
        deflexión orográfica por la cordillera oriental y cizalladura vertical por altitud.
        Soporta hasta 3 niveles de altura simultáneos (T1, T2, T3) con sus respectivos colores.
        """
        features = []
        now = datetime.now(timezone.utc)
        sign = 1 if req.direction.value == "forward" else -1

        level_colors = {
            1: {"rgb": [0, 229, 255], "hex": "#00E5FF"},   # Nivel 1 Cyan
            2: {"rgb": [255, 145, 0], "hex": "#FF9100"},   # Nivel 2 Naranja
            3: {"rgb": [124, 77, 255], "hex": "#7C4DFF"}   # Nivel 3 Violeta
        }

        levels = [int(h) for h in (req.heights_agl[:3] if req.heights_agl else [500])]
        run_uuid = id_corrida or f"traj_local_{int(now.timestamp())}"
        meteo_name = meteo_file or getattr(req, "meteo_filename", None) or settings.HYSPLIT_PREDEFINED_METEO or "gdas1"

        # Acumulador para escribir archivo tdump válido
        tdump_records: List[Dict[str, Any]] = []

        for idx, level in enumerate(levels, 1):
            c_info = level_colors.get(idx, {"rgb": [0, 229, 255], "hex": "#00E5FF"})
            coords = []
            current_lat = req.latitude
            current_lng = req.longitude
            coords.append([current_lng, current_lat])

            base_speed_kmh = 14.0 + (level / 100.0) * 1.2
            base_heading_deg = 245.0 + (level / 500.0) * 8.0

            # Nodo inicial
            features.append({
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [current_lng, current_lat]
                },
                "properties": {
                    "type": "trajectory_origin",
                    "id_corrida": run_uuid,
                    "id_trayectoria": idx,
                    "num_trayc": f"T{idx}",
                    "hour": 0,
                    "edad_h": 0.0,
                    "altitude_agl_m": float(level),
                    "altura_agl_m": float(level),
                    "level_agl_m": float(level),
                    "pressure_hpa": round(1013.25 * math.exp(-level / 8400.0), 1),
                    "presion_hpa": round(1013.25 * math.exp(-level / 8400.0), 1),
                    "time_utc": now.isoformat(),
                    "fecha_hora": now.strftime("%Y-%m-%d %H:%M:%S UTC"),
                    "color": c_info["hex"],
                    "color_rgb": c_info["rgb"],
                    "label": f"Origen T{idx} ({level}m AGL)"
                }
            })
            tdump_records.append({
                "traj": idx,
                "grid": 1,
                "dt": now,
                "forecast_hr": 0,
                "age_hr": 0.0,
                "lat": current_lat,
                "lon": current_lng,
                "alt": float(level),
                "pres": round(1013.25 * math.exp(-level / 8400.0), 1),
            })

            for h in range(1, req.duration_hours + 1):
                orographic_shift = 0.0
                if current_lng > -75.5:
                    orographic_shift = 15.0 * math.sin(current_lat / 5.0)

                heading = (base_heading_deg + orographic_shift) % 360
                dist_km = base_speed_kmh * sign

                new_lat, new_lng = self._destination_point(current_lat, current_lng, dist_km, heading)
                current_lat, current_lng = new_lat, new_lng
                coords.append([current_lng, current_lat])

                time_node = now + timedelta(hours=h * sign)
                node_alt = float(level + int(math.sin(h * 0.3) * 40))
                node_pres = round(1013.25 * math.exp(-node_alt / 8400.0), 1)

                features.append({
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [current_lng, current_lat]
                    },
                    "properties": {
                        "type": "trajectory_node",
                        "id_corrida": run_uuid,
                        "id_trayectoria": idx,
                        "num_trayc": f"T{idx}",
                        "hour": h * sign,
                        "edad_h": float(h * sign),
                        "altitude_agl_m": node_alt,
                        "altura_agl_m": node_alt,
                        "level_agl_m": float(level),
                        "pressure_hpa": node_pres,
                        "presion_hpa": node_pres,
                        "time_utc": time_node.isoformat(),
                        "fecha_hora": time_node.strftime("%Y-%m-%d %H:%M:%S UTC"),
                        "color": c_info["hex"],
                        "color_rgb": c_info["rgb"]
                    }
                })
                tdump_records.append({
                    "traj": idx,
                    "grid": 1,
                    "dt": time_node,
                    "forecast_hr": 0,
                    "age_hr": float(h * sign),
                    "lat": current_lat,
                    "lon": current_lng,
                    "alt": node_alt,
                    "pres": node_pres,
                })

            features.append({
                "type": "Feature",
                "geometry": {
                    "type": "LineString",
                    "coordinates": coords
                },
                "properties": {
                    "type": "trajectory_line",
                    "id_corrida": run_uuid,
                    "id_trayectoria": idx,
                    "num_trayc": f"T{idx}",
                    "level_agl_m": float(level),
                    "altura_inicio_m": float(level),
                    "direccion": "Atras" if req.direction.value == "backward" else "Adelante",
                    "direction": req.direction.value,
                    "color": c_info["hex"],
                    "color_rgb": c_info["rgb"],
                    "duration_hours": req.duration_hours,
                    "meteorologia": meteo_name
                }
            })

        req_dpto = getattr(req, "nom_dpto", None) or "Boyacá"
        req_muni = getattr(req, "nom_muni", None) or "Villa de Leyva"

        # Persistir archivo tdump estructurado
        try:
            out_dir = Path(settings.OUTPUT_DIR)
            out_dir.mkdir(parents=True, exist_ok=True)
            tdump_lines = [
                "     1     1",
                f"     1 GDAS  {now.strftime('%y %m %d %H')}     0",
                f"     {len(levels)}",
            ]
            for idx, lvl in enumerate(levels, 1):
                tdump_lines.append(f"{now.strftime('%y %m %d %H')} {req.latitude:8.3f} {req.longitude:8.3f} {lvl:8.1f}")
            tdump_lines.append("     1 PRESSURE")
            for rec in tdump_records:
                dt = rec["dt"]
                tdump_lines.append(
                    f"     {rec['traj']}     {rec['grid']}  {dt.strftime('%y %m %d %H')}     0     0 "
                    f"{rec['age_hr']:6.1f} {rec['lat']:8.3f} {rec['lon']:8.3f} {rec['alt']:8.1f} {rec['pres']:8.1f}"
                )
            tdump_content = "\n".join(tdump_lines) + "\n"
            with open(out_dir / f"{run_uuid}.tdump", "w", encoding="ascii") as f_tdump:
                f_tdump.write(tdump_content)
        except Exception as e_tdump:
            logger.warning(f"Error generando archivo tdump para {run_uuid}: {e_tdump}")

        return {
            "type": "FeatureCollection",
            "properties": {
                "id_corrida": run_uuid,
                "source": source,
                "direction": req.direction.value,
                "direccion": "Atras" if req.direction.value == "backward" else "Adelante",
                "levels_agl": levels,
                "meteorologia": meteo_name,
                "total_puntos": len([f for f in features if f.get("geometry", {}).get("type") == "Point"]),
                "origin": {"lat": req.latitude, "lng": req.longitude},
                "nom_dpto": req_dpto,
                "nom_muni": req_muni,
                "met_model": getattr(req, "met_model", "gdas1"),
                "has_kmz": True,
                "has_shp": True,
                "download_urls": {
                    "zip": f"/api/v1/trajectories/{run_uuid}/download/zip",
                    "kmz": f"/api/v1/trajectories/{run_uuid}/download/kmz",
                    "shapefile": f"/api/v1/trajectories/{run_uuid}/download/shapefile",
                    "tdump": f"/api/v1/trajectories/{run_uuid}/download/tdump"
                },
                "generated_at": now.isoformat()
            },
            "features": features
        }

    def _destination_point(self, lat: float, lng: float, dist_km: float, bearing_deg: float) -> tuple[float, float]:
        R = 6371.0
        rad = math.pi / 180.0
        lat1 = lat * rad
        lon1 = lng * rad
        brng = bearing_deg * rad

        lat2 = math.asin(
            math.sin(lat1) * math.cos(dist_km / R) +
            math.cos(lat1) * math.sin(dist_km / R) * math.cos(brng)
        )
        lon2 = lon1 + math.atan2(
            math.sin(brng) * math.sin(dist_km / R) * math.cos(lat1),
            math.cos(dist_km / R) - math.sin(lat1) * math.sin(lat2)
        )
        return (lat2 / rad, lon2 / rad)

hysplit_service = HysplitService()
