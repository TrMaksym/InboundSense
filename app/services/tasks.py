import asyncio
from contextlib import asynccontextmanager
import logging
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.celery_app import celery_app
from app.core.config import settings
from app.db.models import Event, Source, SourceType
from app.services.ml_engine import ml_engine
from app.services.nlp import process_event
from app.services.scraper import fetch_and_extract_text

logger = logging.getLogger(__name__)


@asynccontextmanager
async def get_worker_session():
    worker_engine = create_async_engine(settings.database_url, poolclass=NullPool)
    worker_session_factory = async_sessionmaker(
        bind=worker_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    try:
        async with worker_session_factory() as session:
            yield session
    finally:
        await worker_engine.dispose()


@celery_app.task(
    name="process_event_task",
    autoretry_for=(Exception,),
    retry_backoff=True,
    max_retries=3,
)
def process_event_task(event_id_str: str):
    event_id = uuid.UUID(event_id_str)

    async def _run():
        async with get_worker_session() as session:
            event_stmt = select(Event).where(Event.id == event_id)
            res = await session.execute(event_stmt)
            event = res.scalar_one_or_none()

            if not event:
                logger.warning("Event %s not found, skipping processing", event_id_str)
                return {"status": "not_found", "event_id": event_id_str}

            category, confidence = await asyncio.to_thread(
                ml_engine.classify, event.text
            )

            if hasattr(event, "category"):
                event.category = category
                await session.commit()

            await process_event(
                event_id=event_id,
                payload_text=event.text,
                db=session,
            )

            return {
                "status": "success",
                "event_id": event_id_str,
                "category": category,
                "confidence": confidence,
            }

    return asyncio.run(_run())


async def _pol_scraper_sources() -> None:
    async with get_worker_session() as session:
        query = select(Source).where(
            Source.source_type == SourceType.SCRAPER,
            Source.is_active.is_(True),
            Source.target_url.is_not(None),
        )
        result = await session.execute(query)
        sources = result.scalars().all()

        for source in sources:
            try:
                text = await fetch_and_extract_text(source.target_url)
                if not text:
                    continue

                event = Event(text=text, source_id=source.id)
                session.add(event)
                source.last_polled_at = func.now()
                await session.commit()
                await session.refresh(event)

                process_event_task.delay(str(event.id))

            except Exception:
                await session.rollback()
                logger.exception(
                    "Error processing source id=%s url=%s",
                    source.id,
                    source.target_url,
                )


@celery_app.task(name="poll_scraper_sources_task")
def poll_scraper_sources_task() -> None:
    asyncio.run(_pol_scraper_sources())