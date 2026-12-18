"""Tests for the yi-hack media player."""

import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from homeassistant.components.ffmpeg import DATA_FFMPEG
from homeassistant.components.media_player import MediaType
from homeassistant.const import STATE_IDLE, STATE_PLAYING

from custom_components.yi_hack import media_player
from custom_components.yi_hack.media_player import FFMPEG_TIMEOUT, YiHackMediaPlayer

MEDIA_URL = "http://homeassistant.local:8123/api/tts_proxy/hello.mp3"


def _player() -> YiHackMediaPlayer:
    """Build a media player without a running Home Assistant."""
    player = YiHackMediaPlayer.__new__(YiHackMediaPlayer)
    player._host = "192.168.1.51"
    player._playing = False

    async def run_job(func, *args):
        return func(*args)

    player.hass = SimpleNamespace(
        data={DATA_FFMPEG: SimpleNamespace(binary="/opt/ffmpeg/bin/ffmpeg")},
        async_add_executor_job=run_job,
    )
    player.async_write_ha_state = Mock(
        side_effect=lambda: player.written_states.append(player.state)
    )
    player.written_states = []
    return player


async def _play(player: YiHackMediaPlayer) -> None:
    with patch.object(
        media_player.media_source, "is_media_source_id", return_value=False
    ):
        await player.async_play_media(MediaType.MUSIC, MEDIA_URL)


async def test_play_reports_playing_then_idle() -> None:
    """The state is written as playing during playback and idle afterwards."""
    player = _player()
    player._convert_to_pcm = Mock(return_value=b"pcm")
    player._send_to_speaker = Mock()

    await _play(player)

    player._convert_to_pcm.assert_called_once_with("/opt/ffmpeg/bin/ffmpeg", MEDIA_URL)
    player._send_to_speaker.assert_called_once_with(b"pcm")
    assert player.written_states == [STATE_PLAYING, STATE_IDLE]
    assert player.state == STATE_IDLE


async def test_play_failure_does_not_leave_player_busy() -> None:
    """An unexpected error still releases the player."""
    player = _player()
    player._convert_to_pcm = Mock(return_value=b"pcm")
    player._send_to_speaker = Mock(side_effect=RuntimeError("boom"))

    with pytest.raises(RuntimeError):
        await _play(player)

    assert player.state == STATE_IDLE
    player._send_to_speaker = Mock()
    await _play(player)
    player._send_to_speaker.assert_called_once_with(b"pcm")


async def test_play_while_busy_is_rejected() -> None:
    """A second request during playback does not start another conversion."""
    player = _player()
    player._playing = True
    player._convert_to_pcm = Mock()

    await _play(player)

    player._convert_to_pcm.assert_not_called()


def test_convert_to_pcm_times_out() -> None:
    """A stuck ffmpeg is stopped and reported as no data."""
    player = _player()

    with patch.object(
        media_player.subprocess,
        "run",
        side_effect=subprocess.TimeoutExpired("ffmpeg", FFMPEG_TIMEOUT),
    ) as run:
        assert player._convert_to_pcm("/opt/ffmpeg/bin/ffmpeg", MEDIA_URL) is None

    assert run.call_args.args[0][0] == "/opt/ffmpeg/bin/ffmpeg"
    assert run.call_args.kwargs["timeout"] == FFMPEG_TIMEOUT
