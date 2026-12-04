import json
import logging
import time
import socket
from typing import Optional, Any
from urllib.parse import urlparse
import redis.asyncio as redis
from core.config import settings

logger = logging.getLogger("aerovision.cache")

class CacheService:
    def __init__(self):
        self._redis: Optional[redis.Redis] = None
        self._last_failed_attempt: float = 0
        self._cooldown_seconds: float = 60.0
        parsed = urlparse(settings.REDIS_URL)
        host = parsed.hostname or "127.0.0.1"
        self._host = "127.0.0.1" if host == "localhost" else host
        self._port = parsed.port or 6379

    def _is_port_open(self) -> bool:
        """Verificación instantánea de socket (sub-milisegundo)"""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.05)
                return s.connect_ex((self._host, self._port)) == 0
        except Exception:
            return False

    async def get_client(self) -> Optional[redis.Redis]:
        # Si falló recientemente o el puerto está cerrado, no intentar
        if time.time() - self._last_failed_attempt < self._cooldown_seconds:
            return None

        if not self._is_port_open():
            self._last_failed_attempt = time.time()
            return None

        if self._redis is None:
            try:
                self._redis = redis.from_url(
                    settings.REDIS_URL,
                    decode_responses=True,
                    socket_connect_timeout=0.5,
                    socket_timeout=0.5,
                    retry_on_timeout=False
                )
            except Exception as e:
                logger.warning(f"Error inicializando cliente Redis: {e}")
                self._last_failed_attempt = time.time()
                self._redis = None
                return None
        return self._redis

    async def get(self, key: str) -> Optional[Any]:
        try:
            client = await self.get_client()
            if not client:
                return None
            val = await client.get(key)
            if val:
                return json.loads(val)
        except Exception as e:
            logger.debug(f"Cache miss o error ({key}): {e}")
            self._last_failed_attempt = time.time()
            self._redis = None
        return None

    async def set(self, key: str, value: Any, ttl_seconds: int = 10800) -> bool:
        try:
            client = await self.get_client()
            if not client:
                return False
            payload = json.dumps(value)
            await client.setex(key, ttl_seconds, payload)
            return True
        except Exception as e:
            logger.debug(f"Error al escribir en Redis ({key}): {e}")
            self._last_failed_attempt = time.time()
            self._redis = None
            return False

    async def close(self):
        if self._redis:
            try:
                await self._redis.close()
            except Exception:
                pass
            self._redis = None

cache_service = CacheService()
