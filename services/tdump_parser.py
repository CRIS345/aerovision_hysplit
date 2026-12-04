import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Tuple, List, Dict, Any, Optional
import geopandas as gpd
from shapely.geometry import Point, LineString

from models.schemas import TrajectoryPoint, TrajectoryLine
from services.shapefile_export import reverse_geocode_colombia

logger = logging.getLogger(__name__)


TRAJ_COLORS: Dict[int, Dict[str, Any]] = {
    1: {"hex": "#00E5FF", "rgb": [0, 229, 255]},   # Nivel 1 (ej. 100m AGL - Cyan)
    2: {"hex": "#FF9100", "rgb": [255, 145, 0]},   # Nivel 2 (ej. 500m AGL - Naranja)
    3: {"hex": "#7C4DFF", "rgb": [124, 77, 255]},  # Nivel 3 (ej. 1500m AGL - Violeta)
}


def parse_two_digit_year(yy: int) -> int:
    return 1900 + yy if yy >= 70 else 2000 + yy


def parse_tdump_file(
    tdump_path: Path,
    id_corrida: str = "corrida",
    origen_lat: float = 4.6,
    origen_lon: float = -74.1,
    altura_inicio_m: float = 500.0,
    direccion: str = "Atras",
    duracion_h: int = -48,
    meteorologia: str = "gdas1",
    nom_dpto: Optional[str] = None,
    nom_muni: Optional[str] = None,
) -> Tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, List[TrajectoryPoint], TrajectoryLine]:
    if not tdump_path.exists():
        raise FileNotFoundError(f"Archivo tdump no encontrado: {tdump_path}")

    with open(tdump_path, "r", encoding="utf-8", errors="ignore") as f:
        lines = [line.strip() for line in f if line.strip()]

    if not lines:
        raise ValueError(f"El archivo tdump esta vacio: {tdump_path}")

    idx = 0
    header_parts = lines[idx].split()
    num_grids = int(header_parts[0])
    idx += 1
    idx += num_grids

    start_info = lines[idx].split()
    num_origins = int(start_info[0])
    idx += 1

    # Extraer alturas de inicio para cada origen/nivel si están presentes en la cabecera
    origin_heights: Dict[int, float] = {}
    for o_idx in range(num_origins):
        orig_parts = lines[idx].split()
        if len(orig_parts) >= 7:
            try:
                origin_heights[o_idx + 1] = float(orig_parts[6])
            except (ValueError, IndexError):
                pass
        idx += 1

    var_info = lines[idx].split()
    num_vars = int(var_info[0])
    idx += 1

    # Resolver departamento y municipio si no se proveyeron
    dpto = nom_dpto
    muni = nom_muni
    if not dpto or not muni:
        res_dpto, res_muni = reverse_geocode_colombia(origen_lat, origen_lon)
        dpto = dpto or res_dpto
        muni = muni or res_muni

    dpto = dpto or "Boyacá"
    muni = muni or "Villa de Leyva"
    tipo_trayc = "Backward" if (direccion == "Atras" or duracion_h < 0) else "Forward"
    dur_h = abs(duracion_h) if duracion_h else 24
    duracion_str = f"{dur_h} horas"

    points_records: List[Dict[str, Any]] = []
    pydantic_points: List[TrajectoryPoint] = []
    line_coords_by_traj: Dict[int, List[Tuple[float, float]]] = {}

    start_datetime_utc = None
    created_at_utc = datetime.now(timezone.utc).isoformat()
    base_id = 1000

    for p_step, line in enumerate(lines[idx:]):
        parts = line.split()
        if len(parts) < 13:
            continue

        id_traj = int(parts[0])
        yy = int(parts[2])
        mm = int(parts[3])
        dd = int(parts[4])
        hh = int(parts[5])
        minute = int(parts[6])
        edad_h = float(parts[8])
        lat = float(parts[9])
        lon = float(parts[10])
        altura = float(parts[11])
        presion = float(parts[12])

        year_full = parse_two_digit_year(yy)
        point_dt = datetime(year_full, mm, dd, hh, minute, tzinfo=timezone.utc)
        point_dt_str = point_dt.isoformat()

        if start_datetime_utc is None:
            start_datetime_utc = point_dt_str

        p_id = base_id + p_step
        num_trayc_str = f"T{id_traj}"
        fecha_str = point_dt.strftime("%d/%m/%Y 0:00:00")
        hora_str = point_dt.strftime("%H:%M")

        level_agl = origin_heights.get(id_traj, altura_inicio_m)
        traj_color = TRAJ_COLORS.get(id_traj, {"hex": "#00E5FF", "rgb": [0, 229, 255]})

        p_model = TrajectoryPoint(
            id_corrida=id_corrida,
            id_trayectoria=id_traj,
            num_trayc=num_trayc_str,
            fecha_hora=point_dt_str,
            latitud=lat,
            longitud=lon,
            altura_agl_m=altura,
            level_agl_m=level_agl,
            presion_hpa=presion,
            edad_h=edad_h,
        )
        pydantic_points.append(p_model)

        points_records.append({
            "id": p_id,
            "id_1": p_id,
            "id_12": p_id,
            "id_corrida": id_corrida,
            "id_trayectoria": id_traj,
            "num_trayc": num_trayc_str,
            "nom_dpto": dpto,
            "nom_muni": muni,
            "tipo_trayc": tipo_trayc,
            "fecha": fecha_str,
            "hora": hora_str,
            "duracion": duracion_str,
            "metros_MSL": round(altura, 1),
            "longitud_x": round(lon, 7),
            "latitud_y": round(lat, 7),
            "fecha_hora": point_dt_str,
            "latitud": lat,
            "longitud": lon,
            "altura_agl_m": altura,
            "level_agl_m": level_agl,
            "presion_hpa": presion,
            "edad_h": edad_h,
            "color": traj_color["hex"],
            "color_rgb": traj_color["rgb"],
            "geometry": Point(lon, lat),
        })

        line_coords_by_traj.setdefault(id_traj, []).append((lon, lat))

    if not points_records:
        raise ValueError(f"No se pudieron extraer puntos validos del archivo {tdump_path}")

    gdf_points = gpd.GeoDataFrame(points_records, crs="EPSG:4326")

    # Reconstrucción de geometrías de líneas separadas por trayectoria (T1, T2, T3)
    start_dt_obj = datetime.fromisoformat((start_datetime_utc or created_at_utc).replace("Z", "+00:00"))
    start_fecha_str = start_dt_obj.strftime("%d/%m/%Y 0:00:00")
    start_hora_str = start_dt_obj.strftime("%H:%M")

    lines_records: List[Dict[str, Any]] = []
    pydantic_lines: List[TrajectoryLine] = []

    for t_idx in sorted(line_coords_by_traj.keys()):
        coords = line_coords_by_traj[t_idx]
        if len(coords) >= 2:
            if direccion == "Atras" or duracion_h < 0:
                chrono_coords = list(reversed(coords))
            else:
                chrono_coords = coords
            line_geom = LineString(chrono_coords)
        elif len(coords) == 1:
            line_geom = Point(coords[0])
        else:
            line_geom = None

        t_alt = origin_heights.get(t_idx, altura_inicio_m)
        t_color = TRAJ_COLORS.get(t_idx, {"hex": "#00E5FF", "rgb": [0, 229, 255]})
        t_num = f"T{t_idx}"

        lines_records.append({
            "Id": t_idx - 1,
            "id_corrida": id_corrida,
            "id_trayectoria": t_idx,
            "num_trayc": t_num,
            "nom_dpto": dpto,
            "nom_muni": muni,
            "tipo_trayc": tipo_trayc,
            "fecha": start_fecha_str,
            "hora": start_hora_str,
            "duracion": duracion_str,
            "origen_lat": origen_lat,
            "origen_lon": origen_lon,
            "altura_inicio_m": t_alt,
            "level_agl_m": t_alt,
            "direccion": direccion,
            "duracion_h": duracion_h,
            "meteorologia": meteorologia,
            "inicio_utc": start_datetime_utc or created_at_utc,
            "creado_en": created_at_utc,
            "color": t_color["hex"],
            "color_rgb": t_color["rgb"],
            "geometry": line_geom,
        })

        pydantic_lines.append(TrajectoryLine(
            id_corrida=id_corrida,
            id_trayectoria=t_idx,
            num_trayc=t_num,
            origen_lat=origen_lat,
            origen_lon=origen_lon,
            altura_inicio_m=t_alt,
            level_agl_m=t_alt,
            direccion=direccion,
            duracion_h=duracion_h,
            meteorologia=meteorologia,
            inicio_utc=start_datetime_utc or created_at_utc,
            creado_en=created_at_utc,
            color=t_color["hex"],
            color_rgb=t_color["rgb"],
        ))

    gdf_lines = gpd.GeoDataFrame(lines_records, crs="EPSG:4326")
    primary_line = pydantic_lines[0] if pydantic_lines else None

    return gdf_points, gdf_lines, pydantic_points, primary_line
