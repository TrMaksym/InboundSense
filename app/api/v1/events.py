from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import invalidate_search_cache
from app.core.rate_limiter import rate_limiter
from app.db.models import Event
from app.db.session import get_db
from app.schemas.event import EventResponse, EventCreate
from app.services.tasks import process_event_task
router = APIRouter(prefix="/events", tags=["events"])

@router.post("/", response_model=EventResponse, status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(rate_limiter(limit=15, window_seconds=60))])
async def create_event(
    event_in: EventCreate,
    db: AsyncSession = Depends(get_db),
) -> Event:
    event = Event(text=event_in.text, source_id=event_in.source_id)
    db.add(event)
    await db.commit()
    await invalidate_search_cache()
    await db.refresh(event)

    process_event_task.delay(str(event.id))

    return event

@router.get("/{event_id}", response_model=EventResponse, dependencies=[Depends(rate_limiter(limit=100, window_seconds=60))])
async def get_event(event_id: UUID, db: AsyncSession = Depends(get_db)) -> Event:
    query = select(Event).where(Event.id == event_id)
    result = await db.execute(query)
    event = result.scalar_one_or_none()
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return event
