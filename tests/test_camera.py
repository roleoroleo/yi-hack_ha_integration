"""Tests for the yi-hack camera entity."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components.camera import Camera, CameraEntityFeature, CameraState

from custom_components.yi_hack import camera as camera_module
from custom_components.yi_hack.camera import (
    YiHackCamera,
    YiHackMqttCamera,
    _stream_url,
    _two_way_audio,
)


async def test_mjpeg_stream_falls_back_when_no_stream_link() -> None:
    """Without a stream link the base MJPEG handler is awaited, not returned."""
    camera = YiHackCamera.__new__(YiHackCamera)
    camera._name = "yi_hack_a2_c01c9f Cam"
    request = Mock()
    fallback_response = Mock()

    with (
        patch.object(YiHackCamera, "stream_source", AsyncMock(return_value=None)),
        patch.object(
            Camera,
            "handle_async_mjpeg_stream",
            AsyncMock(return_value=fallback_response),
        ) as base_handler,
    ):
        response = await camera.handle_async_mjpeg_stream(request)

    base_handler.assert_awaited_once_with(request)
    assert response is fallback_response


def test_stream_url_prefers_high_resolution() -> None:
    """The high-resolution link wins, the low one is the fallback."""
    links = {
        "high_res_stream": "rtsp://192.168.1.51/ch0_0.h264",
        "low_res_stream": "rtsp://192.168.1.51/ch0_1.h264",
    }
    assert _stream_url(links, "", "") == "rtsp://192.168.1.51/ch0_0.h264"
    assert (
        _stream_url({"high_res_stream": "", "low_res_stream": "rtsp://cam/low"}, "", "")
        == "rtsp://cam/low"
    )


def test_stream_url_without_links_returns_none() -> None:
    """Missing or malformed links do not raise."""
    assert _stream_url({}, "user", "pass") is None
    assert _stream_url({"high_res_stream": None}, "user", "pass") is None
    assert _stream_url(["rtsp://cam/high"], "user", "pass") is None


def test_stream_url_encodes_credentials() -> None:
    """Reserved characters in credentials do not break the RTSP URL."""
    assert (
        _stream_url({"high_res_stream": "rtsp://cam:554/ch0_0.h264"}, "us@r", "p:a/s@s%")
        == "rtsp://us%40r:p%3Aa%2Fs%40s%25@cam:554/ch0_0.h264"
    )


def test_two_way_audio_needs_an_explicit_yes() -> None:
    """Firmwares that do not report it keep working as before."""
    assert _two_way_audio({"two_way_audio": "yes"}) is True
    assert _two_way_audio({"two_way_audio": "no"}) is False
    assert _two_way_audio({"high_res_stream": "rtsp://cam/high"}) is False
    assert _two_way_audio(["yes"]) is False


@pytest.mark.parametrize(("reported", "expected"), [("yes", True), (None, False)])
async def test_stream_source_updates_two_way_audio(reported, expected) -> None:
    """The capability follows what the camera answers in links.sh."""
    links = {"high_res_stream": "rtsp://cam/ch0_0.h264"}
    if reported is not None:
        links["two_way_audio"] = reported

    async def run(func, *args):
        return func(*args)

    camera = YiHackCamera.__new__(YiHackCamera)
    camera.hass = Mock(async_add_executor_job=run)
    camera._name = "yi_hack_a2_c01c9f Cam"
    camera._user = ""
    camera._password = ""
    capabilities = Mock()

    with (
        patch.object(camera, "_url", return_value="http://cam/cgi-bin/links.sh"),
        patch.object(
            camera_module.requests,
            "get",
            return_value=Mock(status_code=200, json=lambda: links),
        ),
        patch.object(camera_module, "CameraEntityCapabilities", capabilities),
    ):
        assert await camera.stream_source() == "rtsp://cam/ch0_0.h264"

    capabilities.assert_called_once_with(two_way_audio=expected)
    assert camera._attr_camera_entity_capabilities is capabilities.return_value


async def test_stream_source_without_two_way_audio_in_home_assistant() -> None:
    """Home Assistant before 2026.11 has no capability to set."""
    async def run(func, *args):
        return func(*args)

    camera = YiHackCamera.__new__(YiHackCamera)
    camera.hass = Mock(async_add_executor_job=run)
    camera._name = "yi_hack_a2_c01c9f Cam"
    camera._user = ""
    camera._password = ""
    links = {"high_res_stream": "rtsp://cam/high", "two_way_audio": "yes"}

    with (
        patch.object(camera, "_url", return_value="http://cam/cgi-bin/links.sh"),
        patch.object(
            camera_module.requests,
            "get",
            return_value=Mock(status_code=200, json=lambda: links),
        ),
        patch.object(camera_module, "CameraEntityCapabilities", None),
    ):
        assert await camera.stream_source() == "rtsp://cam/high"


def test_motion_camera_does_not_offer_a_stream() -> None:
    """The MQTT motion camera has still images only, so no STREAM feature."""
    camera = YiHackMqttCamera.__new__(YiHackMqttCamera)

    assert not camera.supported_features & CameraEntityFeature.STREAM
    assert camera.supported_features & CameraEntityFeature.ON_OFF


async def test_camera_turn_off_publishes_and_writes_state() -> None:
    """Turning the camera off is awaited and written at once."""
    camera = YiHackCamera.__new__(YiHackCamera)
    camera.hass = Mock()
    camera._name = "yi_hack_a2_c01c9f Cam"
    camera._mqtt_enabled = True
    camera._mqtt_cmnd_topic = "yicam/cmnd/camera/switch_on"
    camera._state = True
    camera.async_write_ha_state = Mock()

    with patch.object(camera_module.mqtt, "async_publish", AsyncMock()) as publish:
        await camera.async_turn_off()

    publish.assert_awaited_once_with(
        camera.hass, "yicam/cmnd/camera/switch_on", "no", 1, 0
    )
    assert camera.is_on is False
    camera.async_write_ha_state.assert_called_once()


@pytest.mark.parametrize("camera_class", [YiHackCamera, YiHackMqttCamera])
def test_camera_state_comes_from_home_assistant(camera_class) -> None:
    """On/off is reported via is_on; the state keeps Home Assistant's values."""
    assert "state" not in camera_class.__dict__

    camera = camera_class.__new__(camera_class)
    camera._state = False

    assert camera.is_on is False
    assert camera.state == CameraState.IDLE


async def test_camera_handles_bytes_payload() -> None:
    """The camera status topic is subscribed raw, so bytes are decoded."""
    camera = YiHackCamera.__new__(YiHackCamera)
    camera.hass = Mock()
    camera._name = "yi_hack_a2_c01c9f Cam"
    camera._mqtt_stat_topic = "yicam/stat/camera/switch_on"
    camera._state = True
    camera.async_write_ha_state = Mock()

    with patch.object(camera_module.mqtt, "async_subscribe", AsyncMock()) as subscribe:
        await camera.async_added_to_hass()
    message_received = subscribe.call_args.args[2]

    message_received(SimpleNamespace(payload=b"no"))

    assert camera.is_on is False
    camera.async_write_ha_state.assert_called_once()
