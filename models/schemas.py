from datetime import datetime
from typing import Optional, List, Dict, Any, Literal, Union
from pydantic import BaseModel, Field


class TrajectoryRequest(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0, description="Latitud (WGS84)")
    lon: float = Field(..., ge=-180.0, le=180.0, description="Longitud (WGS84)")
    alt_agl: float = Field(default=500.0, ge=0.0, le=30000.0, description="Altura m AGL")
    heights_agl: Optional[List[float]] = Field(default=None, description="Lista de hasta 3 alturas m AGL (ej. [100, 500, 1500])")
    start_time: datetime = Field(..., description="Fecha y hora de inicio UTC")
    duration_hours: int = Field(default=-48, ge=-720, le=720, description="Duracion horas (negativo = atras)")
    vertical_motion: int = Field(default=0, ge=0, le=8, description="Movimiento vertical (0 = data)")
    top_of_model: float = Field(default=16000.0, gt=0.0, description="Techo del modelo m AGL")
    meteo_filename: str = Field(default="oct1618.BIN", description="Archivo meteorologico ARL")
    use_api: bool = Field(default=False, description="Decide el motor: True para NOAA READY API, False para motor local GDAS1")
    met_model: str = Field(default="gfs0p25", description="Modelo meteorológico NOAA READY (ej. GFS, GFS0p25, GDAS1, RRFSUS)")
    api_key: Optional[str] = Field(default=None, description="API Key opcional de NOAA READY (sobrescribe .env)")
    nom_dpto: Optional[str] = Field(default=None, description="Nombre del departamento (ej. Boyacá)")
    nom_muni: Optional[str] = Field(default=None, description="Nombre del municipio (ej. Villa de Leyva)")
    nombre_cliente: Optional[str] = Field(default=None, description="Nombre personalizado asignado por el usuario (ej. incendio_boyaca)")

    def generate_id_corrida(self) -> str:
        date_str = self.start_time.strftime("%Y%m%d%H")
        lat_str = f"{abs(self.lat):.2f}{'N' if self.lat >= 0 else 'S'}"
        lon_str = f"{abs(self.lon):.2f}{'E' if self.lon >= 0 else 'W'}"
        if self.heights_agl and len(self.heights_agl) > 1:
            alt_str = "_".join(str(int(h)) for h in self.heights_agl[:3]) + "M"
        else:
            alt_val = self.heights_agl[0] if (self.heights_agl and len(self.heights_agl) > 0) else self.alt_agl
            alt_str = f"{int(alt_val)}M"
        dur_str = f"{abs(self.duration_hours)}{'B' if self.duration_hours < 0 else 'F'}"
        if self.use_api:
            return f"READY_{date_str}_{lat_str}_{lon_str}_{alt_str}_{dur_str}_{self.met_model}"
        met_str = self.meteo_filename.replace(".", "_")
        return f"CORR_{date_str}_{lat_str}_{lon_str}_{alt_str}_{dur_str}_{met_str}"


class TrajectoryPoint(BaseModel):
    id_corrida: str
    id_trayectoria: int = 1
    num_trayc: Optional[str] = "T1"
    fecha_hora: str
    latitud: float
    longitud: float
    altura_agl_m: float
    level_agl_m: Optional[float] = None
    presion_hpa: float
    edad_h: float


class TrajectoryLine(BaseModel):
    id_corrida: str
    id_trayectoria: int = 1
    num_trayc: Optional[str] = "T1"
    origen_lat: float
    origen_lon: float
    altura_inicio_m: float
    level_agl_m: Optional[float] = None
    direccion: Literal["Adelante", "Atras"]
    duracion_h: int
    meteorologia: str
    inicio_utc: str
    creado_en: str
    color: Optional[str] = None
    color_rgb: Optional[List[int]] = None


class TrajectoryResult(BaseModel):
    id_corrida: str
    task_id: str
    status: str
    direccion: str
    total_puntos: int
    linea: TrajectoryLine
    lineas: Optional[List[TrajectoryLine]] = None
    puntos: List[TrajectoryPoint]
    geojson_puntos: Dict[str, Any]
    geojson_lineas: Dict[str, Any]
    shapefile_disponible: bool = False
    uuid: Optional[str] = None
    is_ready_api: bool = False
    zip_filename: Optional[str] = None
    daily_counts: Optional[Dict[str, Any]] = None


class ReadyDailyCounts(BaseModel):
    limit: int = 250
    calls: int


class ReadySubmissionResponse(BaseModel):
    uuid: str
    filename: Optional[str] = None
    message: str
    dailyCounts: ReadyDailyCounts


class TaskStatusResponse(BaseModel):
    task_id: str
    id_corrida: Optional[str] = None
    status: str
    progress: Optional[int] = None
    message: Optional[str] = None
    error: Optional[str] = None
    result: Optional[Union[TrajectoryResult, Dict[str, Any]]] = None


class RenameHistoryRequest(BaseModel):
    nuevo_nombre: str = Field(..., min_length=1, max_length=100, description="Nuevo nombre para la consulta (ej. foco_boyaca)")

