"""
How many times each thing can be done. It counts in Redis, which every instance shares,
in one operation, so that simultaneous requests don't pass together. Without Redis each
instance counts on its own, which is still better than nothing.
"""

import time
from hashlib import sha256
from ipaddress import ip_address, ip_network

from fastapi import Request
from loguru import logger
from redis.asyncio import Redis
from redis.exceptions import RedisError

from src.config.env import Config
from src.exceptions.errors import TooMany

MINUTE, HOUR, DAY = 60, 3600, 86400

LIMITS: dict[str, tuple[int, int]] = {
    # From one address. Generous, as a whole company can share one
    "address": (600, MINUTE),
    "account": (300, MINUTE),
    "wrong-key": (60, MINUTE),
    "change": (120, MINUTE),
    "login": (10, 15 * MINUTE),
    "login-address": (100, 15 * MINUTE),
    # Pages that ask what a device has to sign
    "passkey": (200, 15 * MINUTE),
    "register": (20, HOUR),
    "emails": (20, HOUR),
    "links": (60, HOUR),
    "invite": (30, DAY),
    "company": (5, DAY),
    # Apps that want to connect, before anyone says yes
    "oauth-register": (20, HOUR),
    "mcp": (240, MINUTE),
    "mcp-day": (2000, DAY),
    "ai": (Config.AI_DAILY_LIMIT, DAY),
}

_COUNT = """
local used = redis.call('INCR', KEYS[1])
if used == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return {used, redis.call('TTL', KEYS[1])}
"""

_redis = (
    Redis.from_url(Config.REDIS_URL, socket_timeout=2, socket_connect_timeout=2)
    if Config.REDIS_URL
    else None
)
_memory: dict[str, tuple[float, int]] = {}
MAX_IN_MEMORY = 10_000


async def consume(limit: str, key: object, times: int | None = None) -> int:
    """Counts one use, and refuses it when there were too many. Says how many."""
    usual, seconds = LIMITS[limit]
    allowed = usual * Config.LIMITS_MULTIPLIER if times is None else times
    used, wait = await _count(_name(limit, key), seconds)
    if used > allowed:
        raise TooMany(max(wait, 1), "AI_LIMIT" if limit == "ai" else None)
    return used


async def give_back(limit: str, key: object) -> None:
    """One use that didn't happen."""
    name = _name(limit, key)
    if _redis:
        try:
            await _redis.decr(name)
        except (RedisError, OSError) as error:
            logger.error(f"Redis failed: {type(error).__name__}")
    elif name in _memory:
        ends_at, used = _memory[name]
        _memory[name] = (ends_at, used - 1)


def _name(limit: str, key: object) -> str:
    # Other services share this Redis, and nobody has to read emails or addresses in it
    return f"gestao:{limit}:{sha256(str(key).encode()).hexdigest()[:32]}"


async def _count(key: str, seconds: int) -> tuple[int, int]:
    if _redis:
        try:
            # It is the script of Redis above, not Python
            return tuple(await _redis.eval(_COUNT, 1, key, seconds))  # type: ignore
        except (RedisError, OSError) as error:
            logger.error(f"Redis failed: {type(error).__name__}")
    now = time.monotonic()
    ends_at, used = _memory.get(key, (0.0, 0))
    if now >= ends_at:
        if len(_memory) >= MAX_IN_MEMORY:
            _memory.clear()
        ends_at, used = now + seconds, 0
    _memory[key] = (ends_at, used + 1)
    return used + 1, int(ends_at - now)


async def redis_works() -> bool:
    if not _redis:
        return True
    try:
        return bool(await _redis.ping())
    except (RedisError, OSError):
        return False


def address_of(request: Request) -> str:
    header = Config.CLIENT_ADDRESS_HEADER
    address = (request.headers.get(header) if header else None) or (
        request.client.host if request.client else "unknown"
    )
    try:
        known = ip_address(address)
    except ValueError:
        return "unknown"
    # One connection usually owns a whole /64 of IPv6
    if known.version == 6 and not known.ipv4_mapped:
        return str(ip_network(f"{known}/64", strict=False).network_address)
    return str(known)
