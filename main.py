import os
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.staticfiles import StaticFiles

from core.config import settings
from routers.api_colombia import api_colombia
from routers.hysplit import hysplit_router
from routers.api_v1.router import api_v1_router
from services.cache_service import cache_service

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger("aerovision_ideam")

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"Iniciando {settings.PROJECT_NAME}...")
    settings.resolve_paths()
    
    Path(settings.METEO_DIR).mkdir(parents=True, exist_ok=True)
    Path(settings.OUTPUT_DIR).mkdir(parents=True, exist_ok=True)
    Path(settings.RUNS_TMP_DIR).mkdir(parents=True, exist_ok=True)
    
    yield
    # Limpieza al apagar la aplicación
    logger.info("Cerrando recursos y conexiones de AeroVision IDEAM...")
    await cache_service.close()

app = FastAPI(
    title="AeroVision IDEAM API",
    description="Backend unificado para monitoreo de calidad del aire, cálculo de dispersión con motor HYSPLIT, Celery, Redis y puente con ArcGIS Enterprise",
    version="1.0.0",
    lifespan=lifespan
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,       
    allow_credentials=True,
    allow_methods=["*"],      
    allow_headers=["*"],
)

# Servidor de widgets estáticos para ArcGIS Enterprise
widgets_dir = os.path.join(os.path.dirname(__file__), "experience-builder", "client", "your-extensions", "widgets")
if os.path.exists(widgets_dir):
    app.mount("/widgets", StaticFiles(directory=widgets_dir), name="widgets")

# Inclusión de Routers de AeroVision General
app.include_router(api_colombia.router)
app.include_router(hysplit_router.router)

# Inclusión de Routers del Motor HYSPLIT (v1)
app.include_router(api_v1_router, prefix=settings.API_V1_STR)

@app.get("/")
def read_root():
    return {
        "app": "AeroVision IDEAM API",
        "project": settings.PROJECT_NAME,
        "version": "1.0.0",
        "status": "online",
        "docs": "/docs",
        "api_v1": settings.API_V1_STR
    }

@app.get("/health")
async def healthcheck():
    """
    Endpoint de chequeo de salud del sistema, Redis, HYSPLIT y almacenamiento.
    Compatible con Docker Compose y monitores de infraestructura.
    """
    redis_ok = False
    redis_err = None
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(settings.REDIS_URL)
        redis_ok = await r.ping()
        await r.aclose()
    except Exception as e:
        redis_err = str(e)

    hysplit_bin_exists = Path(settings.HYSPLIT_EXEC_PATH).exists()
    meteo_dir_exists = Path(settings.METEO_DIR).exists()

    return {
        "status": "healthy",
        "service": "aerovision-ideam",
        "redis_connected": redis_ok,
        "redis_error": redis_err,
        "hysplit_binary_found": hysplit_bin_exists,
        "hysplit_path": settings.HYSPLIT_EXEC_PATH,
        "meteo_dir": settings.METEO_DIR,
        "meteo_dir_exists": meteo_dir_exists,
    }
