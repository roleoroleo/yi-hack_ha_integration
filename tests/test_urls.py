"""Camera URLs are built by build_camera_url, IPv6 literals included."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from homeassistant.const import CONF_HOST, CONF_PORT

from custom_components.yi_hack import button, camera, media_player
from custom_components.yi_hack.const import MSTAR

IPV6_ENTRY = SimpleNamespace(data={CONF_HOST: "fd00::51", CONF_PORT: 8080})


def _with_entry(cls):
    """Build an entity without running its constructor."""
    entity = cls.__new__(cls)
    entity._config_entry = IPV6_ENTRY
    entity._host = "fd00::51"
    entity._user = ""
    entity._password = ""
    entity._username = ""
    entity._name = "yi_hack_c01c9f"
    return entity


def test_restart_button_url() -> None:
    """The restart button brackets an IPv6 host."""
    entity = _with_entry(button.YiHackRestartButton)

    with patch.object(button.requests, "get", return_value=Mock(status_code=200)) as get:
        entity.press()

    assert get.call_args.args[0] == "http://[fd00::51]:8080/cgi-bin/reboot.sh"


def test_camera_ptz_url() -> None:
    """PTZ commands bracket an IPv6 host and encode the query."""
    entity = _with_entry(camera.YiHackCamera)

    with patch.object(camera.requests, "get", return_value=Mock(status_code=200)) as get:
        entity._perform_ptz("left", "0.3")

    assert (
        get.call_args.args[0]
        == "http://[fd00::51]:8080/cgi-bin/ptz.sh?dir=left&time=0.3"
    )


def test_camera_speak_url() -> None:
    """Speak commands keep the language and volume parameters."""
    entity = _with_entry(camera.YiHackCamera)
    entity._boost_speaker = "auto"
    entity._hack_name = MSTAR

    with patch.object(
        camera.requests,
        "post",
        return_value=Mock(status_code=200, json=lambda: {"error": "false"}),
    ) as post:
        entity._perform_speak("it-IT", "Ciao")

    assert (
        post.call_args.args[0]
        == "http://[fd00::51]:8080/cgi-bin/speak.sh?lang=it-IT&vol=4"
    )


def test_media_player_speaker_url() -> None:
    """The speaker endpoint brackets an IPv6 host and keeps the volume."""
    entity = _with_entry(media_player.YiHackMediaPlayer)
    entity._boost_speaker = "x 3"
    entity._hack_name = MSTAR

    with patch.object(
        media_player.requests, "post", return_value=Mock(status_code=200)
    ) as post:
        entity._send_to_speaker(b"pcm")

    assert post.call_args.args[0] == "http://[fd00::51]:8080/cgi-bin/speaker.sh?vol=3"
