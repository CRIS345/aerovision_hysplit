import os
import json
import subprocess
import logging
import tempfile
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any, Optional, Tuple
import numpy as np

from core.config import settings
from models.schemas import TrajectoryRequest
from services.hysplit_runner import resolve_valid_simulation_time, setup_ascdata_cfg

logger = logging.getLogger(__name__)


def smooth_2d(matrix: np.ndarray, passes: int = 2) -> np.ndarray:
    """
    Suavizado gaussiano 2D ligero usando NumPy puro sin dependencias pesadas.
    Permite contornear plumas de humo orgánicas y continuas sin bordes escalonados.
    """
    kernel = np.array([
        [1.0, 2.0, 1.0],
        [2.0, 4.0, 2.0],
        [1.0, 2.0, 1.0]
    ], dtype=float)
    kernel /= kernel.sum()

    res = matrix.copy()
    for _ in range(passes):
        padded = np.pad(res, 1, mode="edge")
        h, w = res.shape
        out = np.zeros_like(res)
        for i in range(3):
            for j in range(3):
                out += kernel[i, j] * padded[i:i+h, j:j+w]
        res = out
    return res


def write_concentration_control_file(
    control_path: Path,
    sources: List[Dict[str, Any]],
    start_time: datetime,
    duration_hours: int,
    meteo_dir: Path,
    meteo_filename: str,
    emission_rate: float = 1.0,
    emission_duration_hours: Optional[float] = None,
    grid_resolution: float = 0.003,
    release_top: float = 100.0,
    release_bottom: float = 0.0,
    averaging_interval_hours: int = 1,
    top_of_layer: float = 100.0,
    direction: str = "forward",
) -> Tuple[float, float, float, float]:
    """
    Escribe el archivo CONTROL para el ejecutable de concentración de HYSPLIT (hycs_std)
    siguiendo la especificación oficial de NOAA READY Dispersion Model Run Details.
    Configura fuentes, tasa de emisión, capa de inyección (bottom-top), duración,
    malla 2D horizontal, tope de capa promediada y período de promediación.
    Retorna la tupla (center_lat, center_lon, span_lat, span_lon).
    """
    yy = start_time.strftime("%y")
    mm = start_time.strftime("%m")
    dd = start_time.strftime("%d")
    hh = start_time.strftime("%H")
    mi = start_time.strftime("%M")

    met_dir_str = str(meteo_dir).replace("\\", "/")
    if not met_dir_str.endswith("/"):
        met_dir_str += "/"

    # Calcular centro y extensión geográfica dinámica según duración de la corrida
    lats = [s["lat"] for s in sources]
    lons = [s["lon"] for s in sources]
    center_lat = float(np.mean(lats))
    center_lon = float(np.mean(lons))

    dur_abs = abs(duration_hours)
    if dur_abs <= 2:
        base_span = 3.0
    elif dur_abs <= 6:
        base_span = 5.0
    elif dur_abs <= 12:
        base_span = 7.0
    else:
        base_span = 10.0

    span_lat = max(base_span, min(24.0, (max(lats) - min(lats)) + base_span))
    span_lon = max(base_span, min(24.0, (max(lons) - min(lons)) + base_span))

    # Si release_top != release_bottom, HYSPLIT genera una fuente vertical en capa entre bottom y top
    has_layer = abs(release_top - release_bottom) > 0.1
    num_locs = len(sources) * 2 if has_layer else len(sources)

    lines = [
        f"{yy} {mm} {dd} {hh} {mi}",
        str(num_locs)
    ]

    for s in sources:
        if has_layer:
            lines.append(f"{s['lat']:.4f} {s['lon']:.4f} {release_bottom:.1f}")
            lines.append(f"{s['lat']:.4f} {s['lon']:.4f} {release_top:.1f}")
        else:
            lines.append(f"{s['lat']:.4f} {s['lon']:.4f} {release_top:.1f}")

    # Duración total de la simulación: negativo si backward (retrodispersión), positivo si forward
    dur_sign = -abs(duration_hours) if direction.lower() == "backward" else abs(duration_hours)
    lines.append(f"{dur_sign}")

    # Método vertical (0 = datos meteorológicos)
    lines.append("0")
    # Techo del modelo en metros
    lines.append("10000.0")
    # Número de archivos meteorológicos
    lines.append("1")
    lines.append(met_dir_str)
    lines.append(meteo_filename)

    # Definición de contaminantes (1 especie: PM25)
    lines.append("1")
    lines.append("PM25")
    lines.append(f"{emission_rate:.4f}")
    emiss_dur = float(emission_duration_hours) if emission_duration_hours and emission_duration_hours > 0 else float(abs(duration_hours))
    lines.append(f"{emiss_dur:.2f}")
    lines.append("00 00 00 00 00")  # Inicio emisión = inicio simulación

    # Definición de malla de muestreo (1 grid horizontal)
    lines.append("1")
    lines.append(f"{center_lat:.2f} {center_lon:.2f}")
    lines.append(f"{grid_resolution:.3f} {grid_resolution:.3f}")
    lines.append(f"{span_lat:.2f} {span_lon:.2f}")
    lines.append("./")
    lines.append("cdump")

    # Niveles verticales (Top of averaged layer)
    lines.append("1")
    lines.append(f"{max(10, int(top_of_layer))}")

    # Ventana de muestreo y período de promediación (Averaging period / Output interval)
    lines.append("00 00 00 00 00")  # Inicio muestreo
    lines.append("00 00 00 00 00")  # Fin muestreo
    avg_h = max(1, min(24, int(averaging_interval_hours)))
    lines.append(f"00 {avg_h:02d} 00")  # Muestreo promedio por intervalo

    # Parámetros de deposición estándar
    lines.append("1")
    lines.append("0.0 0.0 0.0")
    lines.append("0.0 0.0 0.0 0.0 0.0")
    lines.append("0.0 0.0 0.0")
    lines.append("0.0")
    lines.append("0.0")

    control_content = "\n".join(lines) + "\n"
    control_path.write_text(control_content, encoding="ascii")

    return center_lat, center_lon, span_lat, span_lon


def extract_concentration_features_from_kml(
    kml_path: Path,
    gelabel_path: Optional[Path] = None,
    contur_path: Optional[Path] = None,
    units_label: str = "mass/m³",
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Parsea la salida KML generada por concplot (HYSPLIT_*.kml) de NOAA HYSPLIT.
    Extrae los polígonos de isolíneas oficiales de concentración clasificados por nivel
    según la escala concplot exponencial (10^-13, 10^-12, 10^-11, 10^-10 mass/m³).
    Retorna la lista de features GeoJSON y un diccionario con metadatos.
    """
    if not kml_path.exists():
        return [], {}

    try:
        tree = ET.parse(kml_path)
    except Exception as parse_err:
        logger.warning(f"Error parseando KML {kml_path}: {parse_err}")
        return [], {}

    root = tree.getroot()
    ns = {"kml": "http://www.opengis.net/kml/2.2"}

    # Extraer metadatos de GELABEL si existe
    max_val_str = "N/A"
    min_val_str = "N/A"
    unit_str = units_label
    if gelabel_path and gelabel_path.exists():
        try:
            lines = [l.strip() for l in gelabel_path.read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip()]
            for l in lines:
                if "mass" in l or "ug" in l:
                    clean_u = l.replace("&", "").strip()
                    if clean_u:
                        unit_str = clean_u
            if len(lines) >= 5:
                parts = lines[4].split()
                if len(parts) >= 2:
                    max_val_str = parts[0]
                    min_val_str = parts[1]
        except Exception as ge_err:
            logger.debug(f"Error leyendo GELABEL: {ge_err}")

    # Paleta oficial NOAA READY concplot con degradé de 4 estratos
    # #conc5: Amarillo suave (Nivel 1 - dilución externa)
    # #conc4: Naranja (Nivel 2 - moderada)
    # #conc3: Rojo (Nivel 3 - alta / densa)
    # #conc2: Púrpura (Nivel 4 - núcleo crítico de concentración máxima)
    tier_meta = {
        5: {
            "code": 1,
            "name": "Baja / Dilución Periférica",
            "color_rgba": [250, 204, 21, 0.35],
            "desc": "Dilución atmosférica lejana - Calidad de aire aceptable",
        },
        4: {
            "code": 2,
            "name": "Moderada",
            "color_rgba": [249, 115, 22, 0.50],
            "desc": "Presencia visible de humo - Grupos sensibles en alerta",
        },
        3: {
            "code": 3,
            "name": "Alta / Humo Denso",
            "color_rgba": [239, 68, 68, 0.70],
            "desc": "Concentración densa de PM2.5 - Calidad de aire dañina",
        },
        2: {
            "code": 4,
            "name": "Crítica / Núcleo de Emisión",
            "color_rgba": [147, 51, 234, 0.85],
            "desc": "Zona de máxima concentración advectiva - Muy peligrosa para la salud",
        },
    }

    features: List[Dict[str, Any]] = []
    contour_labels: List[str] = []

    for pm in root.findall(".//kml:Placemark", ns):
        name_el = pm.find("kml:name", ns)
        name = name_el.text.strip() if name_el is not None and name_el.text else ""
        style_el = pm.find("kml:styleUrl", ns)
        style = style_el.text.strip() if style_el is not None and style_el.text else ""

        # Placemark de contorno de concentración
        if "Contour Level" in name:
            poly_el = pm.find(".//kml:Polygon", ns)
            if poly_el is not None:
                coords_el = poly_el.find(".//kml:coordinates", ns)
                if coords_el is not None and coords_el.text:
                    ring = []
                    for pt_str in coords_el.text.strip().split():
                        parts = pt_str.split(",")
                        if len(parts) >= 2:
                            try:
                                ring.append([float(parts[0]), float(parts[1])])
                            except ValueError:
                                continue
                    if len(ring) >= 3:
                        conc_val = name.replace("Contour Level:", "").replace("mass/m3", "").replace("mass/m³", "").strip()
                        contour_labels.append(f"{conc_val} {unit_str}")

                        code = 5
                        try:
                            code = int(style.replace("#conc", ""))
                        except Exception:
                            pass

                        meta = tier_meta.get(code, {
                            "code": 1,
                            "name": name,
                            "color_rgba": [249, 115, 22, 0.50],
                            "desc": f"Isolínea {name}",
                        })

                        features.append({
                            "type": "Feature",
                            "geometry": {
                                "type": "Polygon",
                                "coordinates": [ring],
                            },
                            "properties": {
                                "type": "smoke_concentration_polygon",
                                "level_code": meta["code"],
                                "level_name": meta["name"],
                                "color_rgba": meta["color_rgba"],
                                "concentracion_rango": f"≥ {conc_val} {unit_str}",
                                "conc_threshold": conc_val,
                                "unidad": unit_str,
                                "descripcion": meta["desc"],
                                "categoria": "Dispersión de Humo HYSPLIT",
                                "title": f"Pluma de Humo: {meta['name']} (≥ {conc_val} {unit_str})",
                            },
                        })

        # Celda de máxima concentración (Maximum Value Grid Cell)
        elif "Maximum Value" in name or style == "#maxv":
            poly_el = pm.find(".//kml:Polygon", ns)
            if poly_el is not None:
                coords_el = poly_el.find(".//kml:coordinates", ns)
                if coords_el is not None and coords_el.text:
                    ring = []
                    for pt_str in coords_el.text.strip().split():
                        parts = pt_str.split(",")
                        if len(parts) >= 2:
                            try:
                                ring.append([float(parts[0]), float(parts[1])])
                            except ValueError:
                                continue
                    if len(ring) >= 3:
                        features.append({
                            "type": "Feature",
                            "geometry": {
                                "type": "Polygon",
                                "coordinates": [ring],
                            },
                            "properties": {
                                "type": "max_concentration_cell",
                                "level_code": 5,
                                "level_name": "Celda de Concentración Máxima",
                                "color_rgba": [225, 29, 72, 0.90],
                                "concentracion_rango": f"Pico: {max_val_str} {unit_str}",
                                "unidad": unit_str,
                                "descripcion": f"Celda de la malla con la máxima concentración calculada ({max_val_str} {unit_str})",
                                "categoria": "Pico de Concentración",
                                "title": f"Pico Máximo de Humo: {max_val_str} {unit_str}",
                            },
                        })

    meta_summary = {
        "max_concentration": f"{max_val_str} {unit_str}" if max_val_str != "N/A" else "Calculada",
        "min_concentration": f"{min_val_str} {unit_str}" if min_val_str != "N/A" else "Calculada",
        "contour_levels": contour_labels,
        "units": unit_str,
    }

    return features, meta_summary


def parse_cmtraj_to_linestring(cmtraj_path: Path) -> Optional[Dict[str, Any]]:
    """
    Parsea la trayectoria del centro de masa generada nativamente por hycs_std
    en el archivo cmtraj configurado en SETUP.CFG.
    """
    if not cmtraj_path.exists():
        return None

    coords = []
    with open(cmtraj_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            parts = line.strip().split()
            # Las líneas de puntos de trayectoria inician con: 1 1 YY MM DD ...
            if len(parts) >= 12 and parts[0] == "1" and parts[1] == "1":
                try:
                    lat = float(parts[9])
                    lon = float(parts[10])
                    alt = float(parts[11])
                    coords.append([lon, lat, alt])
                except (ValueError, IndexError):
                    continue

    if len(coords) >= 2:
        return {
            "type": "Feature",
            "geometry": {
                "type": "LineString",
                "coordinates": coords,
            },
            "properties": {
                "type": "trajectory_line",
                "level_agl_m": int(coords[0][2]),
                "title": "Trayectoria del Centro de Masa (Center of Mass)",
                "color_rgb": [2, 132, 199, 1],
                "stroke": "#0284C7",
                "stroke_width": 3.0,
                "puntos_count": len(coords),
                "alt_inicio_m": round(coords[0][2], 1),
                "alt_fin_m": round(coords[-1][2], 1),
                "descripcion": "Trayectoria del centro de masa físico de la pluma de partículas (hycs_std)",
            },
        }
    return None


def extract_concentration_polygons(
    cdump_txt_path: Path,
    grid_resolution: float = 0.08
) -> List[Dict[str, Any]]:
    """
    Fallback: Lee la salida ASCII generada por con2asc y extrae polígonos GeoJSON de isolíneas
    de concentración clasificados por nivel de severidad de humo usando matplotlib contourf.
    """
    if not cdump_txt_path.exists():
        return []

    grid_data: Dict[Tuple[float, float], float] = {}
    with open(cdump_txt_path, "r", encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()
        for line in lines[1:]:
            parts = line.strip().split()
            if len(parts) >= 7:
                try:
                    lat = round(float(parts[4]), 3)
                    lon = round(float(parts[5]), 3)
                    val = float(parts[6])
                    if val > 0:
                        grid_data[(lat, lon)] = max(grid_data.get((lat, lon), 0.0), val)
                except (ValueError, IndexError):
                    continue

    if not grid_data:
        return []

    all_lats = [lat for lat, lon in grid_data.keys()]
    all_lons = [lon for lat, lon in grid_data.keys()]

    min_lat, max_lat = min(all_lats) - 0.15, max(all_lats) + 0.15
    min_lon, max_lon = min(all_lons) - 0.15, max(all_lons) + 0.15

    step = max(0.015, grid_resolution)
    grid_lat = np.arange(min_lat, max_lat + step, step)
    grid_lon = np.arange(min_lon, max_lon + step, step)
    if len(grid_lat) < 3 or len(grid_lon) < 3:
        return []

    LON, LAT = np.meshgrid(grid_lon, grid_lat)
    Z = np.zeros(LON.shape, dtype=float)

    for (lat, lon), val in grid_data.items():
        i_lat = int(np.abs(grid_lat - lat).argmin())
        i_lon = int(np.abs(grid_lon - lon).argmin())
        Z[i_lat, i_lon] = max(Z[i_lat, i_lon], val)

    Z_smooth = smooth_2d(Z, passes=2)
    positive_vals = Z_smooth[Z_smooth > 0]
    if len(positive_vals) < 5:
        positive_vals = Z[Z > 0]
        if len(positive_vals) < 3:
            return []

    max_val = float(Z_smooth.max())
    if max_val <= 0:
        return []

    c_low = max_val * 0.08
    c_med = max_val * 0.20
    c_high = max_val * 0.45
    c_crit = max_val * 0.75

    levels = [c_low, c_med, c_high, c_crit, max_val * 1.05]
    for k in range(1, len(levels)):
        if levels[k] <= levels[k - 1]:
            levels[k] = levels[k - 1] * 1.5

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from shapely.geometry import Polygon, mapping

    fig, ax = plt.subplots()
    cs = ax.contourf(LON, LAT, Z_smooth, levels=levels)

    tier_configs = [
        {
            "name": "Baja / Pluma Externa",
            "code": 1,
            "color_rgba": [250, 204, 21, 0.35],
            "desc": "Dilución atmosférica lejana - Calidad de aire aceptable"
        },
        {
            "name": "Moderada",
            "code": 2,
            "color_rgba": [249, 115, 22, 0.50],
            "desc": "Presencia visible de humo - Grupos sensibles en alerta"
        },
        {
            "name": "Alta",
            "code": 3,
            "color_rgba": [239, 68, 68, 0.70],
            "desc": "Concentración densa de PM2.5 - Calidad de aire dañina"
        },
        {
            "name": "Crítica / Núcleo de Quema",
            "code": 4,
            "color_rgba": [147, 51, 234, 0.85],
            "desc": "Zona de emisión primaria - Concentración muy peligrosa"
        }
    ]

    features: List[Dict[str, Any]] = []

    for i, level_segs in enumerate(cs.allsegs):
        cfg = tier_configs[min(i, len(tier_configs) - 1)]
        conc_low = levels[i]
        conc_high = levels[i + 1]

        fmt_low = f"{conc_low:.2e}"
        fmt_high = f"{conc_high:.2e}"

        for seg in level_segs:
            if len(seg) >= 4:
                try:
                    poly = Polygon(seg)
                    if poly.is_valid and poly.area > 0.00001:
                        features.append({
                            "type": "Feature",
                            "geometry": mapping(poly),
                            "properties": {
                                "type": "smoke_concentration_polygon",
                                "level_code": cfg["code"],
                                "level_name": cfg["name"],
                                "color_rgba": cfg["color_rgba"],
                                "concentracion_rango": f"{fmt_low} - {fmt_high} mass/m³",
                                "conc_min": round(conc_low, 8),
                                "conc_max": round(conc_high, 8),
                                "unidad": "mass/m³",
                                "descripcion": cfg["desc"],
                                "categoria": "Dispersión de Humo HYSPLIT",
                                "title": f"Pluma de Humo: {cfg['name']}"
                            }
                        })
                except Exception as poly_err:
                    logger.debug(f"Error procesando anillo de contorno: {poly_err}")

    plt.close(fig)
    return features


def run_hysplit_concentration_simulation(
    sources: List[Dict[str, Any]],
    duration_hours: int = 1,
    start_time: Optional[datetime] = None,
    meteo_filename: Optional[str] = None,
    emission_rate: float = 1.0,
    emission_duration_hours: Optional[float] = None,
    grid_resolution: float = 0.003,
    id_corrida: str = "conc_001",
    direction: str = "forward",
    release_top: float = 100.0,
    release_bottom: float = 0.0,
    release_units: str = "mass",
    averaging_interval_hours: int = 1,
    top_of_layer: float = 100.0,
    compute_center_of_mass: bool = False,
    gis_output: str = "kmz",
) -> Dict[str, Any]:
    """
    Ejecuta el motor físico completo de concentración y dispersión HYSPLIT (hycs_std)
    con los parámetros del panel oficial NOAA READY Model Run Details.
    Genera la malla cdump, ejecuta concplot oficial para producir isolíneas KML de 4 estratos,
    calcula la trayectoria de centro de masa cmtraj y exporta archivos KMZ y Shapefiles listos.
    """
    exec_path = Path(settings.HYSPLIT_DIR) / "exec" / "hycs_std"
    concplot_path = Path(settings.HYSPLIT_DIR) / "exec" / "concplot"
    con2asc_path = Path(settings.HYSPLIT_DIR) / "exec" / "con2asc"

    if not exec_path.exists():
        raise FileNotFoundError(f"Ejecutable hycs_std no encontrado en: {exec_path}")

    meteo_dir = Path(settings.METEO_DIR)
    chosen_met = meteo_filename or settings.HYSPLIT_PREDEFINED_METEO

    # Validar archivo meteorológico existente
    if not (meteo_dir / chosen_met).exists():
        candidates = list(meteo_dir.glob("gdas1.*")) + list(meteo_dir.glob("*.BIN"))
        if candidates:
            chosen_met = candidates[0].name
        else:
            raise FileNotFoundError(f"No hay archivos meteorológicos GDAS1 en {meteo_dir}")

    first_s = sources[0] if sources else {}
    s_lat = float(first_s.get("lat") or first_s.get("latitude") or 4.45)
    s_lon = float(first_s.get("lon") or first_s.get("longitude") or -69.80)

    dummy_req = TrajectoryRequest(
        lat=s_lat,
        lon=s_lon,
        alt_agl=release_top,
        start_time=start_time or datetime.now(timezone.utc),
        duration_hours=duration_hours,
        meteo_filename=chosen_met
    )
    eff_time, eff_file = resolve_valid_simulation_time(dummy_req, meteo_dir)

    runs_tmp_base = Path(settings.RUNS_TMP_DIR)
    runs_tmp_base.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"conc_{id_corrida}_", dir=runs_tmp_base))

    try:
        # 1. Configurar ASCDATA.CFG (datos de rugosidad y uso de suelo)
        setup_ascdata_cfg(run_dir)

        # 2. Configurar SETUP.CFG: idéntico a especificación oficial de página NOAA READY (12500 partículas)
        setup_lines = ["&SETUP"]
        if compute_center_of_mass:
            setup_lines.append(" cmtfn = 'cmtraj',")
        setup_lines.append(" numpar = 12500,")
        setup_lines.append(" maxpar = 15000,")
        setup_lines.append(" initd = 0,")
        setup_lines.append(" ndump = 1,")
        setup_lines.append(" ncycl = 1,")
        setup_lines.append("/")
        (run_dir / "SETUP.CFG").write_text("\n".join(setup_lines) + "\n", encoding="ascii")

        # 3. Escribir archivo CONTROL de concentración con especificación NOAA READY
        control_file = run_dir / "CONTROL"
        write_concentration_control_file(
            control_path=control_file,
            sources=sources,
            start_time=eff_time,
            duration_hours=duration_hours,
            meteo_dir=meteo_dir,
            meteo_filename=eff_file,
            emission_rate=emission_rate,
            emission_duration_hours=emission_duration_hours,
            grid_resolution=grid_resolution,
            release_top=release_top,
            release_bottom=release_bottom,
            averaging_interval_hours=averaging_interval_hours,
            top_of_layer=top_of_layer,
            direction=direction,
        )

        # 4. Ejecutar hycs_std
        cmd_hycs = [str(exec_path)]
        logger.info(f"Iniciando hycs_std en {run_dir} con {len(sources)} focos y meteorología '{eff_file}'")
        res_hycs = subprocess.run(
            cmd_hycs,
            cwd=run_dir,
            capture_output=True,
            text=True,
            timeout=120
        )

        if res_hycs.returncode != 0:
            error_msg = f"hycs_std falló con código {res_hycs.returncode}. STDOUT: {res_hycs.stdout[:300]} STDERR: {res_hycs.stderr[:300]}"
            logger.error(error_msg)
            raise RuntimeError(error_msg)

        cdump_file = run_dir / "cdump"
        if not cdump_file.exists():
            raise FileNotFoundError(f"El modelo no generó el archivo de concentración cdump en {run_dir}")

        polygon_features: List[Dict[str, Any]] = []
        disp_meta: Dict[str, Any] = {}
        units_label = "mass/m³" if release_units == "mass" else f"{release_units}/m³"

        # 5. Ejecutar concplot para obtener la visualización oficial NOAA READY (KML + SVG + CONTUR)
        if concplot_path.exists():
            cmd_cp = [str(concplot_path), "-icdump", "+c1", "+g1", "-a3", "-oconcplot.html"]
            res_cp = subprocess.run(cmd_cp, cwd=run_dir, capture_output=True, text=True, timeout=30)
            if res_cp.returncode == 0:
                kml_files = list(run_dir.glob("HYSPLIT_*.kml"))
                if kml_files:
                    gelabels = list(run_dir.glob("GELABEL_*.txt"))
                    conturs = list(run_dir.glob("CONTUR"))
                    polygon_features, disp_meta = extract_concentration_features_from_kml(
                        kml_path=kml_files[0],
                        gelabel_path=gelabels[0] if gelabels else None,
                        contur_path=conturs[0] if conturs else None,
                        units_label=units_label
                    )
                    logger.info(f"concplot extrajo con éxito {len(polygon_features)} polígonos oficiales de concentración")

        # Fallback a con2asc si concplot no generó polígonos
        if not polygon_features:
            logger.info("Utilizando fallback con2asc para extracción de isolíneas de humo")
            cmd_asc = [str(con2asc_path), "-icdump", "-s", "-ocdump.txt"]
            subprocess.run(cmd_asc, cwd=run_dir, capture_output=True, text=True, timeout=60)
            cdump_txt = run_dir / "cdump.txt"
            polygon_features = extract_concentration_polygons(
                cdump_txt_path=cdump_txt,
                grid_resolution=grid_resolution
            )

        logger.info(f"Total polígonos de concentración para la corrida {id_corrida}: {len(polygon_features)}")

        # 6. Agregar puntos de origen de fuego
        origin_features: List[Dict[str, Any]] = []
        for s in sources:
            origin_features.append({
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [s["lon"], s["lat"]]
                },
                "properties": {
                    "type": "fire_origin",
                    "fire_name": s.get("name", "Foco de Emisión"),
                    "fire_region": s.get("region", "Colombia"),
                    "fire_intensity": s.get("intensity", "Activo"),
                    "latitude": s["lat"],
                    "longitude": s["lon"],
                    "emission_rate": f"{emission_rate} {release_units}/h",
                    "title": f"Foco de Emisión: {s.get('name', 'Fuente')}"
                }
            })

        # 7. Trayectoria de centro de masa si fue solicitada (cmtraj)
        extra_features: List[Dict[str, Any]] = []
        if compute_center_of_mass:
            cmtraj_file = run_dir / "cmtraj"
            com_feat = parse_cmtraj_to_linestring(cmtraj_file)
            if com_feat:
                extra_features.append(com_feat)
            elif polygon_features:
                poly_coords = []
                for pf in polygon_features:
                    geom = pf.get("geometry", {})
                    if geom.get("type") == "Polygon" and geom.get("coordinates"):
                        ring = geom["coordinates"][0]
                        c_lon = float(np.mean([pt[0] for pt in ring]))
                        c_lat = float(np.mean([pt[1] for pt in ring]))
                        poly_coords.append([c_lon, c_lat])
                if poly_coords:
                    poly_coords.insert(0, [sources[0]["lon"], sources[0]["lat"]])
                    extra_features.append({
                        "type": "Feature",
                        "geometry": {
                            "type": "LineString",
                            "coordinates": poly_coords
                        },
                        "properties": {
                            "type": "trajectory_line",
                            "title": "Trayectoria del Centro de Masa (Center of Mass)",
                            "stroke": "#0284C7",
                            "stroke_width": 2.5
                        }
                    })

        all_features = polygon_features + origin_features + extra_features

        geojson_result = {
            "type": "FeatureCollection",
            "features": all_features,
            "properties": {
                "id_corrida": id_corrida,
                "model": "NOAA HYSPLIT hycs_std (Concentración Física)",
                "simulation_type": "concentration_dispersion",
                "direction": direction,
                "sources_count": len(sources),
                "duration_hours": duration_hours,
                "start_time_utc": eff_time.isoformat(),
                "meteorologia": eff_file,
                "release_top_agl": release_top,
                "release_bottom_agl": release_bottom,
                "release_units": release_units,
                "top_of_layer_agl": top_of_layer,
                "averaging_interval_hours": averaging_interval_hours,
                "emission_rate": emission_rate,
                "polygons_count": len(polygon_features),
                "origins_count": len(origin_features),
                "max_concentration": disp_meta.get("max_concentration", "Calculada"),
                "min_concentration": disp_meta.get("min_concentration", "Calculada"),
                "contour_levels": disp_meta.get("contour_levels", []),
                "generated_at": datetime.now(timezone.utc).isoformat()
            }
        }

        # Guardar GeoJSON, KMZ, Shapefile y gráfico SVG/HTML en directorio de descargas
        try:
            out_dir = Path(settings.OUTPUT_DIR)
            out_dir.mkdir(parents=True, exist_ok=True)

            geojson_path = out_dir / f"{id_corrida}.geojson"
            with open(geojson_path, "w", encoding="utf-8") as f:
                json.dump(geojson_result, f)

            kmz_path = out_dir / f"{id_corrida}.kmz"
            from services.kmz_export import export_geojson_to_kmz
            export_geojson_to_kmz(geojson_result, kmz_path, title=f"Dispersión HYSPLIT: {id_corrida}")

            shp_path = out_dir / f"{id_corrida}_shp.zip"
            from services.shapefile_export import export_geojson_to_shapefile_zip
            export_geojson_to_shapefile_zip(geojson_result, shp_path)

            html_plot = run_dir / "concplot.html"
            if html_plot.exists():
                shutil.copy(html_plot, out_dir / f"{id_corrida}.html")

            logger.info(f"Formatos GIS exportados con éxito para dispersión {id_corrida}: .geojson, .kmz, _shp.zip, .html")
        except Exception as export_err:
            logger.warning(f"Error generando exportaciones GIS automáticas para {id_corrida}: {export_err}")

        return geojson_result

    finally:
        shutil.rmtree(run_dir, ignore_errors=True)
