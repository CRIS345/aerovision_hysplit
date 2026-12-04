from celery import Celery
from celery.schedules import crontab
from core.config import settings

celery_app = Celery(
    "aerovision_hysplit_tasks",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=["tasks.celery_tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    result_expires=86400,
    worker_prefetch_multiplier=1,
    task_acks_late=True,
    # Programación automática con Celery Beat (Fase 2 IDEAM)
    beat_schedule={
        "descarga-automatica-semanal-gdas1": {
            "task": "sync_weekly_gdas1_task",
            # Se ejecuta cada lunes a las 06:00 UTC
            "schedule": crontab(day_of_week="monday", hour=6, minute=0),
            "args": (),
        },
    },
)
