"""Entrypoint FastAPI cho Hệ thống phân loại bưu kiện thông minh."""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import esp32_client, router
from app.core.config import settings
from app.db.database import init_db


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    await asyncio.to_thread(esp32_client.connect)
    shutdown = asyncio.Event()

    async def maintain_serial():
        while not shutdown.is_set():
            await asyncio.to_thread(esp32_client.service)
            try:
                await asyncio.wait_for(shutdown.wait(), timeout=1)
            except TimeoutError:
                pass

    async def persist_results():
        while not shutdown.is_set():
            await asyncio.to_thread(esp32_client.save_run_results)
            try:
                await asyncio.wait_for(shutdown.wait(), timeout=0.25)
            except TimeoutError:
                pass

    serial_task = asyncio.create_task(maintain_serial())
    persist_task = asyncio.create_task(persist_results())
    try:
        yield
    finally:
        shutdown.set()
        await asyncio.gather(serial_task, persist_task)
        await asyncio.to_thread(esp32_client.disconnect)
        await asyncio.to_thread(esp32_client.save_run_results)


app = FastAPI(title=settings.app_name, debug=settings.debug, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)
