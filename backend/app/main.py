"""FastAPI app: AG-UI agent endpoint + REST (ARCHITECTURE.md §1, §3). Run: uvicorn app.main:app --port 8200"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import agui, auth, learning, rest, threads, voice
from app.config import get_settings

logging.basicConfig(level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("mdm_copilot")


def _warm() -> None:
    """Open Qdrant/Neo4j/Postgres connections and load the reranker before the first question."""
    from app.rag import embed, rerank
    from app.rag.retrieve import retrieve
    try:
        embed.warm()
    except Exception as e:
        log.warning("warm-up embeddings failed: %s", e)
    try:
        retrieve("warm up approval matrix", expand=True)
    except Exception as e:
        log.warning("warm-up retrieval failed: %s", e)
    rerank.load()
    log.info("warm: reranker %s", rerank.status())


async def _warm_llm() -> None:
    from app.llm import azure
    try:
        await azure.warm()
    except Exception as e:
        log.warning("warm-up chat model failed: %s", azure.describe_error(e))


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.auth import ensure_accounts
    from app.db.pg import migrate
    migrate()
    log.info("accounts: %s", ensure_accounts())
    asyncio.get_running_loop().run_in_executor(None, _warm)
    warm_llm = asyncio.create_task(_warm_llm())      # on this loop: the async client belongs to it
    yield
    warm_llm.cancel()


app = FastAPI(title="MDM Copilot", lifespan=lifespan)
app.include_router(agui.router)
app.include_router(auth.router)
app.include_router(rest.router)
app.include_router(threads.router)
app.include_router(voice.router)
app.include_router(learning.router)
