import json
import logging
import tempfile
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

import geopandas as gpd
from shapely.geometry import Point, LineString, Polygon, shape
from shapely.ops import unary_union

logger = logging.getLogger(__name__)

# Cache en memoria para geocodificación inversa de municipios en Colombia
_GEOCODE_CACHE: Dict[str, Tuple[str, str]] = {}


def reverse_geocode_colombia(lat: float, lon: float) -> Tuple[str, str]:
    """
    Consulta espacial al FeatureServer oficial de Colombia (DANE / IGAC) en ArcGIS
    para obtener el Departamento y Municipio exacto a partir de las coordenadas.
    Usa cache en memoria y fallback por defecto a Boyacá / Villa de Leyva.
    """
    cache_key = f"{round(lat, 3)},{round(lon, 3)}"
    if cache_key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[cache_key]

    try:
        params = urllib.parse.urlencode({
            "geometry": f"{lon},{lat}",
            "geometryType": "esriGeometryPoint",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "MpNombre,Depto",
            "returnGeometry": "false",
            "f": "json"
        })
        url = f"https://services7.arcgis.com/e2M5JRjf6HcmygSb/arcgis/rest/services/Municipios_Distritos_y_Areas_no_municipalizadas_de_Colombia/FeatureServer/0/query?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": "AeroVision-IDEAM/1.0"})
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            features = data.get("features", [])
            if features:
                attrs = features[0].get("attributes", {})
                mun = attrs.get("MpNombre") or "Villa de Leyva"
                dep = attrs.get("Depto") or "Boyacá"
                result = (str(dep).strip(), str(mun).strip())
                _GEOCODE_CACHE[cache_key] = result
                return result
    except Exception as e:
        logger.debug(f"Reverse geocode fallback failed for ({lat}, {lon}): {e}")

    return ("Boyacá", "Villa de Leyva")


def fetch_intersected_municipalities_polygons(line_coords: List[List[float]]) -> List[Dict[str, Any]]:
    """
    Consulta el FeatureServer oficial de Colombia (DANE / IGAC) en ArcGIS
    con la polilínea de la trayectoria para obtener todos los polígonos de municipios atravesados.
    """
    if not line_coords or len(line_coords) < 1:
        return []

    try:
        # Muestreo si hay muchos puntos para no saturar la petición HTTP
        step = max(1, len(line_coords) // 28)
        sampled = [line_coords[i] for i in range(0, len(line_coords), step)]
        if sampled[-1] != line_coords[-1]:
            sampled.append(line_coords[-1])

        paths = [[[c[0], c[1]] for c in sampled]]
        params = urllib.parse.urlencode({
            "geometry": json.dumps({
                "paths": paths,
                "spatialReference": {"wkid": 4326}
            }),
            "geometryType": "esriGeometryPolyline",
            "spatialRel": "esriSpatialRelIntersects",
            "returnGeometry": "true",
            "outFields": "MpNombre,Depto",
            "outSR": "4326",
            "f": "json"
        })
        url = "https://services7.arcgis.com/e2M5JRjf6HcmygSb/arcgis/rest/services/Municipios_Distritos_y_Areas_no_municipalizadas_de_Colombia/FeatureServer/0/query"
        req = urllib.request.Request(
            url,
            data=params.encode("utf-8"),
            headers={"User-Agent": "AeroVision-IDEAM/1.0", "Content-Type": "application/x-www-form-urlencoded"}
        )
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        features = data.get("features", [])
        muni_polys = []
        for feat in features:
            attrs = feat.get("attributes", {})
            m_name = attrs.get("MpNombre") or "Municipio"
            d_name = attrs.get("Depto") or "Colombia"
            rings = feat.get("geometry", {}).get("rings", [])
            polys = []
            for ring in rings:
                if len(ring) >= 3:
                    try:
                        polys.append(Polygon(ring))
                    except Exception:
                        pass
            if polys:
                poly = unary_union(polys)
                muni_polys.append({
                    "muni": str(m_name).strip(),
                    "dept": str(d_name).strip(),
                    "poly": poly
                })
        return muni_polys
    except Exception as e:
        logger.warning(f"Error consultando polígonos de municipios atravesados: {e}")
        return []


def resolve_point_location(
    pt: Point,
    muni_polys: List[Dict[str, Any]],
    default_dpto: str,
    default_muni: str
) -> Tuple[str, str]:
    """
    Determina con exactitud qué municipio y departamento contiene el punto dado.
    Si cae ligeramente fuera por precisión de bordes, asocia el más cercano a menos de 5 km.
    """
    if not muni_polys:
        return default_dpto, default_muni

    min_dist = float("inf")
    closest_muni = default_muni
    closest_dept = default_dpto

    for m in muni_polys:
        if m["poly"].contains(pt):
            return m["dept"], m["muni"]
        dist = m["poly"].distance(pt)
        if dist < min_dist:
            min_dist = dist
            closest_muni = m["muni"]
            closest_dept = m["dept"]

    if min_dist < 0.08:  # ~8 km de margen para costas o fronteras
        return closest_dept, closest_muni

    return default_dpto, default_muni


def build_ideam_standard_gdfs(
    geojson_data: Dict[str, Any],
    default_dept: Optional[str] = None,
    default_muni: Optional[str] = None
) -> Tuple[Optional[gpd.GeoDataFrame], Optional[gpd.GeoDataFrame], Optional[gpd.GeoDataFrame]]:
    """
    Construye GeoDataFrames con el esquema estándar del IDEAM / SIG para:
    1. puntos.shp: id, id_1, id_12, nom_dpto, nom_muni, tipo_trayc, num_trayc, fecha, hora, duracion, metros_MSL, longitud_x, latitud_y
       (Asigna punto a punto el municipio y departamento REAL por el que viaja la masa de aire)
    2. lineas.shp: Id, nom_dpto, nom_muni, tipo_trayc, num_trayc, fecha, hora, duracion
    3. poligonos_dispersion.shp: si la simulación contiene polígonos de dispersión
    """
    features = geojson_data.get("features", [])
    if not features:
        return None, None, None

    global_props = geojson_data.get("properties", {}) or {}

    # 1. Separar geometrías
    raw_points = []
    raw_lines = []
    raw_polys = []

    for f in features:
        g = f.get("geometry") or {}
        gtype = g.get("type")
        if not gtype or not g.get("coordinates"):
            continue
        if gtype == "Point":
            raw_points.append(f)
        elif gtype in ("LineString", "MultiLineString"):
            raw_lines.append(f)
        elif gtype in ("Polygon", "MultiPolygon"):
            raw_polys.append(f)

    # Si no hay puntos explícitos pero sí líneas de trayectoria, reconstruir los puntos a partir de los vértices
    if not raw_points and raw_lines:
        for fl_idx, fl in enumerate(raw_lines):
            coords = fl.get("geometry", {}).get("coordinates") or []
            lp = fl.get("properties") or {}
            l_num = lp.get("num_trayc") or lp.get("id_trayectoria") or (fl_idx + 1)
            for idx, c in enumerate(coords):
                raw_points.append({
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": c},
                    "properties": {
                        "edad_h": float(idx),
                        "num_trayc": l_num,
                        "metros_MSL": c[2] if len(c) > 2 else 2050.0
                    }
                })

    # Si es solo dispersión pura (polígonos sin líneas de trayectoria), procesar genérico
    is_trajectory = bool(raw_lines or any("edad_h" in (f.get("properties") or {}) or "hour" in (f.get("properties") or {}) for f in raw_points))

    if not is_trajectory and raw_polys:
        poly_rows = []
        for f in raw_polys:
            try:
                geom = shape(f["geometry"])
                props = {k[:10]: (str(v)[:250] if isinstance(v, (list, dict)) else v) for k, v in (f.get("properties") or {}).items()}
                poly_rows.append({**props, "geometry": geom})
            except Exception:
                continue
        gdf_poly = gpd.GeoDataFrame(poly_rows, crs="EPSG:4326") if poly_rows else None
        return None, None, gdf_poly

    # 2. Identificar datos globales de trayectoria y origen
    first_line_props = (raw_lines[0].get("properties") or {}) if raw_lines else {}
    first_point_props = (raw_points[0].get("properties") or {}) if raw_points else {}

    origin_coords = None
    if raw_points:
        origin_coords = raw_points[0]["geometry"]["coordinates"]
    elif raw_lines:
        coords = raw_lines[0]["geometry"]["coordinates"]
        if coords:
            origin_coords = coords[0]

    dpto = default_dept or global_props.get("nom_dpto") or first_line_props.get("nom_dpto")
    muni = default_muni or global_props.get("nom_muni") or first_line_props.get("nom_muni")

    if not dpto or not muni or dpto == "Colombia" or muni == "Colombia":
        if origin_coords:
            res_dpto, res_muni = reverse_geocode_colombia(origin_coords[1], origin_coords[0])
            dpto = dpto or res_dpto
            muni = muni or res_muni

    dpto = dpto or "Boyacá"
    muni = muni or "Villa de Leyva"

    # Dirección: "Forward" o "Backward"
    dir_raw = str(
        global_props.get("direction")
        or global_props.get("direccion")
        or first_line_props.get("direction")
        or first_line_props.get("direccion")
        or "Forward"
    ).lower()
    tipo_trayc = "Backward" if ("atras" in dir_raw or "back" in dir_raw) else "Forward"

    # Duración: "24 horas", "48 horas", etc.
    dur_val = (
        global_props.get("duration_hours")
        or global_props.get("duracion_h")
        or first_line_props.get("duration_hours")
        or first_line_props.get("duracion_h")
        or 24
    )
    try:
        dur_h = abs(int(dur_val))
    except Exception:
        dur_h = 24
    duracion_str = f"{dur_h} horas"

    # Fecha y hora de inicio: formato "DD/MM/YYYY 0:00:00" y "HH:MM"
    time_raw = (
        global_props.get("fecha_inicio_utc")
        or global_props.get("start_time_utc")
        or first_line_props.get("inicio_utc")
        or first_line_props.get("start_time")
        or first_point_props.get("fecha_hora")
        or first_point_props.get("time_utc")
        or datetime.utcnow().isoformat()
    )
    try:
        dt = datetime.fromisoformat(str(time_raw).replace("Z", "+00:00"))
        fecha_str = dt.strftime("%d/%m/%Y 0:00:00")
        hora_str = dt.strftime("%H:%M")
    except Exception:
        fecha_str = "21/09/2026 0:00:00"
        hora_str = "06:00"

    # 3. Consultar polígonos de TODOS los municipios atravesados por la trayectoria
    all_line_coords: List[List[float]] = []
    if raw_lines:
        for fl in raw_lines:
            coords = fl.get("geometry", {}).get("coordinates") or []
            all_line_coords.extend([c[:2] for c in coords])
    elif raw_points:
        all_line_coords = [fp["geometry"]["coordinates"][:2] for fp in raw_points]

    muni_polys = fetch_intersected_municipalities_polygons(all_line_coords)

    # 4. Construir líneas estándar (lineas.shp)
    lines_data: List[Dict[str, Any]] = []
    if raw_lines:
        for l_idx, fl in enumerate(raw_lines):
            lp = fl.get("properties") or {}
            geom = shape(fl["geometry"])
            l_num = lp.get("num_trayc") or lp.get("id_trayectoria") or (l_idx + 1)
            l_num_str = f"T{l_num}" if not str(l_num).startswith("T") else str(l_num)
            lines_data.append({
                "Id": l_idx,
                "nom_dpto": str(lp.get("nom_dpto") or dpto)[:50],
                "nom_muni": str(lp.get("nom_muni") or muni)[:50],
                "tipo_trayc": str(lp.get("tipo_trayc") or tipo_trayc)[:10],
                "num_trayc": str(l_num_str)[:10],
                "fecha": str(lp.get("fecha") or fecha_str)[:25],
                "hora": str(lp.get("hora") or hora_str)[:10],
                "duracion": str(lp.get("duracion") or duracion_str)[:15],
                "geometry": geom,
            })
    elif raw_points and len(raw_points) >= 2:
        pts_coords = [p["geometry"]["coordinates"][:2] for p in raw_points]
        lines_data.append({
            "Id": 0,
            "nom_dpto": str(dpto)[:50],
            "nom_muni": str(muni)[:50],
            "tipo_trayc": str(tipo_trayc)[:10],
            "num_trayc": "T1",
            "fecha": str(fecha_str)[:25],
            "hora": str(hora_str)[:10],
            "duracion": str(duracion_str)[:15],
            "geometry": LineString(pts_coords),
        })

    # 5. Construir puntos estándar (puntos.shp) con su municipio REAL
    points_data: List[Dict[str, Any]] = []

    sorted_points = sorted(
        raw_points,
        key=lambda p: float((p.get("properties") or {}).get("edad_h", (p.get("properties") or {}).get("hour", 0.0)))
    )

    base_id = 1000
    for p_idx, fp in enumerate(sorted_points):
        props = fp.get("properties") or {}
        coords = fp["geometry"]["coordinates"]
        lon = float(coords[0])
        lat = float(coords[1])
        pt_geom = Point(lon, lat)

        # Resolver municipio y departamento específico de ESTE punto
        pt_dept, pt_muni = resolve_point_location(pt_geom, muni_polys, dpto, muni)

        # Altitud en metros MSL / AGL
        alt = props.get("metros_MSL") or props.get("altura_agl_m") or props.get("height_agl")
        if alt is None:
            alt = coords[2] if len(coords) > 2 else 2050.0
        try:
            alt_f = float(alt)
        except Exception:
            alt_f = 2050.0

        p_id = base_id + p_idx
        p_num = props.get("num_trayc") or props.get("id_trayectoria") or 1
        p_num_str = f"T{p_num}" if not str(p_num).startswith("T") else str(p_num)

        points_data.append({
            "id": p_id,
            "id_1": p_id,
            "id_12": p_id,
            "nom_dpto": str(pt_dept)[:50],
            "nom_muni": str(pt_muni)[:50],
            "tipo_trayc": str(props.get("tipo_trayc") or tipo_trayc)[:10],
            "num_trayc": str(p_num_str)[:10],
            "fecha": str(props.get("fecha") or fecha_str)[:25],
            "hora": str(props.get("hora") or hora_str)[:10],
            "duracion": str(props.get("duracion") or duracion_str)[:15],
            "metros_MSL": round(alt_f, 1),
            "longitud_x": round(lon, 7),
            "latitud_y": round(lat, 7),
            "geometry": pt_geom,
        })

    # 6. Polígonos si existen (ej. dispersión)
    polys_data: List[Dict[str, Any]] = []
    for fp in raw_polys:
        try:
            geom = shape(fp["geometry"])
            p_props = {k[:10]: (str(v)[:250] if isinstance(v, (list, dict)) else v) for k, v in (fp.get("properties") or {}).items()}
            polys_data.append({**p_props, "geometry": geom})
        except Exception:
            continue

    gdf_points = gpd.GeoDataFrame(points_data, crs="EPSG:4326") if points_data else None
    gdf_lines = gpd.GeoDataFrame(lines_data, crs="EPSG:4326") if lines_data else None
    gdf_polys = gpd.GeoDataFrame(polys_data, crs="EPSG:4326") if polys_data else None

    return gdf_points, gdf_lines, gdf_polys


def export_trajectory_shapefiles_zip(
    gdf_points: gpd.GeoDataFrame,
    gdf_lines: gpd.GeoDataFrame,
    output_zip_path: Path,
    custom_prefix: Optional[str] = None,
    nom_dpto: Optional[str] = None,
    nom_muni: Optional[str] = None
) -> Path:
    """
    Exporta GeoDataFrames de puntos y líneas a Shapefile en formato exacto IDEAM / SIG.
    """
    output_zip_path = Path(output_zip_path)
    output_zip_path.parent.mkdir(parents=True, exist_ok=True)

    features = []
    if gdf_lines is not None and not gdf_lines.empty:
        features.extend(json.loads(gdf_lines.to_json()).get("features", []))
    if gdf_points is not None and not gdf_points.empty:
        features.extend(json.loads(gdf_points.to_json()).get("features", []))

    geojson_data = {
        "type": "FeatureCollection",
        "properties": {"nom_dpto": nom_dpto, "nom_muni": nom_muni},
        "features": features
    }

    return export_geojson_to_shapefile_zip(
        geojson_data,
        output_zip_path,
        custom_prefix=custom_prefix,
        nom_dpto=nom_dpto,
        nom_muni=nom_muni
    )


def export_geojson_to_shapefile_zip(
    geojson_data: Dict[str, Any],
    output_zip_path: Path,
    custom_prefix: Optional[str] = None,
    nom_dpto: Optional[str] = None,
    nom_muni: Optional[str] = None
) -> Path:
    """
    Exporta una colección GeoJSON a un archivo ZIP conteniendo Shapefiles listos para QGIS y ArcGIS:
    - {custom_prefix}_puntos.shp (o puntos.shp si no hay prefijo)
    - {custom_prefix}_lineas.shp (o lineas.shp si no hay prefijo)
    - {custom_prefix}_poligonos.shp (o poligonos_dispersion.shp si hay plumas de dispersión)
    """
    output_zip_path = Path(output_zip_path)
    output_zip_path.parent.mkdir(parents=True, exist_ok=True)

    gdf_pts, gdf_lns, gdf_ply = build_ideam_standard_gdfs(
        geojson_data,
        default_dept=nom_dpto,
        default_muni=nom_muni
    )

    pts_name = f"{custom_prefix}_puntos.shp" if custom_prefix else "puntos.shp"
    lns_name = f"{custom_prefix}_lineas.shp" if custom_prefix else "lineas.shp"
    ply_name = f"{custom_prefix}_poligonos.shp" if custom_prefix else "poligonos_dispersion.shp"

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        written = False

        if gdf_pts is not None and not gdf_pts.empty:
            gdf_pts.to_file(tmp_path / pts_name, driver="ESRI Shapefile", encoding="utf-8")
            written = True

        if gdf_lns is not None and not gdf_lns.empty:
            gdf_lns.to_file(tmp_path / lns_name, driver="ESRI Shapefile", encoding="utf-8")
            written = True

        if gdf_ply is not None and not gdf_ply.empty:
            gdf_ply.to_file(tmp_path / ply_name, driver="ESRI Shapefile", encoding="utf-8")
            written = True

        with zipfile.ZipFile(output_zip_path, "w", zipfile.ZIP_DEFLATED) as zip_out:
            if written:
                for file_path in tmp_path.glob("*.*"):
                    zip_out.write(file_path, arcname=file_path.name)
            else:
                zip_out.writestr("README.txt", "No se encontraron geometrías exportables.")

    return output_zip_path
