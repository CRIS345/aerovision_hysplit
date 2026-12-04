import re
import unicodedata
from datetime import datetime
from typing import Optional


def sanitize_filename_part(text: str) -> str:
    """
    Sanitiza una cadena para que sea un nombre de archivo seguro en Windows/Linux
    y compatible con el estándar ESRI Shapefile:
    - Remueve tildes y diacríticos (ej. 'Bogotá' -> 'Bogota').
    - Sustituye espacios y caracteres no alfanuméricos por guiones bajos.
    - Elimina guiones bajos repetidos.
    """
    if not text:
        return ""
    # Descomponer caracteres Unicode (tildes, diéresis, ñ -> n)
    nfkd = unicodedata.normalize('NFKD', text)
    cleaned = "".join([c for c in nfkd if not unicodedata.combining(c)])
    # Reemplazar cualquier caracter que no sea letra, número, guión o guión bajo
    cleaned = re.sub(r'[^a-zA-Z0-9_-]', '_', cleaned).strip('_')
    # Compactar guiones bajos consecutivos
    cleaned = re.sub(r'_+', '_', cleaned)
    return cleaned


def generate_custom_run_name(client_name: Optional[str] = None, date_ref: Optional[datetime] = None) -> str:
    """
    Genera el nombre estandarizado: ddmmaa_nombreElegidoporCliente.
    
    Ejemplos:
      generate_custom_run_name("incendio_boyaca") -> "291126_incendio_boyaca"
      generate_custom_run_name("Quema Villa de Leyva!") -> "291126_Quema_Villa_de_Leyva"
      generate_custom_run_name(None) -> "291126_simulacion_143522"
    """
    dt = date_ref or datetime.now()
    prefix = dt.strftime("%d%m%y")  # ddmmaa (día, mes, año a 2 dígitos)

    if not client_name or not client_name.strip():
        sanitized = f"simulacion_{dt.strftime('%H%M%S')}"
    else:
        sanitized = sanitize_filename_part(client_name)
        if not sanitized:
            sanitized = f"simulacion_{dt.strftime('%H%M%S')}"

    return f"{prefix}_{sanitized}"


def split_run_name(custom_run_name: str) -> tuple[str, str]:
    """
    Descompone un nombre con formato 'ddmmaa_nombre' en su prefijo de fecha y el nombre cliente.
    Si no tiene prefijo ddmmaa, usa la fecha de hoy.
    """
    match = re.match(r"^(\d{6})_(.+)$", custom_run_name)
    if match:
        return match.group(1), match.group(2)
    return datetime.now().strftime("%d%m%y"), custom_run_name
