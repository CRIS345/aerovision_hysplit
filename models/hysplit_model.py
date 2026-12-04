from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any, Literal
from enum import Enum

class TrajectoryDirection(str, Enum):
    FORWARD = "forward"
    BACKWARD = "backward"

class TrajectoryRequest(BaseModel):
    latitude: float = Field(..., ge=-90.0, le=90.0, description="Latitud del punto de inicio")
    longitude: float = Field(..., ge=-180.0, le=180.0, description="Longitud del punto de inicio")
    heights_agl: List[int] = Field(
        default=[100, 500, 1500],
        description="Alturas de inicio en metros sobre el nivel del suelo (AGL)"
    )
    duration_hours: int = Field(
        default=24,
        ge=1,
        le=168,
        description="Duración de la trayectoria en horas (1 a 168)"
    )
    direction: TrajectoryDirection = Field(
        default=TrajectoryDirection.FORWARD,
        description="Dirección de la trayectoria: forward (dispersión futura) o backward (origen)"
    )
    use_api: Optional[bool] = Field(
        default=None,
        description="Selector de motor: True para NOAA READY API, False para Motor Local GDAS1. Si se define, sobrescribe 'engine'"
    )
    engine: Literal["auto", "local_gdas", "noaa_ready"] = Field(
        default="auto",
        description="Motor a utilizar: 'local_gdas' (binario local + GDAS1), 'noaa_ready' (API NOAA oficial), o 'auto'"
    )
    met_model: str = Field(
        default="gfs0p25",
        description="Modelo meteorológico para NOAA READY API (e.g. gfs0p25, gdas1, nam)"
    )
    meteo_filename: Optional[str] = Field(
        default=None,
        description="Archivo GDAS1 local a utilizar (e.g. gdas1.oct24.w2). Si no se define, usa el predefinido"
    )
    api_key: Optional[str] = Field(
        default=None,
        description="API Key de NOAA READY (opcional si ya está configurada en el servidor)"
    )
    start_time_utc: Optional[str] = Field(
        default=None,
        description="Fecha y hora de inicio en formato ISO o 'current' para tiempo real"
    )
    bypass_cache: bool = Field(
        default=False,
        description="Si es True, fuerza el cálculo ignorando la caché de Redis"
    )
    nom_dpto: Optional[str] = Field(
        default=None,
        description="Nombre del departamento oficial (e.g. Boyacá)"
    )
    nom_muni: Optional[str] = Field(
        default=None,
        description="Nombre del municipio oficial (e.g. Villa de Leyva)"
    )
    nombre_cliente: Optional[str] = Field(
        default=None,
        description="Nombre personalizado asignado por el usuario (ej. incendio_boyaca)"
    )


class TrajectoryPoint(BaseModel):
    lat: float
    lng: float
    height_agl: float
    hour: int
    pressure_hpa: Optional[float] = None
    temperature_k: Optional[float] = None
    time_utc: Optional[str] = None

class TrajectoryLevel(BaseModel):
    level_m: int
    points: List[TrajectoryPoint]

class FireSource(BaseModel):
    name: str = Field(..., description="Nombre del foco de quema/calor")
    latitude: float = Field(..., ge=-90.0, le=90.0, description="Latitud WGS84")
    longitude: float = Field(..., ge=-180.0, le=180.0, description="Longitud WGS84")
    region: Optional[str] = Field(default=None, description="Región o departamento")
    intensity: Optional[str] = Field(default="Moderada", description="Intensidad (Baja, Moderada, Alta, Crítica)")

class FireBatchTrajectoryRequest(BaseModel):
    fires: Optional[List[FireSource]] = Field(
        default=None,
        description="Lista de focos de incendio o fuentes de emisión"
    )
    latitude: Optional[float] = Field(
        default=None, ge=-90.0, le=90.0, description="Latitud opcional para fuente de emisión única"
    )
    longitude: Optional[float] = Field(
        default=None, ge=-180.0, le=180.0, description="Longitud opcional para fuente de emisión única"
    )
    source_name: Optional[str] = Field(
        default="Foco Seleccionado", description="Nombre del foco puntual"
    )
    direction: TrajectoryDirection = Field(
        default=TrajectoryDirection.FORWARD,
        description="Dirección de la trayectoria: forward (dispersión hacia adelante) o backward"
    )
    duration_hours: int = Field(default=24, ge=1, le=168, description="Horas de transporte de humo (1 a 168)")
    heights_agl: List[int] = Field(default=[100, 500, 1500], description="Niveles de inyección de humo m AGL")
    engine: str = Field(
        default="noaa_ready",
        description="Motor de cálculo: Exclusivamente 'noaa_ready' (NOAA READY HYSPLIT API /api/v1/disp)"
    )
    met_model: str = Field(default="gfs0p25", description="Modelo para NOAA READY API: 'gfs0p25', 'gfs', 'gdas1', 'rrfsus'")
    meteo_filename: Optional[str] = Field(default=None, description="Archivo meteorológico referencial")
    api_key: Optional[str] = Field(default=None, description="API Key opcional de NOAA (si no está en .env)")
    start_time_utc: Optional[str] = Field(default=None, description="Fecha de inicio UTC (ISO)")
    bypass_cache: bool = Field(default=False, description="Si es True, fuerza el cálculo ignorando la caché de Redis")
    emission_rate: float = Field(default=1.0, ge=0.0001, le=100000.0, description="Tasa de emisión / cantidad de masa liberada")
    emission_duration_hours: Optional[float] = Field(
        default=24.0, ge=0.1, le=168.0, description="Duración de la emisión en horas"
    )
    emission_mode: Literal["continuous", "puff"] = Field(
        default="continuous", description="Modo de emisión: 'continuous' (pluma continua) o 'puff' (bocanada instantánea)"
    )
    # Parámetros oficiales NOAA READY Dispersion (v0.8.0)
    release_top: float = Field(default=100.0, ge=0.0, le=30000.0, description="Altura superior de emisión en metros AGL (releaseTop)")
    release_bottom: float = Field(default=0.0, ge=0.0, le=30000.0, description="Altura base de emisión en metros AGL (releaseBottom)")
    release_quantity: float = Field(default=1.0, ge=0.0001, description="Release quantity (masa o tasa)")
    release_units: str = Field(default="mass", description="Unidades de masa (mass, kg/h)")
    release_duration_hours: float = Field(default=24.0, ge=0.1, le=168.0, description="Duración de liberación en horas (convertida a minutos para API)")
    averaging_interval_hours: float = Field(default=1.0, ge=0.25, le=24, description="Período de promediado de concentración en horas (averagingPeriod: 0.25, 0.5, 0.75, 1, 2, 3, 4, 6, 8, 12, 24)")
    top_of_layer: float = Field(default=100.0, ge=10.0, le=30000.0, description="Altura superior de capa promediada en metros AGL (averagedLayerTop >= 100m)")
    application: Literal["none", "prescribedBurn"] = Field(default="none", description="Aplicación: 'none' (genérica) o 'prescribedBurn' (quema prescrita)")
    burn_area_acres: float = Field(default=100.0, ge=0.1, description="Área de quema prescrita en acres (burnArea)")
    flaming_burn_duration_hours: int = Field(default=8, ge=1, le=12, description="Duración de la fase de llama en horas (flamingBurnDuration: 1-12)")
    reply_email: Optional[str] = Field(default=None, description="Correo electrónico opcional de notificación oficial NOAA")
    include_diagnostics: bool = Field(default=False, description="Incluir diagnósticos meteorológicos en la salida")
    compute_center_of_mass: bool = Field(default=False, description="Calcular trayectoria de centro de masa")
    gis_output: str = Field(default="kmz", description="Salida GIS: none, kmz, shapefile")
    nombre_cliente: Optional[str] = Field(default=None, description="Nombre personalizado asignado por el usuario (ej. quema_vichada)")
    nom_dpto: Optional[str] = Field(default=None, description="Nombre del departamento oficial (e.g. Vichada)")
    nom_muni: Optional[str] = Field(default=None, description="Nombre del municipio oficial (e.g. Cumaribo)")

