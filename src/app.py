import logging
import sys

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from starlette.exceptions import HTTPException
from starlette.routing import Route

from src.config.env import Config
from src.entrypoints import (
    admin,
    ai,
    auth,
    business,
    companies,
    credits,
    history,
    monitoring,
    passkeys,
    plans,
    support,
)
from src.exceptions import errors
from src.mcp_server.server import PATHS, McpApp
from src.middleware.protection import Protection

logger.remove()
# The library of MCP turns on the ones of every request that leaves
logging.getLogger("httpx").setLevel(logging.WARNING)
# `diagnose` would write the values of the variables, which can be of people
logger.add(sys.stderr, level=Config.LOG_LEVEL, diagnose=False, backtrace=False)


def get_app() -> FastAPI:
    app = FastAPI(
        title="ARTA Gestão",
        version=Config.VERSION,
        openapi_url="/openapi.json" if Config.ENABLE_DOCS else None,
    )
    app.add_middleware(Protection)
    # Around everything, so that the app can read the refusals too
    app.add_middleware(
        CORSMiddleware,
        allow_origins=Config.ALLOWED_ORIGINS,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Accept-Language"],
        expose_headers=["Retry-After"],
        max_age=7200,
    )
    app.add_exception_handler(errors.ApiError, errors.on_api_error)
    app.add_exception_handler(RequestValidationError, errors.on_wrong_input)
    app.add_exception_handler(HTTPException, errors.on_http_error)
    routes = (
        monitoring,
        auth,
        passkeys,
        companies,
        business,
        history,
        ai,
        credits,
        plans,
        support,
        admin,
    )
    for part in routes:
        app.include_router(part.router)
    mcp = McpApp()
    app.router.routes.extend(Route(path, endpoint=mcp) for path in PATHS)

    for name in ("SSO_API_KEY", "FLAGS_API_KEY", "REDIS_URL"):
        if not getattr(Config, name):
            logger.warning(f"{name} is missing")
    return app
