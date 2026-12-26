"""What can be sent to the AI, and who chooses it."""

import json

import pytest

from src.services import limits
from tests.e2e.test_ai import SERVICE, capture
from tests.unit.test_sound import wav


@pytest.fixture(autouse=True)
def forget(world):
    world.turn_on("ai-capture")
    limits._known = None
    yield
    limits._known = None


async def test_the_platform_chooses_the_limits(world, office, client_of):
    usual = {"short_audio": 15, "longest_audio": 60, "photo_mb": 2, "files": 4}
    usual["mcp_daily"] = 2000
    assert (await office.staff.get("/me")).json()["limits"] == usual
    general = client_of(world.add("Geral", id=1))
    assert (await general.get("/admin/limits")).json() == usual
    new = {"short_audio": 5, "longest_audio": 10, "photo_mb": 0.5, "files": 1}
    new["mcp_daily"] = 50
    assert (await office.admin.put("/admin/limits", json=new)).status_code in (403, 404)
    for wrong in ({"longest_audio": 10}, {"files": 9}, {"photo_mb": 100}, {"x": 1}):
        refused = await general.put("/admin/limits", json=wrong)
        assert refused.status_code == 422
    assert (await general.put("/admin/limits", json=new)).json() == new
    try:
        assert (await office.staff.get("/me")).json()["limits"] == new
        photo = ("a.png", b"\x89PNG\r\n\x1a\n" + b"0" * 600_000, "image/png")
        refused = await capture(office.staff, office, files=(photo,))
        assert refused.json()["error"]["code"] == "TOO_LARGE"
        small = ("a.wav", wav(1), "audio/wav")
        refused = await capture(office.staff, office, files=(small, small))
        assert refused.json()["error"]["code"] == "TOO_LARGE"
        assert not world.asked
        world.will_say({"records": [SERVICE]})
        long = ("a.wav", wav(30), "audio/wav")
        assert (await capture(office.staff, office, files=(long,))).status_code == 200
        # Only the first 10 seconds arrived there
        assert len(json.dumps(world.asked[0])) < 10 * 16_000 * 4 / 3 + 40_000
    finally:
        await general.put("/admin/limits", json=usual)
