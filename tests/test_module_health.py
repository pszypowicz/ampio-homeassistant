"""Tests for the module state the Ampio integration follows."""

from dataclasses import replace
from datetime import timedelta
import logging
from unittest.mock import MagicMock

from ampio_mqtt import (
    AccessTier,
    AmpioScene,
    ModuleRemoved,
    ModuleUpdated,
    ObjectUpdated,
    RecordSweep,
    parse_module_address,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import setup_integration
from .conftest import (
    DEFAULT_SCENES,
    EMPTY_SWEEP,
    emit,
    entity_id_of,
    module_unique_id,
    set_access_tier,
    set_online,
    unique_id,
    with_buzzer,
)

COVER = unique_id(83)
IDENTIFY = module_unique_id(52111, "_identify")
BUZZER = module_unique_id(52111, "_buzzer")
LOGGER_NAME = "custom_components.ampio.module_health"


def _states(hass: HomeAssistant, entity_ids: list[str]) -> list[str]:
    states = []
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state is not None, f"{entity_id} has no state"
        states.append(state.state)
    return states


def _levels(caplog: pytest.LogCaptureFixture) -> list[int]:
    return [record.levelno for record in _records(caplog)]


def _records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == LOGGER_NAME]


def _subscriptions(client: MagicMock) -> list[object]:
    return [
        listener
        for listener, _, _ in client.live_subscriptions
        if listener.__module__ == LOGGER_NAME
    ]


async def _settle(hass: HomeAssistant) -> None:
    """Let a queued batch run to its end."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_an_offline_module_takes_its_entities_down_and_back(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Object entities and module entities follow the module, and the hub's do not."""
    await setup_integration(hass, mock_config_entry)
    ids = [entity_id_of(hass, "cover", COVER), entity_id_of(hass, "button", IDENTIFY)]
    # The M-SERV's own object, a scene, and the bus event entity.
    hub_ids = [
        entity_id_of(hass, "switch", unique_id(121)),
        entity_id_of(hass, "scene", "scene_5"),
        entity_id_of(hass, "event", "bus_event"),
    ]
    before = _states(hass, hub_ids)
    assert STATE_UNAVAILABLE not in [*before, *_states(hass, ids)]

    set_online(mock_client, False)
    await hass.async_block_till_done()
    assert _states(hass, ids) == [STATE_UNAVAILABLE] * 2
    assert _states(hass, hub_ids) == before

    set_online(mock_client, True)
    await hass.async_block_till_done()
    assert STATE_UNAVAILABLE not in _states(hass, ids)


async def test_an_unknown_state_changes_nothing(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A module the M-SERV gives no verdict on stays available."""
    await setup_integration(hass, mock_config_entry)
    cover = entity_id_of(hass, "cover", COVER)

    set_online(mock_client, False)
    await hass.async_block_till_done()
    assert _states(hass, [cover]) == [STATE_UNAVAILABLE]
    set_online(mock_client, None)
    await hass.async_block_till_done()

    assert STATE_UNAVAILABLE not in _states(hass, [cover])


async def test_a_module_offline_at_setup(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Its entities start unavailable, and the log names it once."""
    mock_client.modules[17] = replace(mock_client.modules[17], online=False)

    await setup_integration(hass, mock_config_entry)

    cover = entity_id_of(hass, "cover", COVER)
    assert _states(hass, [cover]) == [STATE_UNAVAILABLE]
    assert [record.levelno for record in _records(caplog)] == [logging.WARNING]


async def test_a_moved_object_follows_its_new_module(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The object's address decides which module it follows."""
    await setup_integration(hass, mock_config_entry)
    cover = entity_id_of(hass, "cover", COVER)
    set_online(mock_client, False)
    await hass.async_block_till_done()
    assert _states(hass, [cover]) == [STATE_UNAVAILABLE]

    moved = replace(
        mock_client.objects[83], address=parse_module_address("0_be82_5_0_3")
    )
    mock_client.objects[83] = moved
    emit(mock_client, ObjectUpdated(moved))
    await hass.async_block_till_done()

    assert STATE_UNAVAILABLE not in _states(hass, [cover])


async def test_an_object_moved_onto_an_offline_module_goes_down(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The object takes the verdict of the module it moves to."""
    await setup_integration(hass, mock_config_entry)
    cover = entity_id_of(hass, "cover", COVER)
    set_online(mock_client, False, module_id=3)
    await hass.async_block_till_done()
    assert STATE_UNAVAILABLE not in _states(hass, [cover])

    moved = replace(
        mock_client.objects[83], address=parse_module_address("0_be82_5_0_3")
    )
    mock_client.objects[83] = moved
    emit(mock_client, ObjectUpdated(moved))
    await hass.async_block_till_done()

    assert _states(hass, [cover]) == [STATE_UNAVAILABLE]


async def test_an_unchanged_verdict_writes_no_state(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A module update that keeps ``online`` leaves the entities alone."""
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, True)
    await hass.async_block_till_done()
    # The module's own sensors write on every update, for their readings.
    entity_ids = [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            er.async_get(hass), mock_config_entry.entry_id
        )
        if entry.disabled_by is None
        and not entry.unique_id.endswith(("_voltage", "_temperature"))
    ]

    def reported() -> list[float]:
        states = [hass.states.get(entity_id) for entity_id in entity_ids]
        return [state.last_reported_timestamp for state in states if state]

    before = reported()
    assert len(before) == len(entity_ids)
    freezer.tick(1)
    set_online(mock_client, True)
    await hass.async_block_till_done()

    assert reported() == before


async def test_a_mac_that_leaves_its_row_is_no_longer_offline(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A row that takes another mac leaves no verdict on the old one."""
    await setup_integration(hass, mock_config_entry)
    cover = entity_id_of(hass, "cover", COVER)
    set_online(mock_client, False)
    await hass.async_block_till_done()
    assert _states(hass, [cover]) == [STATE_UNAVAILABLE]

    module = replace(mock_client.modules[17], mac=999)
    mock_client.modules[17] = module
    emit(mock_client, ModuleUpdated(module))
    await hass.async_block_till_done()

    assert STATE_UNAVAILABLE not in _states(hass, [cover])


async def test_the_log_names_each_change_once(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One warning on the loss of a module, and one info line on its return."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    await setup_integration(hass, mock_config_entry)

    set_online(mock_client, True)
    assert not _records(caplog)

    set_online(mock_client, False)
    set_online(mock_client, False)
    [lost] = _records(caplog)
    assert lost.levelno == logging.WARNING
    assert "m-sens salon" in lost.getMessage()
    assert "0xCB8F" in lost.getMessage()

    set_online(mock_client, True)
    [_, back] = _records(caplog)
    assert back.levelno == logging.INFO
    assert "m-sens salon" in back.getMessage()
    assert "0xCB8F" in back.getMessage()


async def test_a_standard_account_watches_no_module(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The module catalogue is not served, so nothing subscribes to it."""
    set_access_tier(mock_client, AccessTier.RESTRICTED)

    await setup_integration(hass, mock_config_entry)

    assert not _subscriptions(mock_client)
    cover = entity_id_of(hass, "cover", COVER)
    assert STATE_UNAVAILABLE not in _states(hass, [cover])


async def test_the_module_watch_ends_with_the_entry(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An unload drops the subscription an administrator account holds."""
    await setup_integration(hass, mock_config_entry)
    assert _subscriptions(mock_client)

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not _subscriptions(mock_client)


@pytest.mark.parametrize(
    ("verdicts", "levels"),
    [
        ((False, None, True), [logging.WARNING, logging.INFO]),
        ((False, None, False), [logging.WARNING]),
        ((None, True), []),
    ],
    ids=["back after a silence", "still offline after a silence", "first verdict"],
)
async def test_an_outage_is_logged_once_across_a_silence(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    verdicts: tuple[bool | None, ...],
    levels: list[int],
) -> None:
    """A dropped verdict neither ends an outage nor starts one."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    await setup_integration(hass, mock_config_entry)

    for verdict in verdicts:
        set_online(mock_client, verdict)

    assert _levels(caplog) == levels


@pytest.mark.parametrize("verdict", [False, None], ids=["offline", "silent"])
async def test_a_removed_row_is_forgotten(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    verdict: bool | None,
) -> None:
    """A row that comes back offline is a new outage, and its removal logs nothing."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    set_online(mock_client, verdict)

    module = mock_client.modules.pop(17)
    emit(mock_client, ModuleRemoved(module))
    assert _levels(caplog) == [logging.WARNING]

    mock_client.modules[17] = module
    set_online(mock_client, False)

    assert _levels(caplog) == [logging.WARNING] * 2


async def test_a_returning_module_gets_its_missing_controls(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A return with no capability data sweeps once more and builds the controls."""
    await setup_integration(hass, mock_config_entry)
    assert mock_client.resolve_records.await_count == 1

    async def _sweep() -> RecordSweep:
        with_buzzer(mock_client)
        return EMPTY_SWEEP

    mock_client.resolve_records.side_effect = _sweep
    set_online(mock_client, False)
    set_online(mock_client, True)
    await _settle(hass)

    assert mock_client.resolve_records.await_count == 2
    assert hass.states.get(entity_id_of(hass, "siren", BUZZER))


async def test_a_returning_module_with_known_controls_sweeps_nothing(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A module with a capability entry needs no second sweep."""
    with_buzzer(mock_client)
    await setup_integration(hass, mock_config_entry)

    set_online(mock_client, False)
    set_online(mock_client, True)
    await _settle(hass)

    assert mock_client.resolve_records.await_count == 1


async def test_a_module_still_without_controls_is_swept_once_per_return(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A repeated report asks for no sweep, and a new return asks for one."""
    await setup_integration(hass, mock_config_entry)

    set_online(mock_client, True)
    await _settle(hass)
    set_online(mock_client, True)
    await _settle(hass)
    assert mock_client.resolve_records.await_count == 2

    set_online(mock_client, None)
    set_online(mock_client, True)
    await _settle(hass)
    assert mock_client.resolve_records.await_count == 3


async def test_a_module_without_a_device_sweeps_nothing(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A module no object names has no controls to build."""
    await setup_integration(hass, mock_config_entry)

    set_online(mock_client, True, module_id=3)
    await _settle(hass)

    assert mock_client.resolve_records.await_count == 1


async def test_a_return_during_setup_waits_for_the_end_of_setup(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A batch inside setup leaves the request, and one after setup sweeps."""
    during_setup: list[int] = []

    async def _fetch_scenes() -> list[AmpioScene]:
        set_online(mock_client, True)
        await mock_config_entry.runtime_data._async_reconcile()
        during_setup.append(mock_client.resolve_records.await_count)
        return list(DEFAULT_SCENES)

    mock_client.fetch_scenes.side_effect = _fetch_scenes
    await setup_integration(hass, mock_config_entry)
    await _settle(hass)

    assert during_setup == [1]
    assert mock_client.resolve_records.await_count == 2


async def test_a_module_running_at_setup_sweeps_nothing_more(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A verdict read ahead of the setup sweep costs no sweep of its own."""
    set_online(mock_client, True)

    async def _sweep() -> RecordSweep:
        with_buzzer(mock_client)
        return EMPTY_SWEEP

    mock_client.resolve_records.side_effect = _sweep
    await setup_integration(hass, mock_config_entry)
    await _settle(hass)

    assert mock_client.resolve_records.await_count == 1


async def test_a_raising_listener_costs_no_other_module_its_sweep(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every changed module is logged and asked for before a listener is called."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    other = replace(
        mock_client.objects[83],
        id=200,
        address=parse_module_address("0_be82_5_0_3"),
    )
    mock_client.objects[other.id] = other
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    set_online(mock_client, False, module_id=3)

    def _raise(mac: int) -> None:
        raise RuntimeError(mac)

    async def _sweep() -> RecordSweep:
        with_buzzer(mock_client)
        with_buzzer(mock_client, module_id=3)
        return EMPTY_SWEEP

    mock_config_entry.runtime_data.health.async_listen(_raise)
    mock_client.resolve_records.side_effect = _sweep
    mock_client.modules[3] = replace(mock_client.modules[3], online=True)
    with pytest.raises(RuntimeError):
        set_online(mock_client, True)
    await _settle(hass)

    assert _levels(caplog) == [logging.WARNING] * 2 + [logging.INFO] * 2
    for mac in (52111, 48770):
        buzzer = module_unique_id(mac, "_buzzer")
        assert hass.states.get(entity_id_of(hass, "siren", buzzer))
