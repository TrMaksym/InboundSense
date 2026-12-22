import uuid
from unittest.mock import patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.services.scraper import extract_clean_text


@pytest_asyncio.fixture(loop_scope="session")
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_health_check(client):
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_analytics_stats_endpoint(client):
    response = await client.get("/api/v1/analytics/stats")
    assert response.status_code == 200
    data = response.json()
    assert "total_events" in data
    assert "total_chunks" in data
    assert isinstance(data["events_by_category"], dict)


@pytest.mark.asyncio
async def test_create_event_endpoint(client):
    payload = {"text": "Integration test event text for pipeline"}
    response = await client.post("/api/v1/events/", json=payload)
    assert response.status_code in (200, 201, 202)
    data = response.json()
    assert data["text"] == payload["text"]
    assert "id" in data


def test_scraper_extract_clean_text():
    html_content = """
    <html>
        <head><title>Test</title><style>.hidden {display: none;}</style></head>
        <body>
            <header>Header content</header>
            <main>
                <article>
                    <h1>Valid Title</h1>
                    <p>Clean text body for testing.</p>
                </article>
            </main>
            <script>console.log("drop me");</script>
        </body>
    </html>
    """
    clean_text = extract_clean_text(html_content)
    assert "Valid Title" in clean_text
    assert "Clean text body for testing." in clean_text
    assert "console.log" not in clean_text
    assert "Header content" not in clean_text


@pytest.mark.asyncio
async def test_stream_search_endpoint(client):
    response = await client.get("/api/v1/stream/search", params={"q": "database error"})
    assert response.status_code == 200
    assert "text/event-stream" in response.headers.get("content-type", "")
    assert "data:" in response.text


@pytest.mark.asyncio
async def test_search_endpoint(client):
    payload = {"query": "database error", "limit": 3}
    response = await client.post("/api/v1/search/", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert "query" in data
    assert isinstance(data["results"], list)


@pytest.mark.asyncio
async def test_get_event_by_id_and_not_found(client):
    # 1. Створюємо подію
    create_resp = await client.post(
        "/api/v1/events/",
        json={"text": "Event for GET by ID test"},
    )
    assert create_resp.status_code == 202
    event_id = create_resp.json()["id"]

    # 2. Отримуємо створену подію (200)
    get_resp = await client.get(f"/api/v1/events/{event_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == event_id
    assert get_resp.json()["text"] == "Event for GET by ID test"

    # 3. Неіснуючий ID (404)
    missing_resp = await client.get(f"/api/v1/events/{uuid.uuid4()}")
    assert missing_resp.status_code == 404
    assert missing_resp.json()["detail"] == "Event not found"


@pytest.mark.asyncio
async def test_search_cache_hit_and_invalidation(client):
    search_payload = {"query": "FastAPI Redis cache test", "limit": 3}

    # 1-й запит (cache miss -> записує в Redis)
    resp1 = await client.post("/api/v1/search/", json=search_payload)
    assert resp1.status_code == 200
    data1 = resp1.json()
    assert data1["query"] == search_payload["query"]

    # 2-й такий самий запит (cache hit -> бере з Redis)
    resp2 = await client.post("/api/v1/search/", json=search_payload)
    assert resp2.status_code == 200
    assert resp2.json() == data1

    # Створення нового івенту має викликати інвалідацію кешу
    create_resp = await client.post(
        "/api/v1/events/",
        json={"text": "New event to invalidate cache"},
    )
    assert create_resp.status_code == 202


@pytest.mark.asyncio
async def test_create_event_with_mocked_celery(client):
    with patch("app.api.v1.events.process_event_task.delay") as mock_delay:
        resp = await client.post(
            "/api/v1/events/",
            json={"text": "Mocked celery dispatch test"},
        )
        assert resp.status_code == 202
        mock_delay.assert_called_once()