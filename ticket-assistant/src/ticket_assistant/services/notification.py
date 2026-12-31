"""알림음 만들기와 재생."""

from __future__ import annotations

import ctypes
import logging
import math
import struct
import sys
import wave
from pathlib import Path

from ticket_assistant.core.events import AlertKind

logger = logging.getLogger(__name__)

_RATE = 22_050
# (주파수, 초). 0은 쉼.
_MELODIES: dict[AlertKind, tuple[tuple[int, float], ...]] = {
    AlertKind.BEFORE_OPEN: ((880, 0.12), (0, 0.06), (1175, 0.18)),
    AlertKind.OPENED: ((1047, 0.12), (1319, 0.12), (1568, 0.12), (2093, 0.30)),
    AlertKind.ACTION: ((988, 0.12), (0, 0.05), (988, 0.12), (0, 0.05), (1319, 0.2)),
    AlertKind.PROBLEM: ((523, 0.18), (0, 0.05), (392, 0.30)),
    AlertKind.AVAILABLE: ((1568, 0.09), (0, 0.04), (1568, 0.09), (0, 0.04), (2093, 0.28)),
}


def write_melody(path: Path, notes: tuple[tuple[int, float], ...], volume: float = 0.5) -> None:
    frames = bytearray()
    for frequency, seconds in notes:
        count = int(_RATE * seconds)
        fade = max(1, int(_RATE * 0.008))
        for i in range(count):
            envelope = min(1.0, i / fade, (count - i) / fade)
            sample = math.sin(2 * math.pi * frequency * i / _RATE) if frequency else 0.0
            frames += struct.pack("<h", int(32767 * volume * envelope * sample))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(_RATE)
        wav.writeframes(bytes(frames))


class SoundPlayer:
    """재생을 기다리지 않고 바로 돌아온다."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def path_for(self, kind: AlertKind) -> Path:
        path = self._folder / f"{kind.value}.wav"
        if not path.exists():
            write_melody(path, _MELODIES[kind])
        return path

    def has_output(self) -> bool:
        """스피커나 이어폰이 있는지. 없어도 재생 요청은 성공하므로 따로 물어야 안다."""
        return sys.platform == "win32" and ctypes.windll.winmm.waveOutGetNumDevs() > 0

    def play(self, kind: AlertKind) -> bool:
        if sys.platform != "win32":
            return False
        import winsound

        try:
            flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            winsound.PlaySound(str(self.path_for(kind)), flags)
        except (OSError, RuntimeError) as error:
            logger.warning("알림음을 재생하지 못했습니다: %s", error)
            return False
        return True
