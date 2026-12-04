from core.config import settings
from motor.motor_asyncio import AsyncIOMotorClient

mongo_client = AsyncIOMotorClient(
    settings.MONGO_URI,
    serverSelectionTimeoutMS=2000
)
db = mongo_client["aerovision"]
