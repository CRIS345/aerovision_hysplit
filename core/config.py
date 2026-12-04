from pathlib import Path
from typing import List
import tempfile
from pydantic_settings import BaseSettings, SettingsConfigDict

# Directorio raíz del proyecto (donde vive el archivo .env)
BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    PROJECT_NAME: str = "AeroVision IDEAM API (con HYSPLIT Engine)"
    API_V1_STR: str = "/api/v1"

    # Bases de datos y Caché (sin credenciales hardcodeadas; ver .env)
    MONGO_URI: str = "mongodb://localhost:27017/"
    REDIS_URL: str = "redis://localhost:6379/0"
    
    # Celery
    CELERY_BROKER_URL: str = "redis://localhost:6379/0"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/0"
    
    # API Colombia
    API_COLOMBIA_URL: str = "https://api-colombia.com/api/v1"

    # NASA FIRMS (Focos de calor activos en tiempo real)
    FIRMS_MAP_KEY: str = ""
    FIRMS_BASE_URL: str = "https://firms.modaps.eosdis.nasa.gov/api"
    FIRMS_BBOX: str = "-81.8,-4.5,-66.8,12.6"

    # NOAA HYSPLIT READY API & Remote/Local Engine
    HYSPLIT_API_KEY: str = ""
    HYSPLIT_BASE_URL: str = "https://apps.arl.noaa.gov/ready2"
    HYSPLIT_VERIFY_SSL: bool = True
    HYSPLIT_DEFAULT_MET_MODEL: str = "gfs0p25"
    HYSPLIT_ENGINE_URL: str = ""
    HYSPLIT_PREDEFINED_METEO: str = ""
    HYSPLIT_PREDEFINED_DATE: str = ""
    HYSPLIT_API_INITIAL_DELAY_SECONDS: int = 8
    HYSPLIT_API_POLL_INTERVAL_SECONDS: int = 10
    HYSPLIT_API_MAX_POLL_ATTEMPTS: int = 6
    
    # Directorios HYSPLIT
    HYSPLIT_DIR: str = "/opt/hysplit"
    HYSPLIT_EXEC_PATH: str = "/opt/hysplit/exec/hyts_std"
    METEO_DIR: str = "/app/data/meteo"
    OUTPUT_DIR: str = "/app/data/outputs"
    RUNS_TMP_DIR: str = "/tmp/hysplit_runs"
    
    # Política de retención meteorológica
    METEO_RETENTION_WEEKS: int = 4
    
    BACKEND_CORS_ORIGINS: List[str] = ["*"]
    
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
    )

    def resolve_paths(self):
        base_dir = BASE_DIR
        if not Path(self.HYSPLIT_DIR).exists():
            local_hysplit = base_dir / "hysplit.v5.4.2_UbuntuOS20.04.6LTS_public"
            if local_hysplit.exists():
                self.HYSPLIT_DIR = str(local_hysplit)
                self.HYSPLIT_EXEC_PATH = str(local_hysplit / "exec" / "hyts_std")
        
        if not Path(self.METEO_DIR).exists():
            local_meteo = base_dir / "data" / "meteo"
            local_meteo.mkdir(parents=True, exist_ok=True)
            self.METEO_DIR = str(local_meteo)

        if not Path(self.OUTPUT_DIR).exists():
            local_out = base_dir / "data" / "outputs"
            local_out.mkdir(parents=True, exist_ok=True)
            self.OUTPUT_DIR = str(local_out)

        if not Path(self.RUNS_TMP_DIR).exists():
            local_runs = Path(tempfile.gettempdir()) / "hysplit_runs"
            local_runs.mkdir(parents=True, exist_ok=True)
            self.RUNS_TMP_DIR = str(local_runs)


settings = Settings()
settings.resolve_paths()
