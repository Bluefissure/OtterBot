import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from . import web_account, web_developer, web_hunt, web_image, web_quest, web_tata
from .config import Settings
from .database import make_engine

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    logging.basicConfig(level=logging.INFO)
    engine = make_engine(Settings())
    app.state.engine = engine
    try:
        logger.info("API started")
        yield
    finally:
        engine.dispose()
        logger.info("API stopped")


app = FastAPI(lifespan=lifespan)
for module in (web_account, web_developer, web_hunt, web_image, web_quest, web_tata):
    app.include_router(module.router, prefix="/api")


@app.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready")
def ready(request: Request) -> dict[str, str]:
    try:
        with request.app.state.engine.connect() as connection:
            connection.exec_driver_sql("SET LOCAL statement_timeout = '2s'")
            connection.exec_driver_sql("SELECT 1")
    except SQLAlchemyError as exc:
        logger.warning("Database unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Database unavailable") from None
    return {"status": "ok"}
