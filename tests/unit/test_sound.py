import io
import wave

import pytest

from src.ai.models import File
from src.ai.sound import seconds_of, within
from src.exceptions.errors import ApiError


def wav(seconds: float, rate: int = 8000) -> bytes:
    made = io.BytesIO()
    with wave.open(made, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(b"\1\0" * int(seconds * rate))
    return made.getvalue()


def test_what_passes_the_limit_is_cut():
    [cut] = within([File("audio/wav", wav(90))], 60)
    with wave.open(io.BytesIO(cut.data)) as file:
        assert file.getnframes() == 60 * 8000
    assert cut.seconds == 60
    # Together, and not one by one. A photo has no time
    photo = File("image/png", b"x")
    many = [File("audio/wav", wav(25)), photo, *[File("audio/wav", wav(25))] * 3]
    kept = within(many, 60)
    assert [one.seconds for one in kept] == [25, None, 25, 10]
    assert seconds_of(kept) == 60


def test_the_ones_that_cannot_be_cut():
    # Each frame has 26 ms
    mp3 = File("audio/mpeg", (b"\xff\xfb\x90\x00" + b"\0" * 413) * 1000)
    [kept] = within([mp3], 60)
    assert kept.data == mp3.data and 25 < seconds_of([kept]) < 27
    unknown = File("audio/ogg", b"OggS" + b"0" * 60)
    for file, code in ((mp3, "AUDIO_TOO_LONG"), (unknown, "BAD_FILE")):
        with pytest.raises(ApiError) as refused:
            within([file], 10)
        assert refused.value.code == code


@pytest.mark.parametrize(
    "data",
    [
        b"RIFF1234WAVE",
        b"RIFF1234WAVEfmt \x02\0\0\0ab",
        wav(1)[:44],
        wav(1).replace((8000).to_bytes(4, "little"), b"\xff\xff\xff\xff", 1),
        wav(1)[:20] + b"\x55\0" + wav(1)[22:],
    ],
)
def test_a_wrong_header_is_refused(data):
    with pytest.raises(ApiError):
        within([File("audio/wav", data)], 60)
