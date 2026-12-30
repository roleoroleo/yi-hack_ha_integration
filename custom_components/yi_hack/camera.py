from __future__ import annotations

import asyncio
import logging
from urllib.parse import quote

import requests
from requests.auth import HTTPBasicAuth

import voluptuous as vol
from haffmpeg.camera import CameraMjpeg
from homeassistant.components import mqtt
from homeassistant.components.camera import (Camera, CameraEntityFeature)
from homeassistant.components.ffmpeg import CONF_EXTRA_ARGUMENTS, DATA_FFMPEG
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (CONF_HOST, CONF_MAC, CONF_NAME, CONF_PASSWORD,
                                 CONF_USERNAME)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_platform
from homeassistant.helpers.aiohttp_client import async_aiohttp_proxy_stream
from .common import build_camera_url, get_device_info, payload_text
from .const import (ALLWINNER, ALLWINNERV2, CONF_BOOST_SPEAKER, CONF_HACK_NAME,
                    CONF_MQTT_PREFIX, CONF_PTZ,
                    CONF_TOPIC_MOTION_DETECTION_IMAGE, DEFAULT_BRAND,
                    HTTP_TIMEOUT, LINK_HIGH_RES_STREAM, LINK_LOW_RES_STREAM,
                    MSTAR, SERVICE_MOVE_TO_PRESET, SERVICE_PTZ,
                    SERVICE_REBOOT, SERVICE_SPEAK)

try:
    from homeassistant.components.camera import CameraEntityCapabilities
except ImportError:  # Home Assistant before 2026.11
    CameraEntityCapabilities = None

_LOGGER = logging.getLogger(__name__)

DIR_UP = "up"
DIR_DOWN = "down"
DIR_LEFT = "left"
DIR_RIGHT = "right"
ATTR_MOVEMENT = "movement"
ATTR_TRAVELTIME = "travel_time"
DEFAULT_TRAVELTIME = 0.3

LANG_DE = "de-DE"
LANG_GB = "en-GB"
LANG_US = "en-US"
LANG_ES = "es-ES"
LANG_FR = "fr-FR"
LANG_IT = "it-IT"
ATTR_LANGUAGE = "language"
ATTR_GENDER = "gender"
ATTR_SENTENCE = "sentence"
DEFAULT_LANGUAGE = "en-US"
DEFAULT_SENTENCE = ""

ICON = "mdi:camera"
SNAPSHOT_TIMEOUT = 3
SNAPSHOT_CACHE_TTL = 5
SNAPSHOT_FAILURE_BACKOFF = 15

async def async_setup_entry(hass: HomeAssistant, config: ConfigEntry, async_add_entities):
    """Set up a Yi Camera."""

    platform = entity_platform.current_platform.get()
    platform.async_register_entity_service(
        SERVICE_PTZ,
        {
            vol.Required(ATTR_MOVEMENT): vol.In(
                [
                    DIR_UP,
                    DIR_DOWN,
                    DIR_LEFT,
                    DIR_RIGHT,
                ]
            ),
            vol.Optional(ATTR_TRAVELTIME, default=DEFAULT_TRAVELTIME): vol.Coerce(float),
        },
        "async_perform_ptz",
    )

    platform.async_register_entity_service(
        SERVICE_MOVE_TO_PRESET,
        {
            vol.Required("preset_id"): vol.All(int, vol.Range(min=0, max=14)),
        },
        "async_perform_move_to_preset",
    )

    if (config.data[CONF_HACK_NAME] == MSTAR) or (config.data[CONF_HACK_NAME] == ALLWINNER) or (config.data[CONF_HACK_NAME] == ALLWINNERV2):
        platform.async_register_entity_service(
            SERVICE_SPEAK,
            {
                vol.Required(ATTR_LANGUAGE, default=DEFAULT_LANGUAGE): vol.In(
                    [
                        LANG_DE,
                        LANG_GB,
                        LANG_US,
                        LANG_ES,
                        LANG_FR,
                        LANG_IT,
                    ]
                ),
                vol.Required(ATTR_SENTENCE, default=DEFAULT_SENTENCE): str,
            },
            "async_perform_speak",
        )

    platform.async_register_entity_service(
        SERVICE_REBOOT,
        {},
        "async_perform_reboot",
    )

    async_add_entities(
        [
            YiHackCamera(hass, config),
            YiHackMqttCamera(hass, config)
        ],
        True
    )

def _stream_url(links, user: str, password: str) -> str | None:
    """Return the best RTSP link from links.sh, with URL-encoded credentials."""
    if not isinstance(links, dict):
        return None

    for key in (LINK_HIGH_RES_STREAM, LINK_LOW_RES_STREAM):
        link = links.get(key)
        if isinstance(link, str) and link:
            break
    else:
        return None

    if (user or password) and link.startswith("rtsp://"):
        credentials = f"{quote(user, safe='')}:{quote(password, safe='')}"
        link = f"rtsp://{credentials}@{link[len('rtsp://'):]}"
    return link


def _two_way_audio(links) -> bool:
    """Return whether the stream in links.sh also takes sound (ONVIF backchannel)."""
    return isinstance(links, dict) and links.get("two_way_audio") == "yes"


class YiHackCamera(Camera):
    """Define an implementation of a Yi Camera."""

    def __init__(self, hass, config):
        """Initialize."""
        super().__init__()

        self._config_entry = config
        self._extra_arguments = config.data[CONF_EXTRA_ARGUMENTS]
        self._manager = hass.data[DATA_FFMPEG]
        self._device_name = config.data[CONF_NAME]
        self._name = self._device_name + " " + "Cam"
        self._unique_id = self._device_name + "_caca"
        self._mac = config.data[CONF_MAC]
        self._host = config.data[CONF_HOST]
        self._user = config.data[CONF_USERNAME]
        self._password = config.data[CONF_PASSWORD]
        self._hack_name = config.data[CONF_HACK_NAME]
        self._ptz = config.data[CONF_PTZ]
        self._mqtt_subscription = None
        self._mqtt_enabled = True
        self._mqtt_cmnd_topic = config.data[CONF_MQTT_PREFIX] + "/cmnd/camera/switch_on"
        self._mqtt_stat_topic = config.data[CONF_MQTT_PREFIX] + "/stat/camera/switch_on"
        self._state = True
        self._snapshot_lock = asyncio.Lock()
        self._last_snapshot = None
        self._last_snapshot_at = 0.0
        self._snapshot_backoff_until = 0.0

        # Low-resolution JPEGs are fast enough for dashboard previews. The
        # live RTSP stream remains high resolution.
        self._still_image_url = self._url(
            "cgi-bin/snapshot.sh", {"res": "low", "watermark": "yes"}
        )

        try:
            self._boost_speaker = config.data[CONF_BOOST_SPEAKER]
        except KeyError:
            self._boost_speaker = "auto"

    def _url(self, path: str, query: dict[str, str] | None = None) -> str:
        """Build a camera URL, IPv6 literals included."""
        return build_camera_url(self._config_entry.data, path, query)

    async def async_added_to_hass(self):
        """Subscribe to MQTT events."""

        @callback
        def message_received(msg):
            """Handle new MQTT messages."""
            payload = payload_text(msg.payload)

            if payload in ["yes", "on"]:
                self._state = True
            elif payload in ["no", "off"]:
                self._state = False
            else:  # Payload is not correct for this entity
                _LOGGER.info(
                    "No matching payload found for entity %s with topic: %s. Payload: '%s'",
                    self._name,
                    self._mqtt_stat_topic,
                    payload,
                )
                return

            self.async_write_ha_state()

        try:
            self._mqtt_subscription = await mqtt.async_subscribe(
                self.hass, self._mqtt_stat_topic, message_received, 1, None
            )
        except (HomeAssistantError, KeyError):
            self._mqtt_enabled = False
            _LOGGER.warning(
                "MQTT is not configured; status updates disabled for %s",
                self._name,
            )

    async def async_will_remove_from_hass(self):
        """Unsubscribe from MQTT events."""
        if self._mqtt_subscription:
            self._mqtt_subscription()

    @property
    def supported_features(self) -> CameraEntityFeature:
        """Return supported features."""
        return CameraEntityFeature.STREAM | CameraEntityFeature.ON_OFF

    async def async_turn_off(self):
        """Turn off camera"""
        if not self._mqtt_enabled:
            _LOGGER.warning("MQTT is not configured; command disabled for %s", self._name)
            return
        await mqtt.async_publish(self.hass, self._mqtt_cmnd_topic, "no", 1, 0)
        self._state = False
        self.async_write_ha_state()

    async def async_turn_on(self):
        """Turn on camera"""
        if not self._mqtt_enabled:
            _LOGGER.warning("MQTT is not configured; command disabled for %s", self._name)
            return
        await mqtt.async_publish(self.hass, self._mqtt_cmnd_topic, "yes", 1, 0)
        self._state = True
        self.async_write_ha_state()

    async def stream_source(self) -> str | None:
        """Return the stream source."""
        def fetch_link():
            """Get the available links from the camera."""
            auth = None
            if self._user or self._password:
                auth = HTTPBasicAuth(self._user, self._password)

            try:
                response = requests.get(self._url("cgi-bin/links.sh"),
                                        timeout=HTTP_TIMEOUT, auth=auth)
                if response.status_code >= 300:
                    _LOGGER.error(
                        "Error getting stream link from %s: HTTP %s",
                        self._name,
                        response.status_code,
                    )
                    return None
                links = response.json()
            except (requests.exceptions.RequestException, ValueError) as error:
                _LOGGER.error(
                    "Error getting stream link from %s: %s",
                    self._name,
                    error,
                )
                return None
            return links

        links = await self.hass.async_add_executor_job(fetch_link)
        if links is None:
            return None

        # Home Assistant reads the stream source when the camera is added and
        # each time it is opened, so a change on the camera is noticed here.
        if CameraEntityCapabilities is not None:
            self._attr_camera_entity_capabilities = CameraEntityCapabilities(
                two_way_audio=_two_way_audio(links)
            )

        stream_source = _stream_url(links, self._user, self._password)
        if stream_source is None:
            _LOGGER.error("Camera %s returned no stream link", self._name)
        return stream_source

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a fast preview without opening a second live stream.

        Snapshot requests are serialized, cached briefly, and stopped quickly
        when a camera is offline. A failed preview must not trigger FFmpeg or
        block the dashboard while the live RTSP stream remains available.
        """
        if not self._still_image_url:
            return None

        async with self._snapshot_lock:
            now = asyncio.get_running_loop().time()
            if (
                self._last_snapshot is not None
                and now - self._last_snapshot_at < SNAPSHOT_CACHE_TTL
            ):
                return self._last_snapshot
            if now < self._snapshot_backoff_until:
                return None

            auth = None
            if self._user or self._password:
                auth = HTTPBasicAuth(self._user, self._password)

            def fetch():
                """Read one low-resolution image from the camera."""
                try:
                    response = requests.get(
                        self._still_image_url,
                        timeout=SNAPSHOT_TIMEOUT,
                        auth=auth,
                    )
                    if response.status_code < 300 and response.content:
                        return response.content, None
                    return None, f"HTTP {response.status_code}"
                except requests.exceptions.RequestException as error:
                    return None, str(error)

            image, error = await self.hass.async_add_executor_job(fetch)
            if image:
                self._last_snapshot = image
                self._last_snapshot_at = now
                self._snapshot_backoff_until = 0.0
                return image

            self._snapshot_backoff_until = now + SNAPSHOT_FAILURE_BACKOFF
            _LOGGER.debug("Yi snapshot unavailable for %s: %s", self._name, error)
            return None

    async def handle_async_mjpeg_stream(self, request):
        """Generate an HTTP MJPEG stream from the camera."""
        _LOGGER.debug("Handling mjpeg stream from camera '%s'", self._name)

        stream_source = await self.stream_source()
        if not stream_source:
            return await super().handle_async_mjpeg_stream(request)

        stream = CameraMjpeg(self._manager.binary)
        await stream.open_camera(
            stream_source,
            extra_cmd=self._extra_arguments
        )

        try:
            stream_reader = await stream.get_reader()
            return await async_aiohttp_proxy_stream(
                self.hass,
                request,
                stream_reader,
                self._manager.ffmpeg_stream_content_type,
            )
        finally:
            await stream.close()

    def _perform_ptz(self, movement, travel_time_str):
        auth = None
        if self._user or self._password:
            auth = HTTPBasicAuth(self._user, self._password)

        try:
            response = requests.get(
                self._url("cgi-bin/ptz.sh", {"dir": movement, "time": travel_time_str}),
                timeout=HTTP_TIMEOUT,
                auth=auth,
            )
            if response.status_code >= 300:
                _LOGGER.error("Failed to send ptz command to device %s", self._host)
        except requests.exceptions.RequestException as error:
            _LOGGER.error("Failed to send ptz command to device %s: error %s", self._host, error)

    async def async_perform_ptz(self, movement, travel_time):
        """Perform a PTZ action on the camera."""
        _LOGGER.debug("PTZ action '%s' on %s", movement, self._name)

        if self._ptz == "no":
            _LOGGER.error("PTZ is not available on %s", self._name)
            return

        try:
            travel_time_str = str(travel_time)
        except ValueError:
            travel_time_str = str(DEFAULT_TRAVELTIME)

        await self.hass.async_add_executor_job(self._perform_ptz, movement, travel_time_str)

    def _perform_move_to_preset(self, preset_id):
        auth = None
        if self._user or self._password:
            auth = HTTPBasicAuth(self._user, self._password)

        try:
            response = requests.get(
                self._url(
                    "cgi-bin/preset.sh", {"action": "go_preset", "num": str(preset_id)}
                ),
                timeout=HTTP_TIMEOUT,
                auth=auth,
            )
            if response.status_code >= 300:
                _LOGGER.error(f"Failed to send go to preset command to device {self._host}")
        except requests.exceptions.RequestException as error:
            _LOGGER.error(f"Failed to send go to preset command to device {self._host}: error {error}")

    async def async_perform_move_to_preset(self, preset_id):
        """Aim the camera at the given preset."""
        _LOGGER.debug(f"Move to preset {preset_id} on {self._name}")

        await self.hass.async_add_executor_job(self._perform_move_to_preset, preset_id)

    def _perform_speak(self, language, sentence):
        response = None

        auth = None
        if self._user or self._password:
            auth = HTTPBasicAuth(self._user, self._password)

        try:
            query = {"lang": language}
            if self._boost_speaker == "auto":
                if self._hack_name == MSTAR:
                    query["vol"] = "4"
                elif self._hack_name == ALLWINNERV2:
                    query["vol"] = "3"
            elif self._boost_speaker != "disabled":
                query["vol"] = str(self._boost_speaker[-1])
            url_speak = self._url("cgi-bin/speak.sh", query)

            response = requests.post(url_speak, data=sentence, timeout=HTTP_TIMEOUT, auth=auth)
            if response.status_code >= 300:
                _LOGGER.error("Failed to send speak command to device %s", self._host)
        except requests.exceptions.RequestException as error:
            _LOGGER.error("Failed to send speak command to device %s: error %s", self._host, error)

        if response is not None:
            try:
                if response.json()["error"] == "true":
                    _LOGGER.error("Failed to send speak command to device %s: error %s", self._host, response.json()["description"])
            except KeyError:
                _LOGGER.error("Failed to send speak command to device %s: error unknown", self._host)
        else:
            _LOGGER.error("Failed to send speak command to device %s: error unknown", self._host)

    async def async_perform_speak(self, language, sentence):
        """Perform a SPEAK action on the camera."""
        _LOGGER.debug("SPEAK action on %s", self._name)

        await self.hass.async_add_executor_job(self._perform_speak, language, sentence)

    def _perform_reboot(self):
        auth = None
        if self._user or self._password:
            auth = HTTPBasicAuth(self._user, self._password)

        try:
            response = requests.get(self._url("cgi-bin/reboot.sh"), timeout=HTTP_TIMEOUT, auth=auth)
            if response.status_code >= 300:
                _LOGGER.error(f"Failed to send reboot command to device {self._host}")
        except requests.exceptions.RequestException as error:
            _LOGGER.error(f"Failed to send reboot command to device {self._host}: error {error}")

    async def async_perform_reboot(self):
        """Reboot the camera."""
        _LOGGER.debug(f"Reboot the camera")

        await self.hass.async_add_executor_job(self._perform_reboot)

    @property
    def brand(self):
        """Camera brand."""
        return DEFAULT_BRAND

    @property
    def name(self):
        """Return the name of the camera."""
        return self._name

    @property
    def is_on(self):
        """Determine whether the camera is on."""
        return self._state

    @property
    def unique_id(self):
        """Return a unique ID."""
        return self._unique_id

    @property
    def icon(self):
        """Return the icon to use in the frontend."""
        return ICON

    @property
    def device_info(self):
        """Return device specific attributes."""
        return get_device_info(self._config_entry)

class YiHackMqttCamera(Camera):
    """Representation of a MQTT camera."""

    def __init__(self, hass: HomeAssistant, config):
        """Initialize the MQTT Camera."""
        super().__init__()

        self._config_entry = config
        self._device_name = config.data[CONF_NAME]
        self._name = self._device_name + " " + "Motion Detection Cam"
        self._unique_id = self._device_name + "_camd"
        self._mac = config.data[CONF_MAC]
        self._host = config.data[CONF_HOST]
        self._user = config.data[CONF_USERNAME]
        self._password = config.data[CONF_PASSWORD]
        self._image_topic = config.data[CONF_MQTT_PREFIX] + "/" + config.data[CONF_TOPIC_MOTION_DETECTION_IMAGE]
        self._last_image = None
        self._mqtt_subscription = None
        self._mqtt_image_subscription = None
        self._mqtt_enabled = True
        self._mqtt_cmnd_topic = config.data[CONF_MQTT_PREFIX] + "/cmnd/camera/switch_on"
        self._mqtt_stat_topic = config.data[CONF_MQTT_PREFIX] + "/stat/camera/switch_on"
        self._state = True

    async def async_added_to_hass(self):
        """Subscribe to MQTT events."""

        @callback
        def message_received(msg):
            """Handle new MQTT messages."""
            payload = payload_text(msg.payload)

            if payload in ["yes", "on"]:
                self._state = True
            elif payload in ["no", "off"]:
                self._state = False
            else:  # Payload is not correct for this entity
                _LOGGER.info(
                    "No matching payload found for entity %s with topic: %s. Payload: '%s'",
                    self._name,
                    self._mqtt_stat_topic,
                    payload,
                )
                return

            self.async_write_ha_state()

        try:
            self._mqtt_subscription = await mqtt.async_subscribe(
                self.hass, self._mqtt_stat_topic, message_received, 1, None
            )
        except (HomeAssistantError, KeyError):
            self._mqtt_enabled = False
            _LOGGER.warning(
                "MQTT is not configured; status updates disabled for %s",
                self._name,
            )

        @callback
        def image_message_received(msg):
            """Handle new MQTT messages."""
            data = msg.payload

            self._last_image = data

        try:
            self._mqtt_image_subscription = await mqtt.async_subscribe(
                self.hass, self._image_topic, image_message_received, 1, None
            )
        except (HomeAssistantError, KeyError):
            _LOGGER.warning(
                "MQTT is not configured; motion images disabled for %s",
                self._name,
            )

    async def async_will_remove_from_hass(self):
        """Unsubscribe from MQTT events."""
        if self._mqtt_subscription:
            self._mqtt_subscription()
        if self._mqtt_image_subscription:
            self._mqtt_image_subscription()

    @property
    def supported_features(self) -> CameraEntityFeature:
        """Return supported features."""
        # Only still images from MQTT: there is no stream source to offer.
        return CameraEntityFeature.ON_OFF

    async def async_turn_off(self):
        """Turn off camera"""
        if not self._mqtt_enabled:
            _LOGGER.warning("MQTT is not configured; command disabled for %s", self._name)
            return
        await mqtt.async_publish(self.hass, self._mqtt_cmnd_topic, "no", 1, 0)
        self._state = False
        self.async_write_ha_state()

    async def async_turn_on(self):
        """Turn on camera"""
        if not self._mqtt_enabled:
            _LOGGER.warning("MQTT is not configured; command disabled for %s", self._name)
            return
        await mqtt.async_publish(self.hass, self._mqtt_cmnd_topic, "yes", 1, 0)
        self._state = True
        self.async_write_ha_state()

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return image response."""
        """Ignore width and height: camera component will resize it."""
        return self._last_image

    @property
    def brand(self):
        """Camera brand."""
        return DEFAULT_BRAND

    @property
    def name(self):
        """Return the name of the camera."""
        return self._name

    @property
    def is_on(self):
        """Determine whether the camera is on."""
        return self._state

    @property
    def unique_id(self):
        """Return a unique ID."""
        return self._unique_id

    @property
    def icon(self):
        """Return the icon to use in the frontend."""
        return ICON

    @property
    def device_info(self):
        """Return device specific attributes."""
        return get_device_info(self._config_entry)
