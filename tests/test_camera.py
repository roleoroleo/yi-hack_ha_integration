"""Tests for the yi-hack camera entity."""

from unittest.mock import AsyncMock, Mock, patch

from homeassistant.components.camera import Camera

from custom_components.yi_hack.camera import YiHackCamera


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
