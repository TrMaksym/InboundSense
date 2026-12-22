import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.tasks import (
    _pol_scraper_sources,
    poll_scraper_sources_task,
    process_event_task,
)


def _make_fake_session_ctx(session_mock):
    @asynccontextmanager
    async def _ctx():
        yield session_mock

    return _ctx


def test_process_event_task_success():
    event_id = uuid.uuid4()
    fake_event = MagicMock()
    fake_event.id = event_id
    fake_event.text = "FastAPI Redis Celery event text"
    fake_event.category = None

    fake_result = MagicMock()
    fake_result.scalar_one_or_none.return_value = fake_event

    fake_session = AsyncMock()
    fake_session.execute.return_value = fake_result

    with (
        patch(
            "app.services.tasks.get_worker_session",
            _make_fake_session_ctx(fake_session),
        ),
        patch(
            "app.services.tasks.ml_engine.classify",
            return_value=("tech", 0.95),
        ) as mock_classify,
        patch(
            "app.services.tasks.process_event",
            new_callable=AsyncMock,
        ) as mock_process_event,
    ):
        result = process_event_task(str(event_id))

    assert result == {
        "status": "success",
        "event_id": str(event_id),
        "category": "tech",
        "confidence": 0.95,
    }
    assert fake_event.category == "tech"
    fake_session.commit.assert_awaited_once()
    mock_classify.assert_called_once_with(fake_event.text)
    mock_process_event.assert_awaited_once_with(
        event_id=event_id,
        payload_text=fake_event.text,
        db=fake_session,
    )


def test_process_event_task_not_found():
    event_id = uuid.uuid4()

    fake_result = MagicMock()
    fake_result.scalar_one_or_none.return_value = None

    fake_session = AsyncMock()
    fake_session.execute.return_value = fake_result

    with patch(
        "app.services.tasks.get_worker_session",
        _make_fake_session_ctx(fake_session),
    ):
        result = process_event_task(str(event_id))

    assert result == {"status": "not_found", "event_id": str(event_id)}
    fake_session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_pol_scraper_sources_handles_success_empty_and_error():
    src_ok = MagicMock()
    src_ok.id = uuid.uuid4()
    src_ok.target_url = "https://example.com/ok"

    src_empty = MagicMock()
    src_empty.id = uuid.uuid4()
    src_empty.target_url = "https://example.com/empty"

    src_err = MagicMock()
    src_err.id = uuid.uuid4()
    src_err.target_url = "https://example.com/error"

    fake_scalars = MagicMock()
    fake_scalars.all.return_value = [src_ok, src_empty, src_err]

    fake_result = MagicMock()
    fake_result.scalars.return_value = fake_scalars

    fake_session = AsyncMock()
    fake_session.execute.return_value = fake_result
    fake_session.add = MagicMock()

    async def _fake_fetch(url: str):
        if url == src_ok.target_url:
            return "Scraped valid text"
        if url == src_empty.target_url:
            return ""
        raise RuntimeError("Network failure")

    with (
        patch(
            "app.services.tasks.get_worker_session",
            _make_fake_session_ctx(fake_session),
        ),
        patch(
            "app.services.tasks.fetch_and_extract_text",
            side_effect=_fake_fetch,
        ),
        patch("app.services.tasks.process_event_task.delay") as mock_delay,  # type: ignore[attr-defined]
    ):
        await _pol_scraper_sources()

    fake_session.add.assert_called_once()
    fake_session.commit.assert_awaited_once()
    fake_session.refresh.assert_awaited_once()
    fake_session.rollback.assert_awaited_once()
    mock_delay.assert_called_once()


def test_poll_scraper_sources_task_calls_coroutine():
    with patch(
        "app.services.tasks._pol_scraper_sources",
        new_callable=AsyncMock,
    ) as mock_poll:
        poll_scraper_sources_task()

    mock_poll.assert_awaited_once()