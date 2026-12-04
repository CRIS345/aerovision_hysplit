from fastapi import APIRouter
from routers.api_v1 import trajectories, meteo, fires, history

api_v1_router = APIRouter()
api_v1_router.include_router(trajectories.router)
api_v1_router.include_router(meteo.router)
api_v1_router.include_router(fires.router)
api_v1_router.include_router(history.router)

