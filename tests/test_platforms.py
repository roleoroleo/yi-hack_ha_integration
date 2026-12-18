"""Tests for the MQTT-based yi-hack platforms."""

from types import SimpleNamespace
from unittest.mock import Mock

from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
)

from custom_components.yi_hack import binary_sensor, switch
from custom_components.yi_hack.const import (
    CONF_BIRTH_MSG,
    CONF_HACK_NAME,
    CONF_MOTION_START_MSG,
    CONF_MOTION_STOP_MSG,
    CONF_MQTT_PREFIX,
    CONF_TOPIC_MOTION_DETECTION,
    CONF_TOPIC_STATUS,
    CONF_WILL_MSG,
)

UNKNOWN_HACK_ENTRY = SimpleNamespace(
    data={
        CONF_HOST: "192.168.1.51",
        CONF_PORT: 80,
        CONF_USERNAME: "",
        CONF_PASSWORD: "",
        CONF_NAME: "yi_hack_c01c9f",
        CONF_MAC: "b4:fb:e3:c0:1c:9f",
        CONF_HACK_NAME: "yi-hack-future",
        CONF_MQTT_PREFIX: "yicam",
        CONF_TOPIC_STATUS: "status",
        CONF_TOPIC_MOTION_DETECTION: "motion_detection",
        CONF_BIRTH_MSG: "online",
        CONF_WILL_MSG: "offline",
        CONF_MOTION_START_MSG: "motion_start",
        CONF_MOTION_STOP_MSG: "motion_stop",
    }
)


async def test_binary_sensors_for_unknown_hack() -> None:
    """An unknown firmware gets the common sensors instead of a setup crash."""
    add_entities = Mock()

    await binary_sensor.async_setup_entry(Mock(), UNKNOWN_HACK_ENTRY, add_entities)

    entities = add_entities.call_args.args[0]
    assert [entity.unique_id for entity in entities] == [
        "yi_hack_c01c9f_bsst",
        "yi_hack_c01c9f_bsmd",
    ]


async def test_switches_for_unknown_hack() -> None:
    """An unknown firmware gets the common switches instead of a setup crash."""
    add_entities = Mock()

    await switch.async_setup_entry(Mock(), UNKNOWN_HACK_ENTRY, add_entities)

    entities = add_entities.call_args.args[0]
    assert [entity.unique_id for entity in entities] == [
        "yi_hack_c01c9f_swso",
        "yi_hack_c01c9f_swro",
    ]
