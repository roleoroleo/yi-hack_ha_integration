"""Support for output tts to the yi-hack cam."""
from __future__ import annotations

import logging
import subprocess
from typing import Any

import requests
from requests.auth import HTTPBasicAuth

from homeassistant.components import media_source
from homeassistant.components.ffmpeg import DATA_FFMPEG
from homeassistant.components.media_player import (
    BrowseMedia,
    MediaType,
    MediaPlayerDeviceClass,
    MediaPlayerEnqueue,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    async_process_play_media_url
)
from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    STATE_IDLE,
    STATE_PLAYING
)
from .common import get_device_info
from .const import (
    ALLWINNER,
    ALLWINNERV2,
    CONF_BOOST_SPEAKER,
    CONF_HACK_NAME,
    DEFAULT_BRAND,
    HTTP_TIMEOUT,
    MSTAR
)

_LOGGER = logging.getLogger(__name__)

# Upper bound for converting one media file to PCM.
FFMPEG_TIMEOUT = 60

async def async_setup_entry(hass, config_entry, async_add_entities):
    """Set up the Yi Camera media player from a config entry."""
    if (config_entry.data[CONF_HACK_NAME] == MSTAR) or (config_entry.data[CONF_HACK_NAME] == ALLWINNER) or (config_entry.data[CONF_HACK_NAME] == ALLWINNERV2):
        async_add_entities([YiHackMediaPlayer(config_entry)], True)


class YiHackMediaPlayer(MediaPlayerEntity):
    """Define an implementation of a Yi Camera media player."""

    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_supported_features = (
        MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.PLAY_MEDIA
    )

    def __init__(self, config):
        """Initialize the device."""
        self._config_entry = config
        self._device_name = config.data[CONF_NAME]
        self._name = self._device_name + " " + "Media Player"
        self._unique_id = self._device_name + "_mpca"
        self._mac = config.data[CONF_MAC]
        self._host = config.data[CONF_HOST]
        self._port = config.data[CONF_PORT]
        self._user = config.data[CONF_USERNAME]
        self._password = config.data[CONF_PASSWORD]
        self._hack_name = config.data[CONF_HACK_NAME]
        # Only read and written in the event loop, so check-and-set is atomic.
        self._playing = False
        try:
            self._boost_speaker = config.data[CONF_BOOST_SPEAKER]
        except KeyError:
            self._boost_speaker = "auto"

    @property
    def brand(self):
        """Camera brand."""
        return DEFAULT_BRAND

    @property
    def name(self):
        """Return the name of the device."""
        return self._name

    @property
    def unique_id(self) -> str:
        """Return the unique ID of the device."""
        return self._unique_id

    @property
    def state(self):
        """Return the state of the device."""
        if self._playing:
            return STATE_PLAYING
        return STATE_IDLE

    @property
    def device_info(self):
        """Return device specific attributes."""
        return get_device_info(self._config_entry)

    @property
    def is_volume_muted(self):
        """Boolean if volume is currently muted."""
        return False

    async def async_play_media(
        self,
        media_type: str,
        media_id: str,
        enqueue: MediaPlayerEnqueue | None = None,
        announce: bool | None = None, **kwargs: Any
    ) -> None:
        """Send the play_media command to the media player."""
        if media_source.is_media_source_id(media_id):
            media_type = MediaType.MUSIC
            play_item = await media_source.async_resolve_media(self.hass, media_id)
            media_id = async_process_play_media_url(self.hass, play_item.url)

        if media_type != MediaType.MUSIC:
            _LOGGER.error(
                "Invalid media type %s. Only %s is supported",
                media_type,
                MediaType.MUSIC,
            )
            return

        if self._playing:
            _LOGGER.error("Failed to send speaker command, device %s is busy", self._host)
            return

        ffmpeg_binary = self.hass.data[DATA_FFMPEG].binary
        self._playing = True
        self.async_write_ha_state()
        try:
            data = await self.hass.async_add_executor_job(
                self._convert_to_pcm, ffmpeg_binary, media_id
            )
            if data:
                await self.hass.async_add_executor_job(self._send_to_speaker, data)
            else:
                _LOGGER.error(
                    "Failed to send data to speaker %s, no data available", self._host
                )
        finally:
            self._playing = False
            self.async_write_ha_state()

    def _convert_to_pcm(self, ffmpeg_binary: str, media_id: str) -> bytes | None:
        """Convert a media URL to the raw PCM format the camera speaker expects."""
        cmd = [
            ffmpeg_binary, "-i", media_id, "-f", "s16le", "-acodec", "pcm_s16le",
            "-ar", "16000", "-ac", "1", "-",
        ]
        try:
            return subprocess.run(
                cmd,
                check=False,
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=FFMPEG_TIMEOUT,
            ).stdout
        except subprocess.TimeoutExpired:
            _LOGGER.error(
                "ffmpeg took more than %s s to convert media for %s",
                FFMPEG_TIMEOUT,
                self._host,
            )
        except OSError as error:
            _LOGGER.error("Unable to run ffmpeg for %s: %s", self._host, error)
        return None

    def _send_to_speaker(self, data: bytes) -> None:
        """Send raw PCM audio to the camera speaker."""
        auth = None
        if self._user or self._password:
            auth = HTTPBasicAuth(self._user, self._password)

        url_speaker = "http://" + self._host + ":" + str(self._port) + "/cgi-bin/speaker.sh"
        if self._boost_speaker == "auto":
            if self._hack_name == MSTAR:
                url_speaker += "?vol=4"
            elif self._hack_name == ALLWINNERV2:
                url_speaker += "?vol=3"
        elif self._boost_speaker != "disabled":
            url_speaker += "?vol=" + str(self._boost_speaker[-1])

        try:
            response = requests.post(
                url_speaker,
                data=data,
                timeout=HTTP_TIMEOUT,
                headers={"Content-Type": "application/octet-stream"},
                auth=auth,
            )
        except requests.exceptions.RequestException as error:
            _LOGGER.error(
                "Failed to send speaker command to device %s: error %s", self._host, error
            )
            return
        if response.status_code >= 300:
            _LOGGER.error(
                "Failed to send speaker command to device %s: HTTP %s",
                self._host,
                response.status_code,
            )

    async def async_browse_media(
        self,
        media_content_type: str | None = None,
        media_content_id: str | None = None
    ) -> BrowseMedia:
        """Implement the websocket media browsing helper."""
        return await media_source.async_browse_media(
            self.hass,
            media_content_id,
            content_filter=lambda item: item.media_content_type.startswith("audio/"),
        )
