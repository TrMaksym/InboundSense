import asyncio
import uuid

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import make_search_cache_key, get_cached_json, set_cached_json
from app.core.rate_limiter import rate_limiter
from app.db.models import Chunk
from app.db.session import get_db
from app.schemas.search import SearchRequest, SearchResponse, SearchResultItem
from app.services.nlp import generate_embedding

router = APIRouter(prefix="/search", tags=["search"])

RRF_K = 60


@router.post("/", response_model=SearchResponse, dependencies=[Depends(rate_limiter(limit=15, window_seconds=60))])
async def search(
    request: SearchRequest,
    db: AsyncSession = Depends(get_db),
):
    cache_key = make_search_cache_key(
        request.query,
        request.limit,
        request.similarity_threshold,
    )
    cached = await get_cached_json(cache_key)
    if cached is not None:
        return cached
    embeddings = await asyncio.to_thread(generate_embedding, [request.query])
    raw_vector = list(embeddings)[0]
    candidate_limit = max(request.limit * 3, 20)

    if hasattr(raw_vector, "tolist"):
        query_vector = raw_vector.tolist()
    else:
        query_vector = [float(x) for x in raw_vector]

    distance = Chunk.embedding.cosine_distance(query_vector)
    stmt = select(Chunk, distance.label("distance")).where(Chunk.embedding.is_not(None))

    if request.similarity_threshold is not None:
        max_distance = 1.0 - request.similarity_threshold
        stmt = stmt.where(distance <= max_distance)

    stmt = stmt.order_by(distance.asc()).limit(candidate_limit)

    ts_query = func.plainto_tsquery("simple", request.query)
    fts_stmt = (
        select(Chunk)
        .where(Chunk.search_vector.op("@@")(ts_query))
        .order_by(func.ts_rank_cd(Chunk.search_vector, ts_query).desc())
        .limit(candidate_limit)
    )

    semantic_res = await db.execute(stmt)
    semantic_rows = semantic_res.all()

    fts_res = await db.execute(fts_stmt)
    fts_chunks = fts_res.scalars().all()

    rrf_scores: dict[uuid.UUID, float] = {}
    chunks_by_id: dict[uuid.UUID, Chunk] = {}

    for rank, (chunk, _dist) in enumerate(semantic_rows, start=1):
        chunks_by_id[chunk.id] = chunk
        rrf_scores[chunk.id] = rrf_scores.get(chunk.id, 0.0) + 1.0 / (RRF_K + rank)

    for rank, chunk in enumerate(fts_chunks, start=1):
        chunks_by_id[chunk.id] = chunk
        rrf_scores[chunk.id] = rrf_scores.get(chunk.id, 0.0) + 1.0 / (RRF_K + rank)

    sorted_ids = sorted(
        rrf_scores.keys(),
        key=lambda cid: rrf_scores[cid],
        reverse=True,
    )[: request.limit]

    results: list[SearchResultItem] = []
    for cid in sorted_ids:
        chunk = chunks_by_id[cid]
        results.append(
            SearchResultItem(
                chunk_id=chunk.id,
                event_id=chunk.event_id,
                chunk_index=chunk.chunk_index,
                content=chunk.content,
                similarity=float(rrf_scores[cid]),
            )
        )

    response = SearchResponse(
        query = request.query,
        results = results,
    )
    await set_cached_json(cache_key, response.model_dump(mode="json"), ttl_seconds=300)
    return response