"""How long an audio is, and only the part of it that is allowed."""

import io
import struct
from dataclasses import replace

from tinytag import TinyTag, TinyTagException

from src.ai.models import File
from src.exceptions.errors import ApiError

MOST_BYTES_A_SECOND = 40_000
"""Of a compressed one. A header can say that it is shorter than it is"""


def _bad() -> ApiError:
    return ApiError("This audio can't be read.", code="BAD_FILE", status=415)


def within(files: list[File], longest: int) -> list[File]:
    """Together they last at most `longest` seconds. A WAV, which is what the app sends,
    is cut there. The others can't be cut without decoding them, and are refused when
    they are longer, or when nobody can tell."""
    left = float(longest)
    kept = []
    for file in files:
        if not file.mime.startswith("audio/"):
            kept.append(file)
            continue
        if left <= 0:
            continue
        one = _wav(file, left) if file.mime == "audio/wav" else _other(file)
        # The last second isn't counted, as in the clock of who is recording
        seconds = one.seconds or 0
        if seconds >= left + 1:
            raise ApiError("This audio is too long.", code="AUDIO_TOO_LONG", status=413)
        left -= seconds
        kept.append(one)
    return kept


def seconds_of(files: list[File]) -> float:
    return sum(file.seconds or 0 for file in files)


def _wav(file: File, longest: float) -> File:
    form, sound = b"", None
    at = 12
    while at + 8 <= len(file.data):
        name, size = struct.unpack_from("<4sI", file.data, at)
        part = file.data[at + 8 : at + 8 + size]
        if name == b"fmt ":
            form = part
        elif name == b"data":
            sound = part
            break
        at += 8 + size + size % 2
    if len(form) < 16 or not sound:
        raise _bad()
    kind, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", form)
    if (
        kind != 1
        or channels not in (1, 2)
        or not 8000 <= rate <= 48_000
        or bits not in (8, 16, 24, 32)
    ):
        raise _bad()
    block = channels * bits // 8
    sound = sound[: int(longest * rate) * block]
    # Written again, so that the header says what is there
    head = struct.pack(
        "<4sI8sIHHIIHH4sI",
        *(b"RIFF", 36 + len(sound), b"WAVEfmt ", 16, 1, channels, rate),
        *(rate * block, block, bits, b"data", len(sound)),
    )
    return replace(file, data=head + sound, seconds=len(sound) / (rate * block))


def _other(file: File) -> File:
    try:
        said = TinyTag.get(file_obj=io.BytesIO(file.data), tags=False).duration
    except (TinyTagException, ValueError, KeyError, IndexError, struct.error):
        said = None
    if not said:
        raise _bad()
    return replace(file, seconds=max(said, len(file.data) / MOST_BYTES_A_SECOND))
