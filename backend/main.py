import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from alembic.script import ScriptDirectory
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from . import web_account, web_admin, web_developer, web_fate, web_groups, web_hunt, web_image, web_push, web_quest
from .config import Settings
from .database import make_engine
from .gallery_publish import gallery_lifespan
from .traffic import TrafficMiddleware
from .web_metrics import WebMetrics

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    logging.basicConfig(level=logging.INFO)
    for name in ("httpx", "httpx2", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    app.state.schema_head = ScriptDirectory(str(Path(__file__).with_name("migrations"))).get_current_head()
    engine = make_engine(Settings(), web=True)
    app.state.engine = engine
    try:
        async with web_hunt.hunt_lifespan(app), web_groups.qq_lifespan(app), gallery_lifespan(app):
            logger.info("API started")
            yield
    finally:
        engine.dispose()
        logger.info("API stopped")


app = FastAPI(lifespan=lifespan)
app.add_middleware(TrafficMiddleware)
app.add_middleware(WebMetrics)
for module in (web_account, web_admin, web_developer, web_fate, web_groups, web_hunt, web_image, web_push, web_quest):
    app.include_router(module.router, prefix="/api")


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Extra keys and nested mapping locations can contain user-supplied text.
    detail = [
        {
            "type": error["type"],
            "loc": error["loc"][:1 if error["type"] == "extra_forbidden" else 2],
            "msg": "Invalid request data",
        }
        for error in exc.errors()
    ]
    return JSONResponse({"detail": detail}, status_code=422, headers={"Cache-Control": "no-store"})


@app.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready")
def ready(request: Request) -> dict[str, str]:
    try:
        with request.app.state.engine.connect() as connection:
            connection.exec_driver_sql("SET LOCAL statement_timeout = '2s'")
            revision = connection.exec_driver_sql("SELECT version_num FROM alembic_version LIMIT 2").scalar_one()
            if revision != request.app.state.schema_head:
                raise HTTPException(status_code=503, detail="Database schema not ready")
    except SQLAlchemyError as exc:
        logger.warning("Database unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Database unavailable") from None
    return {"status": "ok"}
