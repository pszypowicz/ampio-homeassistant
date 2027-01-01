"""Tests for the module state the Ampio integration follows."""

from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
import json
import logging
from unittest.mock import MagicMock, patch

from ampio_mqtt import (
    AccessTier,
    AmpioScene,
    AvailabilityChanged,
    ModuleRemoved,
    ModuleUpdated,
    ObjectRemoved,
    ObjectUpdated,
    RecordSweep,
    parse_module_address,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    flush_store,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.ampio.const import DOMAIN
from custom_components.ampio.entity import AmpioBaseEntity
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.entity import Entity
from homeassistant.setup import async_setup_component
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
ISSUE = "module_offline_0xCB8F"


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


async def _pass(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: int
) -> None:
    """Move the clock on, and run the timers that come due."""
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _raise_issue(hass: HomeAssistant, issue_id: str) -> None:
    """Put a module notice in the registry, as an earlier run of the entry left it."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="module_offline",
    )


def _subscriptions(client: MagicMock) -> list[object]:
    return [
        listener
        for listener, _, _ in client.live_subscriptions
        if listener.__module__ == LOGGER_NAME
    ]


def _hear(client: MagicMock, at: float) -> None:
    """Move ``last_seen``, as a live object message does without a module event."""
    client.modules[17] = replace(client.modules[17], last_seen=at)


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


async def test_a_raising_write_costs_no_other_entity_its_return(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One failed write leaves every other entity and module to come back."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    other = replace(
        mock_client.objects[83],
        id=200,
        address=parse_module_address("0_be82_5_0_3"),
    )
    mock_client.objects[other.id] = other
    await setup_integration(hass, mock_config_entry)

    def _unavailable() -> set[str]:
        return {
            state.entity_id
            for state in hass.states.async_all()
            if state.state == STATE_UNAVAILABLE
        }

    before = _unavailable()
    set_online(mock_client, False)
    set_online(mock_client, False, module_id=3)
    down = _unavailable() - before
    for oid in (83, 200):
        assert entity_id_of(hass, "cover", unique_id(oid)) in down

    async def _sweep() -> RecordSweep:
        with_buzzer(mock_client)
        with_buzzer(mock_client, module_id=3)
        return EMPTY_SWEEP

    mock_client.resolve_records.side_effect = _sweep
    failed: list[str] = []

    def _write(entity: Entity) -> None:
        # The first write of the return fails, whichever entity makes it.
        if not failed:
            failed.append(entity.entity_id)
            raise RuntimeError(entity.entity_id)
        Entity.async_write_ha_state(entity)

    mock_client.modules[3] = replace(mock_client.modules[3], online=True)
    # The library logs what a listener of its own raises, and goes on.
    with (
        patch.object(
            AmpioBaseEntity, "async_write_ha_state", autospec=True, side_effect=_write
        ),
        suppress(RuntimeError),
    ):
        set_online(mock_client, True)
    await _settle(hass)

    assert _unavailable() & down == set(failed)
    assert _levels(caplog) == (
        [logging.WARNING] * 2 + [logging.INFO] * 2 + [logging.ERROR]
    )
    for mac in (52111, 48770):
        buzzer = module_unique_id(mac, "_buzzer")
        assert hass.states.get(entity_id_of(hass, "siren", buzzer))


async def test_a_removed_object_stops_following_its_module(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A verdict raises nothing for its entities, and their listeners go."""
    await setup_integration(hass, mock_config_entry)
    listeners = mock_config_entry.runtime_data.health._listeners
    before = len(listeners)
    built = [
        record
        for record in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if record.disabled_by is None
        and (record.unique_id == COVER or record.unique_id.startswith(f"{COVER}_"))
    ]
    assert built

    # The verdict arrives while the batch that removes the entities waits.
    emit(mock_client, ObjectRemoved(object=mock_client.objects.pop(83)))
    set_online(mock_client, False)
    await _settle(hass)
    set_online(mock_client, True)
    await hass.async_block_till_done()

    assert len(listeners) == before - len(built)
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


async def test_the_notice_comes_after_fifteen_minutes(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A warning that offers no fix flow, and goes when the module runs."""
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 14)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is None
    await _pass(hass, freezer, 2)

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE)
    assert issue is not None
    assert (issue.is_fixable, issue.is_persistent) == (False, False)
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.config_entry_id == mock_config_entry.entry_id
    assert issue.translation_key == "module_offline"
    assert issue.translation_placeholders is not None
    assert issue.translation_placeholders["name"] == "m-sens salon"
    assert issue.translation_placeholders["mac"] == "0xCB8F"
    lines = issue.translation_placeholders["objects"].splitlines()
    assert lines == sorted(lines, key=str.casefold)
    assert len(lines) == sum(
        obj.address.mac == 52111 for obj in mock_client.objects.values()
    )
    assert {"- Temperatura, Salon", "- Podlewanie", "- #43"} <= set(lines)

    set_online(mock_client, True)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is None


@pytest.mark.parametrize(
    ("typ_urzadzenia", "named_by_model"),
    [(44, True), (9999, False)],
    ids=["model", "mac"],
)
async def test_a_module_without_a_name_is_named_by_model_or_mac(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    typ_urzadzenia: int,
    named_by_model: bool,
) -> None:
    """The title names the module by what the catalogue holds."""
    module = replace(
        mock_client.modules[17],
        nazwa_urzadzenia=None,
        typ_urzadzenia=typ_urzadzenia,
    )
    assert bool(module.model) is named_by_model
    mock_client.modules[17] = module
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 16)

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE)
    assert issue is not None
    assert issue.translation_placeholders is not None
    assert issue.translation_placeholders["name"] == (module.model or "0xCB8F")


async def test_a_short_outage_raises_nothing(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A module that returns in time leaves no notice behind."""
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 14)
    set_online(mock_client, True)
    await _pass(hass, freezer, 5)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is None


@pytest.mark.parametrize("gap", ["unknown", "connection"])
async def test_a_gap_in_the_reports_starts_the_time_again(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    gap: str,
) -> None:
    """The 15 minutes count offline reports without a break."""
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 10)

    if gap == "unknown":
        set_online(mock_client, None)
    else:
        emit(mock_client, AvailabilityChanged(False))
    await _pass(hass, freezer, 16)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is None
    if gap == "unknown":
        set_online(mock_client, False)
    else:
        emit(mock_client, AvailabilityChanged(True))

    await _pass(hass, freezer, 10)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is None
    await _pass(hass, freezer, 6)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is not None
    assert [
        issue_id
        for domain, issue_id in issue_registry.issues
        if domain == DOMAIN and issue_id.startswith("module_offline_")
    ] == [ISSUE]


async def test_a_raised_notice_stays_while_the_state_is_unknown(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Neither a dropped verdict nor a lost connection ends the outage."""
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 16)

    emit(mock_client, AvailabilityChanged(False))
    set_online(mock_client, None)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is not None


async def test_a_message_from_a_left_out_module_ends_the_outage(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A module that sends and has no verdict has no notice."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 16)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is not None

    _hear(mock_client, 1.0)
    set_online(mock_client, None)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is None
    assert _levels(caplog) == [logging.WARNING, logging.INFO]


async def test_a_message_ends_the_notice_of_an_earlier_run(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A kept notice goes when its module sends, with no verdict in this run."""
    _raise_issue(hass, ISSUE)
    await setup_integration(hass, mock_config_entry)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is not None

    _hear(mock_client, 1.0)
    set_online(mock_client, True, module_id=3)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is None


async def test_a_message_before_the_offline_report_ends_nothing(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A message counts as an answer only if it came after the module went offline."""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    _hear(mock_client, 1.0)
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 16)
    set_online(mock_client, None)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is not None

    _hear(mock_client, 2.0)
    set_online(mock_client, False)
    set_online(mock_client, None)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is not None
    assert _levels(caplog) == [logging.WARNING]


@pytest.mark.parametrize("verdict", [False, None], ids=["offline", "silent"])
async def test_the_notice_goes_with_the_catalogue_row(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    verdict: bool | None,
) -> None:
    """A module Ampio Designer deletes is no longer reported."""
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 16)
    set_online(mock_client, verdict)

    module = mock_client.modules.pop(17)
    emit(mock_client, ModuleRemoved(module))

    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is None


async def test_a_removed_row_raises_no_notice(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The time stops with the row."""
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)

    module = mock_client.modules.pop(17)
    emit(mock_client, ModuleRemoved(module))
    await _pass(hass, freezer, 16)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is None


async def test_a_replaced_unit_clears_the_notice(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The notice follows the mac, and the new unit's first report ends it."""
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 16)

    module = replace(mock_client.modules[17], mac_global=999999, online=None)
    mock_client.modules[17] = module
    emit(mock_client, ModuleUpdated(module))
    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is not None

    set_online(mock_client, True)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is None


async def test_a_module_without_objects_gets_the_short_text(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A module no object names is reported with no list."""
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False, module_id=3)
    await _pass(hass, freezer, 16)

    issue = issue_registry.async_get_issue(DOMAIN, "module_offline_0xBE82")
    assert issue is not None
    assert issue.translation_key == "module_offline_no_objects"
    assert issue.translation_placeholders == {"name": "MREL 3", "mac": "0xBE82"}


@pytest.mark.parametrize(
    ("issue_id", "online", "stays"),
    [
        (ISSUE, True, False),
        (ISSUE, None, True),
        (ISSUE, False, True),
        ("module_offline_0x1234", None, False),
    ],
    ids=["running", "no verdict", "offline", "no row"],
)
async def test_setup_clears_the_notices_that_no_longer_hold(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    issue_id: str,
    online: bool | None,
    stays: bool,
) -> None:
    """Setup ends the notice of a running module and of a mac with no row."""
    _raise_issue(hass, issue_id)
    mock_client.modules[17] = replace(mock_client.modules[17], online=online)

    await setup_integration(hass, mock_config_entry)

    assert (issue_registry.async_get_issue(DOMAIN, issue_id) is not None) is stays


async def test_an_unload_stops_the_time_and_keeps_the_notices(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A raised notice stays, and a running time ends with the entry."""
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 16)
    set_online(mock_client, False, module_id=3)

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await _pass(hass, freezer, 16)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE) is not None
    assert issue_registry.async_get_issue(DOMAIN, "module_offline_0xBE82") is None


async def test_ignoring_survives_a_restart_and_ends_with_a_return(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ignore lasts as long as the outage does."""
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 16)
    ir.async_ignore_issue(hass, DOMAIN, ISSUE, True)

    # Home Assistant restarts: nothing is left but what the store holds, and
    # the new client has no verdict.
    await flush_store(issue_registry._store)
    issue_registry.issues.clear()
    await ir.async_load(hass)
    mock_client.modules[17] = replace(mock_client.modules[17], online=None)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    set_online(mock_client, False)
    await _pass(hass, freezer, 16)

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE)
    assert issue is not None
    assert issue.active is True
    assert issue.dismissed_version is not None

    set_online(mock_client, True)
    set_online(mock_client, False)
    await _pass(hass, freezer, 16)

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE)
    assert issue is not None
    assert issue.active is True
    assert issue.dismissed_version is None


async def test_a_standard_account_clears_every_module_notice(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """The account is served no module state, so no notice can end itself."""
    _raise_issue(hass, ISSUE)
    _raise_issue(hass, "module_offline_0xBE82")
    set_access_tier(mock_client, AccessTier.RESTRICTED)

    await setup_integration(hass, mock_config_entry)

    assert not [
        issue_id
        for _, issue_id in issue_registry.issues
        if issue_id.startswith("module_offline_")
    ]


async def test_the_download_names_no_module(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The issue's module, object, and room names stay out of the download."""
    assert await async_setup_component(hass, "diagnostics", {})
    mock_client.diagnostics_snapshot.return_value = {}
    await setup_integration(hass, mock_config_entry)
    set_online(mock_client, False)
    await _pass(hass, freezer, 16)

    client = await hass_client()
    response = await client.get(
        f"/api/diagnostics/config_entry/{mock_config_entry.entry_id}"
    )
    assert response.status == 200
    body = json.dumps(await response.json(), ensure_ascii=False)

    assert ISSUE in body
    names = [obj.name for obj in mock_client.objects.values() if obj.name]
    for name in ["m-sens salon", "Salon", "Sypialnia", *names]:
        assert name not in body
