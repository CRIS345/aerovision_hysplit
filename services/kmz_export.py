import html
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional
from shapely.geometry import Point

from services.shapefile_export import (
    reverse_geocode_colombia,
    fetch_intersected_municipalities_polygons,
    resolve_point_location
)


def _hex_to_kml_color(hex_color: str, alpha: float = 1.0) -> str:
    """
    Convierte color hexadecimal (#RRGGBB o #RGB) a formato KML (AABBGGRR).
    """
    hex_color = hex_color.lstrip('#')
    if len(hex_color) == 3:
        hex_color = ''.join([c * 2 for c in hex_color])
    if len(hex_color) != 6:
        hex_color = '00d287'  # Fallback

    r = hex_color[0:2]
    g = hex_color[2:4]
    b = hex_color[4:6]
    a = f"{int(max(0.0, min(1.0, alpha)) * 255):02x}"
    return f"{a}{b}{g}{r}"


def _rgba_to_kml_color(rgba: List[Any]) -> str:
    """
    Convierte lista RGBA [r, g, b, a] a KML (AABBGGRR).
    """
    try:
        r = int(rgba[0])
        g = int(rgba[1])
        b = int(rgba[2])
        a = int(float(rgba[3]) * 255) if len(rgba) > 3 else 255
        return f"{a:02x}{b:02x}{g:02x}{r:02x}"
    except Exception:
        return "cc00a5ff"


def export_geojson_to_kmz(
    geojson_data: Dict[str, Any],
    output_kmz_path: Path,
    title: str = "AeroVision HYSPLIT Simulación",
    nom_dpto: Optional[str] = None,
    nom_muni: Optional[str] = None
) -> Path:
    """
    Exporta una colección GeoJSON a un archivo KMZ (KML comprimido) compatible con Google Earth,
    ArcGIS Pro, ArcMap y QGIS. Incluye etiquetas <ExtendedData> con el esquema oficial IDEAM
    y resuelve punto por punto el departamento y municipio exacto que sobrevuele la masa de aire.
    """
    output_kmz_path = Path(output_kmz_path)
    output_kmz_path.parent.mkdir(parents=True, exist_ok=True)

    features = geojson_data.get("features", [])
    global_props = geojson_data.get("properties", {}) or {}
    model_name = global_props.get("model", global_props.get("meteorologia", "HYSPLIT Model"))

    # Separar geometrías
    raw_points = [f for f in features if f.get("geometry", {}).get("type") == "Point"]
    raw_lines = [f for f in features if f.get("geometry", {}).get("type") in ("LineString", "MultiLineString")]
    raw_polys = [f for f in features if f.get("geometry", {}).get("type") in ("Polygon", "MultiPolygon")]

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

    # Resolver departamento y municipio origen
    first_line_props = (raw_lines[0].get("properties") or {}) if raw_lines else {}
    first_point_props = (raw_points[0].get("properties") or {}) if raw_points else {}

    origin_coords = None
    if raw_points:
        origin_coords = raw_points[0]["geometry"]["coordinates"]
    elif raw_lines:
        coords = raw_lines[0]["geometry"]["coordinates"]
        if coords:
            origin_coords = coords[0]

    dpto = nom_dpto or global_props.get("nom_dpto") or first_line_props.get("nom_dpto")
    muni = nom_muni or global_props.get("nom_muni") or first_line_props.get("nom_muni")

    if not dpto or not muni or dpto == "Colombia" or muni == "Colombia":
        if origin_coords:
            res_dpto, res_muni = reverse_geocode_colombia(origin_coords[1], origin_coords[0])
            dpto = dpto or res_dpto
            muni = muni or res_muni

    dpto = dpto or "Boyacá"
    muni = muni or "Villa de Leyva"

    # Consultar polígonos de TODOS los municipios atravesados para enriquecer cada punto
    all_line_coords: List[List[float]] = []
    if raw_lines:
        for fl in raw_lines:
            coords = fl.get("geometry", {}).get("coordinates") or []
            all_line_coords.extend([c[:2] for c in coords])
    elif raw_points:
        all_line_coords = [fp["geometry"]["coordinates"][:2] for fp in raw_points]

    muni_polys = fetch_intersected_municipalities_polygons(all_line_coords)

    # Dirección: "Forward" o "Backward"
    dir_raw = str(
        global_props.get("direction")
        or global_props.get("direccion")
        or first_line_props.get("direction")
        or first_line_props.get("direccion")
        or "Forward"
    ).lower()
    tipo_trayc = "Backward" if ("atras" in dir_raw or "back" in dir_raw) else "Forward"

    # Duración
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

    # Fecha y hora de inicio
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

    kml_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        '  <Document>',
        f'    <name>{html.escape(title)}</name>',
        f'    <description>AeroVision IDEAM - {html.escape(str(model_name))} ({html.escape(muni)}, {html.escape(dpto)})</description>',
        '    <open>1</open>',
        '',
        '    <!-- Estilos predeterminados -->',
        '    <Style id="style_traj_forward">',
        '      <LineStyle>',
        '        <color>ff0091ff</color>',
        '        <width>4</width>',
        '      </LineStyle>',
        '    </Style>',
        '    <Style id="style_traj_backward">',
        '      <LineStyle>',
        '        <color>ffe5e500</color>',
        '        <width>4</width>',
        '      </LineStyle>',
        '    </Style>',
    ]

    # 1. Exportar Líneas (origen de la emisión / receptor)
    for l_idx, feat in enumerate(raw_lines):
        props = feat.get("properties") or {}
        coords = feat.get("geometry", {}).get("coordinates") or []
        l_num = props.get("num_trayc") or props.get("id_trayectoria") or (l_idx + 1)
        l_num_str = f"T{l_num}" if not str(l_num).startswith("T") else str(l_num)
        line_name = f"Trayectoria {l_num_str} ({tipo_trayc})"

        color_rgb = props.get("color_rgb")
        line_color = _rgba_to_kml_color(color_rgb + [1.0]) if color_rgb else ("ffe5e500" if tipo_trayc == "Backward" else "ff0091ff")

        desc_table = (
            "<table border='1' cellpadding='4' cellspacing='0' style='font-family:sans-serif;font-size:12px;border-collapse:collapse;'>"
            f"<tr><th bgcolor='#0f766e' style='color:white;' colspan='2'>Datos de Trayectoria Atmosférica ({l_num_str})</th></tr>"
            f"<tr><td><b>Departamento Origen:</b></td><td>{html.escape(dpto)}</td></tr>"
            f"<tr><td><b>Municipio Origen:</b></td><td>{html.escape(muni)}</td></tr>"
            f"<tr><td><b>Tipo de Trayectoria:</b></td><td>{html.escape(tipo_trayc)}</td></tr>"
            f"<tr><td><b>Número de Trayectoria:</b></td><td>{html.escape(l_num_str)}</td></tr>"
            f"<tr><td><b>Fecha:</b></td><td>{html.escape(fecha_str)}</td></tr>"
            f"<tr><td><b>Hora:</b></td><td>{html.escape(hora_str)}</td></tr>"
            f"<tr><td><b>Duración:</b></td><td>{html.escape(duracion_str)}</td></tr>"
            f"<tr><td><b>Modelo:</b></td><td>{html.escape(str(model_name))}</td></tr>"
            "</table>"
        )

        kml_lines.append('    <Placemark>')
        kml_lines.append(f'      <name>{html.escape(line_name)}</name>')
        kml_lines.append(f'      <description><![CDATA[{desc_table}]]></description>')
        kml_lines.append('      <ExtendedData>')
        kml_lines.append(f'        <Data name="Id"><value>{l_idx}</value></Data>')
        kml_lines.append(f'        <Data name="nom_dpto"><value>{html.escape(dpto)}</value></Data>')
        kml_lines.append(f'        <Data name="nom_muni"><value>{html.escape(muni)}</value></Data>')
        kml_lines.append(f'        <Data name="tipo_trayc"><value>{html.escape(tipo_trayc)}</value></Data>')
        kml_lines.append(f'        <Data name="num_trayc"><value>{html.escape(l_num_str)}</value></Data>')
        kml_lines.append(f'        <Data name="fecha"><value>{html.escape(fecha_str)}</value></Data>')
        kml_lines.append(f'        <Data name="hora"><value>{html.escape(hora_str)}</value></Data>')
        kml_lines.append(f'        <Data name="duracion"><value>{html.escape(duracion_str)}</value></Data>')
        kml_lines.append('      </ExtendedData>')
        kml_lines.append('      <Style>')
        kml_lines.append('        <LineStyle>')
        kml_lines.append(f'          <color>{line_color}</color>')
        kml_lines.append('          <width>3.5</width>')
        kml_lines.append('        </LineStyle>')
        kml_lines.append('      </Style>')
        kml_lines.append('      <LineString>')
        kml_lines.append('        <extrude>1</extrude>')
        kml_lines.append('        <tessellate>1</tessellate>')
        kml_lines.append('        <altitudeMode>relativeToGround</altitudeMode>')
        kml_lines.append('        <coordinates>')
        coord_str = ' '.join([
            f"{c[0]},{c[1]},{c[2] if len(c) > 2 else props.get('altitude_agl_m', 0)}"
            for c in coords
        ])
        kml_lines.append(f'          {coord_str}')
        kml_lines.append('        </coordinates>')
        kml_lines.append('      </LineString>')
        kml_lines.append('    </Placemark>')

    # 2. Exportar Puntos (con el municipio y depto REAL punto por punto)
    sorted_points = sorted(
        raw_points,
        key=lambda p: float((p.get("properties") or {}).get("edad_h", (p.get("properties") or {}).get("hour", 0.0)))
    )
    base_id = 1000

    for p_idx, feat in enumerate(sorted_points):
        props = feat.get("properties") or {}
        coords = feat.get("geometry", {}).get("coordinates") or [0, 0]
        lon = float(coords[0])
        lat = float(coords[1])
        pt_geom = Point(lon, lat)

        # Resolver municipio y departamento específico de ESTE punto
        pt_dept, pt_muni = resolve_point_location(pt_geom, muni_polys, dpto, muni)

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
        pt_name = f"Punto {p_id} - {p_num_str} ({pt_muni})"

        # Color térmico según altitud
        if alt_f < 500:
            p_color = "ffd4b606"
        elif alt_f < 1200:
            p_color = "ff5ec522"
        elif alt_f < 2200:
            p_color = "ff08b3ea"
        elif alt_f < 3200:
            p_color = "ff1673f9"
        else:
            p_color = "fff755a8"

        is_origin = (p_idx == 0)

        desc_table = (
            "<table border='1' cellpadding='4' cellspacing='0' style='font-family:sans-serif;font-size:12px;border-collapse:collapse;'>"
            f"<tr><th bgcolor='#0284c7' style='color:white;' colspan='2'>{pt_name}</th></tr>"
            f"<tr><td><b>ID Punto:</b></td><td>{p_id}</td></tr>"
            f"<tr><td><b>Departamento:</b></td><td>{html.escape(pt_dept)}</td></tr>"
            f"<tr><td><b>Municipio:</b></td><td>{html.escape(pt_muni)}</td></tr>"
            f"<tr><td><b>Tipo de Trayectoria:</b></td><td>{html.escape(tipo_trayc)}</td></tr>"
            f"<tr><td><b>Número de Trayectoria:</b></td><td>{html.escape(p_num_str)}</td></tr>"
            f"<tr><td><b>Fecha:</b></td><td>{html.escape(fecha_str)}</td></tr>"
            f"<tr><td><b>Hora:</b></td><td>{html.escape(hora_str)}</td></tr>"
            f"<tr><td><b>Duración:</b></td><td>{html.escape(duracion_str)}</td></tr>"
            f"<tr><td><b>Metros MSL:</b></td><td>{alt_f:.1f} m</td></tr>"
            f"<tr><td><b>Longitud (X):</b></td><td>{lon:.7f}</td></tr>"
            f"<tr><td><b>Latitud (Y):</b></td><td>{lat:.7f}</td></tr>"
            "</table>"
        )

        kml_lines.append('    <Placemark>')
        kml_lines.append(f'      <name>{html.escape(pt_name)}</name>')
        kml_lines.append(f'      <description><![CDATA[{desc_table}]]></description>')
        kml_lines.append('      <ExtendedData>')
        kml_lines.append(f'        <Data name="id"><value>{p_id}</value></Data>')
        kml_lines.append(f'        <Data name="id_1"><value>{p_id}</value></Data>')
        kml_lines.append(f'        <Data name="id_12"><value>{p_id}</value></Data>')
        kml_lines.append(f'        <Data name="nom_dpto"><value>{html.escape(pt_dept)}</value></Data>')
        kml_lines.append(f'        <Data name="nom_muni"><value>{html.escape(pt_muni)}</value></Data>')
        kml_lines.append(f'        <Data name="tipo_trayc"><value>{html.escape(tipo_trayc)}</value></Data>')
        kml_lines.append(f'        <Data name="num_trayc"><value>{html.escape(p_num_str)}</value></Data>')
        kml_lines.append(f'        <Data name="fecha"><value>{html.escape(fecha_str)}</value></Data>')
        kml_lines.append(f'        <Data name="hora"><value>{html.escape(hora_str)}</value></Data>')
        kml_lines.append(f'        <Data name="duracion"><value>{html.escape(duracion_str)}</value></Data>')
        kml_lines.append(f'        <Data name="metros_MSL"><value>{alt_f:.1f}</value></Data>')
        kml_lines.append(f'        <Data name="longitud_x"><value>{lon:.7f}</value></Data>')
        kml_lines.append(f'        <Data name="latitud_y"><value>{lat:.7f}</value></Data>')
        kml_lines.append('      </ExtendedData>')
        kml_lines.append('      <Style>')
        kml_lines.append('        <IconStyle>')
        kml_lines.append(f'          <scale>{1.3 if is_origin else 0.85}</scale>')
        kml_lines.append(f'          <color>{p_color}</color>')
        kml_lines.append('          <Icon><href>http://maps.google.com/mapfiles/kml/shapes/shaded_dot.png</href></Icon>')
        kml_lines.append('        </IconStyle>')
        kml_lines.append('      </Style>')
        kml_lines.append('      <Point>')
        kml_lines.append('        <altitudeMode>relativeToGround</altitudeMode>')
        kml_lines.append(f'        <coordinates>{lon},{lat},{alt_f}</coordinates>')
        kml_lines.append('      </Point>')
        kml_lines.append('    </Placemark>')

    # 3. Exportar Polígonos si existen
    for feat in raw_polys:
        geom = feat.get("geometry") or {}
        props = feat.get("properties") or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates")
        if not gtype or not coords:
            continue

        color_rgba = props.get("color_rgba") or [245, 158, 11, 0.45]
        kml_poly_color = _rgba_to_kml_color(color_rgba)
        kml_stroke_color = _rgba_to_kml_color([color_rgba[0], color_rgba[1], color_rgba[2], 0.9])
        conc_val = props.get("concentration") or props.get("valor_concentracion", "")

        kml_lines.append('    <Placemark>')
        kml_lines.append(f'      <name>Isolínea {conc_val}</name>')
        kml_lines.append('      <Style>')
        kml_lines.append('        <LineStyle>')
        kml_lines.append(f'          <color>{kml_stroke_color}</color>')
        kml_lines.append('          <width>1.8</width>')
        kml_lines.append('        </LineStyle>')
        kml_lines.append('        <PolyStyle>')
        kml_lines.append(f'          <color>{kml_poly_color}</color>')
        kml_lines.append('          <fill>1</fill>')
        kml_lines.append('          <outline>1</outline>')
        kml_lines.append('        </PolyStyle>')
        kml_lines.append('      </Style>')

        polygon_list = [coords] if gtype == "Polygon" else coords
        for poly in polygon_list:
            if not poly:
                continue
            kml_lines.append('      <Polygon>')
            kml_lines.append('        <outerBoundaryIs>')
            kml_lines.append('          <LinearRing>')
            kml_lines.append('            <coordinates>')
            ring_str = ' '.join([f"{c[0]},{c[1]},0" for c in poly[0]])
            kml_lines.append(f'              {ring_str}')
            kml_lines.append('            </coordinates>')
            kml_lines.append('          </LinearRing>')
            kml_lines.append('        </outerBoundaryIs>')
            kml_lines.append('      </Polygon>')
        kml_lines.append('    </Placemark>')

    kml_lines.append('  </Document>')
    kml_lines.append('</kml>')

    kml_content = '\n'.join(kml_lines)

    with zipfile.ZipFile(output_kmz_path, "w", zipfile.ZIP_DEFLATED) as kmz:
        kmz.writestr("doc.kml", kml_content)

    return output_kmz_path
