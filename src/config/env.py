"""Everything that changes between one environment and another."""

import os

from sqlalchemy import URL, AsyncAdaptedQueuePool, NullPool
from sqlalchemy.engine import make_url


def _text(name: str, default: str = "") -> str:
    return os.getenv(name, "").strip() or default


def _list(name: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in _text(name).split(",") if part.strip())


def _is_on(name: str, default: bool = False) -> bool:
    return _text(name, str(default)).lower() == "true"


def _database_url() -> URL:
    """`DATABASE_URL` is what Neon fills in on Vercel. The rest is for Docker."""
    if whole := _text("DATABASE_URL"):
        url = make_url(whole).set(drivername="postgresql+asyncpg")
        # asyncpg has other names for the options of libpq
        needs_tls = url.query.get("sslmode", "disable") != "disable"
        return url.set(query={"ssl": "require"} if needs_tls else {})
    return URL.create(
        "postgresql+asyncpg",
        username=_text("POSTGRES_USER", "postgres"),
        password=_text("POSTGRES_PASSWORD", "postgres"),
        host=_text("POSTGRES_HOST", "localhost"),
        port=int(_text("POSTGRES_PORT", "5432")),
        database=_text("POSTGRES_DATABASE", "gestao"),
    )


class Config:
    ENVIRONMENT = _text("ENVIRONMENT", "DEV")
    VERSION = "0.31.0"

    HOST = _text("APPLICATION_HOST", "127.0.0.1")
    PORT = int(_text("APPLICATION_PORT", "3000"))
    RELOAD = _is_on("RELOAD")
    LOG_LEVEL = _text("LOG_LEVEL", "INFO")
    ENABLE_DOCS = _is_on("ENABLE_DOCS")

    DATABASE_URL = _database_url()
    # False on Vercel, where each instance is short and Neon has its own pool
    POOLING = _is_on("DATABASE_ENABLE_CONNECTION_POOLING", True)
    ENGINE_ARGS: dict = {
        "pool_pre_ping": True,
        **(
            {"poolclass": AsyncAdaptedQueuePool, "pool_size": 5, "max_overflow": 10}
            if POOLING
            else {
                "poolclass": NullPool,
                # The pool of Neon gives the same connection to many, one at a time
                "connect_args": {
                    "statement_cache_size": 0,
                    "prepared_statement_cache_size": 0,
                    "prepared_statement_name_func": lambda: "",
                },
            }
        ),
    }

    REDIS_URL = _text("REDIS_URL")

    # Where this API and its app are, as a browser sees them
    PUBLIC_URL = _text("PUBLIC_URL", "http://localhost:3000").rstrip("/")
    APP_URL = _text("APP_URL", "http://localhost:5173").rstrip("/")
    ALLOWED_ORIGINS = _list("ALLOWED_ORIGINS") or (APP_URL,)
    # The one that the proxy always replaces, such as x-real-ip on Vercel
    CLIENT_ADDRESS_HEADER = _text(
        "CLIENT_ADDRESS_HEADER", "x-real-ip" if os.getenv("VERCEL") else ""
    )
    LIMITS_MULTIPLIER = int(_text("LIMITS_MULTIPLIER", "1"))

    SSO_URL = _text("ARTA_SSO_URL").rstrip("/")
    SSO_API_KEY = _text("ARTA_SSO_API_KEY")
    SSO_BYPASS_SECRET = _text("ARTA_SSO_BYPASS_SECRET")
    FLAGS_URL = _text("ARTA_FLAGS_URL").rstrip("/")
    FLAGS_API_KEY = _text("ARTA_FLAGS_API_KEY")
    FLAGS_BYPASS_SECRET = _text("ARTA_FLAGS_BYPASS_SECRET")
    # How long the answers are remembered. The browser tests don't wait for it
    FLAGS_REMEMBER_SECONDS = int(_text("ARTA_FLAGS_REMEMBER_SECONDS", "15"))
    NOTIFICATIONS_URL = _text("NOTIFICATIONS_URL").rstrip("/")
    NOTIFICATIONS_API_KEY = _text("NOTIFICATIONS_API_KEY")
    NOTIFICATIONS_BYPASS_SECRET = _text("NOTIFICATIONS_BYPASS_SECRET")

    # The credits that companies spend with the AI.
    # Without it there is only AI_DAILY_LIMIT
    CREDITS_URL = _text("ARTA_CREDITS_URL").rstrip("/")
    CREDITS_API_KEY = _text("ARTA_CREDITS_API_KEY")
    CREDITS_BYPASS_SECRET = _text("ARTA_CREDITS_BYPASS_SECRET")
    # The plans of the companies. Without it there are no plans and no limits of them
    BILLING_URL = _text("ARTA_BILLING_URL").rstrip("/")
    BILLING_API_KEY = _text("ARTA_BILLING_API_KEY")
    BILLING_BYPASS_SECRET = _text("ARTA_BILLING_BYPASS_SECRET")
    # The tickets of support (ARTA.Support). Without it nobody can ask for help here.
    # `SUPPORT_URL` is something else: where people can support the project
    SUPPORT_API_URL = _text("ARTA_SUPPORT_URL").rstrip("/")
    SUPPORT_API_KEY = _text("ARTA_SUPPORT_API_KEY")
    SUPPORT_BYPASS_SECRET = _text("ARTA_SUPPORT_BYPASS_SECRET")
    # Who people write to for more credits, and where they can support the project
    OWNER_CONTACT = _text("OWNER_CONTACT")
    OWNER_EMAIL = _text("OWNER_EMAIL")
    SUPPORT_URL = _text("SUPPORT_URL")

    # Ids of the SSO accounts that take care of the whole platform
    ADMIN_USER_IDS = _list("ADMIN_USER_IDS")
    # SHA-256 of the keys of ARTA.Backoffice.API. Never the keys
    ADMIN_KEYS_SHA256 = _list("ADMIN_KEYS_SHA256")

    # "gateway" is Vercel AI Gateway. "gemini" goes straight to Google, and to Vertex AI
    # with the settings of its library (GOOGLE_GENAI_USE_VERTEXAI, GOOGLE_CLOUD_PROJECT)
    AI_PROVIDER = _text("AI_PROVIDER", "gateway")
    AI_GATEWAY_URL = _text("AI_GATEWAY_URL", "https://ai-gateway.vercel.sh/v1")
    # On Vercel this can be empty: each request brings a token of the project
    AI_GATEWAY_API_KEY = _text("AI_GATEWAY_API_KEY")
    GEMINI_API_KEY = _text("GEMINI_API_KEY")
    AI_MODEL = _text("AI_MODEL", "google/gemini-3.8-flash")
    # Used when the first one is overloaded or down
    AI_FALLBACK_MODEL = _text("AI_FALLBACK_MODEL", "google/gemini-3.7-flash")
    # Dollars for each million tokens, for when the provider doesn't say the cost
    AI_INPUT_PRICE = float(_text("AI_INPUT_PRICE", "0.75"))
    AI_OUTPUT_PRICE = float(_text("AI_OUTPUT_PRICE", "3.75"))
    # The most that a model writes in one answer, with what it thinks. Without it, one
    # that repeats itself goes on until the time ends, and all of it is paid
    AI_MAX_OUTPUT_TOKENS = int(_text("AI_MAX_OUTPUT_TOKENS", "12000"))
    AI_TIMEOUT_SECONDS = float(_text("AI_TIMEOUT_SECONDS", "75"))
    # Of each company, when there is no ARTA.Credits
    AI_DAILY_LIMIT = int(_text("AI_DAILY_LIMIT", "60"))
