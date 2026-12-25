import pytest

from src.exceptions.errors import TooMany
from src.utils import rate_limits


async def test_counts_each_one_apart_without_keeping_who_it_is():
    for _ in range(2):
        await rate_limits.consume("login", "10.0.0.1:ana@example.com", times=2)
    with pytest.raises(TooMany):
        await rate_limits.consume("login", "10.0.0.1:ana@example.com", times=2)
    await rate_limits.consume("login", "10.0.0.1:bia@example.com", times=2)
    keys = [key for key in rate_limits._memory if key.startswith("gestao:login:")]
    assert len(keys) >= 2
    assert not any("example" in key or "10.0.0.1" in key for key in keys)
