"""Tests for the MQTT-based yi-hack platforms."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
)

from custom_components.yi_hack import binary_sensor, select, switch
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


def _mqtt_entity(cls):
    """Build an MQTT command entity without a running Home Assistant."""
    entity = cls.__new__(cls)
    entity.hass = Mock()
    entity._name = "yi_hack_c01c9f test"
    entity._mqtt_enabled = True
    entity._mqtt_cmnd_topic = "yicam/cmnd/camera/led"
    entity._state = False
    entity.async_write_ha_state = Mock()
    return entity


async def test_switch_turn_on_publishes_and_writes_state() -> None:
    """The command is awaited and the new state is written at once."""
    entity = _mqtt_entity(switch.YiHackSwitch)

    with patch.object(switch.mqtt, "async_publish", AsyncMock()) as publish:
        await entity.async_turn_on()

    publish.assert_awaited_once_with(entity.hass, "yicam/cmnd/camera/led", "on", 1, 0)
    assert entity.is_on is True
    entity.async_write_ha_state.assert_called_once()


async def test_switch_publish_failure_keeps_state() -> None:
    """A failed publish surfaces the error and leaves the state untouched."""
    entity = _mqtt_entity(switch.YiHackSwitch)

    with (
        patch.object(
            switch.mqtt, "async_publish", AsyncMock(side_effect=RuntimeError("down"))
        ),
        pytest.raises(RuntimeError),
    ):
        await entity.async_turn_on()

    assert entity.is_on is False
    entity.async_write_ha_state.assert_not_called()


async def test_select_option_publishes_and_writes_state() -> None:
    """Selecting an option is awaited and written at once."""
    entity = _mqtt_entity(select.YiHackSelect)
    entity._state = "low"

    with patch.object(select.mqtt, "async_publish", AsyncMock()) as publish:
        await entity.async_select_option("high")

    publish.assert_awaited_once_with(
        entity.hass, "yicam/cmnd/camera/led", "high", 1, 0
    )
    assert entity.current_option == "high"
    entity.async_write_ha_state.assert_called_once()


async def test_switch_handles_text_payload() -> None:
    """A str payload (default MQTT encoding) updates the switch state."""
    entity = _mqtt_entity(switch.YiHackSwitch)
    entity._mqtt_stat_topic = "yicam/stat/camera/led"

    with patch.object(switch.mqtt, "async_subscribe", AsyncMock()) as subscribe:
        await entity.async_added_to_hass()
    message_received = subscribe.call_args.args[2]

    message_received(SimpleNamespace(payload="ON"))

    assert entity.is_on is True
    entity.async_write_ha_state.assert_called_once()
