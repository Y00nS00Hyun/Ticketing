"""알림음 만들기와 재생 요청. 시험하는 동안 소리는 나지 않는다."""

import array
import logging
import sys
import wave

import pytest

from ticket_assistant.core.events import AlertKind
from ticket_assistant.services.notification import SoundPlayer

on_windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows에서만 소리를 낸다")


@pytest.mark.parametrize("kind", AlertKind)
def test_every_alert_has_a_clean_audible_sound(tmp_path, kind):
    path = SoundPlayer(tmp_path / "알림음").path_for(kind)
    with wave.open(str(path)) as sound:
        assert (sound.getnchannels(), sound.getsampwidth()) == (1, 2)
        seconds = sound.getnframes() / sound.getframerate()
        samples = array.array("h", sound.readframes(sound.getnframes()))
    assert 0.2 < seconds < 1.5
    assert 10_000 < max(samples) < 32_767, "들릴 만큼 크고, 넘쳐서 깨지지 않아야 한다"
    assert max(abs(samples[0]), abs(samples[-1])) < 500, "'딱' 소리 없이 시작하고 끝나야 한다"


def test_alerts_can_be_told_apart_by_ear(tmp_path):
    player = SoundPlayer(tmp_path)
    assert len({player.path_for(kind).read_bytes() for kind in AlertKind}) == len(AlertKind)


@on_windows
def test_playing_returns_at_once(tmp_path, monkeypatch):
    import winsound

    asked = []
    monkeypatch.setattr(winsound, "PlaySound", lambda *args: asked.append(args))
    player = SoundPlayer(tmp_path)
    assert player.play(AlertKind.OPENED)
    [(path, flags)] = asked
    assert path == str(player.path_for(AlertKind.OPENED))
    assert flags & winsound.SND_ASYNC


@on_windows
@pytest.mark.parametrize("count", [0, 2])
def test_speakers_are_counted(tmp_path, monkeypatch, count):
    monkeypatch.setattr("ctypes.windll.winmm.waveOutGetNumDevs", lambda: count)
    assert SoundPlayer(tmp_path).has_output() is (count > 0)


@on_windows
def test_failed_playback_does_not_stop_the_app(tmp_path, monkeypatch, caplog):
    import winsound

    def fail(*_):
        raise RuntimeError("Failed to play sound")

    monkeypatch.setattr(winsound, "PlaySound", fail)
    with caplog.at_level(logging.WARNING):
        assert not SoundPlayer(tmp_path).play(AlertKind.PROBLEM)
    assert "알림음을 재생하지 못했습니다" in caplog.text
