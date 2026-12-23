from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .agent import run_tick
from .config import settings
from .db import db_session, get_runtime_config
from .routes import router
from .seeder import seed_if_empty

logger = logging.getLogger("followup_agent")


async def _scheduler_loop() -> None:
    last_run_at = 0.0
    while True:
        await asyncio.sleep(1.0)
        try:
            with db_session() as conn:
                runtime = get_runtime_config(conn)
            if not runtime["agent_running"]:
                continue
            now_mono = time.monotonic()
            if now_mono - last_run_at < runtime["poll_interval_seconds"]:
                continue
            last_run_at = now_mono
            await asyncio.to_thread(run_tick)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Background scheduler tick failed")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    seed_if_empty()
    task = asyncio.create_task(_scheduler_loop())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="Follow-Up Agent API", version="0.4.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)
