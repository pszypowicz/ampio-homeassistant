"""Tests for the Ampio sensor platform."""

from collections.abc import Generator
from dataclasses import replace
from unittest.mock import MagicMock, patch

from ampio_mqtt import (
    SENSOR_KIND_KEY_PREFIXES,
    SENSOR_KIND_KEYS,
    AccessTier,
    AmpioObject,
    AvailabilityChanged,
    ModuleRemoved,
    ModuleUpdated,
    ObjectRemoved,
    ObjectUpdated,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from custom_components.ampio.const import DOMAIN
from custom_components.ampio.sensor import SENSOR_DESCRIPTIONS, VALUE_KEY_PREFIX
from homeassistant.const import (
    CONF_USERNAME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration
from .conftest import (
    HUB_IDENTIFIER,
    MSENS_IDENTIFIER,
    MSENS_ROW_NAME,
    emit,
    entity_id_of,
    make_object,
    module_unique_id,
    set_access_tier,
    unique_id,
)


def TEMPERATURE_ENTITY_ID(hass: HomeAssistant) -> str:
    """Entity id for object 36, composed from the registry."""
    return entity_id_of(hass, "sensor", unique_id(36))


def HUMIDITY_ENTITY_ID(hass: HomeAssistant) -> str:
    """Entity id for object 37, composed from the registry."""
    return entity_id_of(hass, "sensor", unique_id(37))


def CO2_ENTITY_ID(hass: HomeAssistant) -> str:
    """Entity id for object 43, composed from the registry."""
    return entity_id_of(hass, "sensor", unique_id(43))


def CURRENT_ENTITY_ID(hass: HomeAssistant) -> str:
    """Entity id for object 160, composed from the registry."""
    return entity_id_of(hass, "sensor", unique_id(160))


def ENERGY_ENTITY_ID(hass: HomeAssistant) -> str:
    """Entity id for object 161, composed from the registry."""
    return entity_id_of(hass, "sensor", unique_id(161))


def COUNTER_ENTITY_ID(hass: HomeAssistant) -> str:
    """Entity id for object 162, composed from the registry."""
    return entity_id_of(hass, "sensor", unique_id(162))


@pytest.fixture(autouse=True)
def sensor_only() -> Generator[None]:
    """Limit setup to the sensor platform so snapshots stay platform-scoped."""
    with patch("custom_components.ampio.PLATFORMS", [Platform.SENSOR]):
        yield


async def _push_value(
    hass: HomeAssistant, client: MagicMock, oid: int, value: str
) -> None:
    """Replace the object's value in the store and push the update event."""
    obj = replace(client.objects[oid], state=value)
    client.objects[oid] = obj
    emit(client, ObjectUpdated(object=obj))
    await hass.async_block_till_done()


def test_sensor_kind_vocabulary_is_mapped_or_excluded() -> None:
    """Static kinds are mapped or excluded, and value_ is the only open family."""
    assert SENSOR_KIND_KEYS - {"value"} == SENSOR_DESCRIPTIONS.keys()
    assert SENSOR_KIND_KEY_PREFIXES == (VALUE_KEY_PREFIX,)


@pytest.mark.usefixtures("mock_client")
async def test_all_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot every entity's registry entry and state."""
    await setup_integration(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_client")
async def test_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot every device registry entry the integration creates."""
    await setup_integration(hass, mock_config_entry)

    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert devices
    for device in devices:
        assert device == snapshot(name=f"device-{device.name}")


async def test_push_update_changes_state(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """A pushed object update is reflected in the entity state."""
    await setup_integration(hass, mock_config_entry)

    await _push_value(hass, mock_client, 36, "25.5")

    assert hass.states.get(TEMPERATURE_ENTITY_ID(hass)).state == "25.5"


async def test_unusable_value_surfaces_as_unknown(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A push a numeric sensor cannot represent maps to unknown, not an error.

    Which value shapes parse to None (nan, inf, overflow, non-numeric) is the
    library's ``numeric_value`` contract, covered by its own tests; here one
    representative proves the None-to-unknown mapping.
    """
    await setup_integration(hass, mock_config_entry)

    await _push_value(hass, mock_client, 36, "INVALID")

    assert hass.states.get(TEMPERATURE_ENTITY_ID(hass)).state == STATE_UNKNOWN


@pytest.mark.usefixtures("mock_client")
async def test_value_sensor_reads_the_designer_unit(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """An integer slot carries the unit, class, state class, and precision Designer stores."""
    await setup_integration(hass, mock_config_entry)

    current = hass.states.get(CURRENT_ENTITY_ID(hass))
    assert current is not None
    assert current.state == "0.37"
    assert current.attributes["unit_of_measurement"] == "A"
    assert current.attributes["device_class"] == "current"
    assert current.attributes["state_class"] == "measurement"
    entry = entity_registry.async_get(CURRENT_ENTITY_ID(hass))
    assert entry is not None
    assert entry.options["sensor"]["suggested_display_precision"] == 3

    energy = hass.states.get(ENERGY_ENTITY_ID(hass))
    assert energy is not None
    assert energy.attributes["unit_of_measurement"] == "kWh"
    assert energy.attributes["device_class"] == "energy"
    assert energy.attributes["state_class"] == "total_increasing"


async def test_non_msens_linear_input_reads_the_designer_unit(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A bridged linear input uses its Designer unit without a humidity class."""
    obj = make_object(
        202,
        "lin_wej",
        1,
        leaf_id="0_cb8f_1003_0_0",
        funkcja=1,
        name="Current",
        state="0.37",
        url="A",
    )
    assert obj.kind.key == "value_1"
    mock_client.objects[obj.id] = obj

    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(entity_id_of(hass, "sensor", unique_id(obj.id)))
    assert state is not None
    assert state.state == "0.37"
    assert state.attributes["unit_of_measurement"] == "A"
    assert state.attributes["device_class"] == "current"
    assert state.attributes["state_class"] == "measurement"


@pytest.mark.usefixtures("mock_client")
async def test_value_sensor_without_unit_is_a_plain_number(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A slot with neither a Unit field nor a format tail keeps its value and no state class."""
    await setup_integration(hass, mock_config_entry)

    counter = hass.states.get(COUNTER_ENTITY_ID(hass))
    assert counter is not None
    assert counter.state == "42.0"
    assert "unit_of_measurement" not in counter.attributes
    assert "device_class" not in counter.attributes
    assert "state_class" not in counter.attributes


async def test_value_sensor_follows_a_unit_change(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """A Designer edit of the unit re-classifies the entity on its next write."""
    await setup_integration(hass, mock_config_entry)

    obj = replace(mock_client.objects[162], url="V")
    mock_client.objects[162] = obj
    emit(mock_client, ObjectUpdated(object=obj))
    await hass.async_block_till_done()

    counter = hass.states.get(COUNTER_ENTITY_ID(hass))
    assert counter is not None
    assert counter.attributes["unit_of_measurement"] == "V"
    assert counter.attributes["device_class"] == "voltage"
    assert counter.attributes["state_class"] == "measurement"


async def test_value_sensor_non_numeric_push_reads_unknown(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """A push the slot cannot represent as a number maps to unknown, not an error."""
    await setup_integration(hass, mock_config_entry)

    await _push_value(hass, mock_client, 160, "INVALID")

    assert hass.states.get(CURRENT_ENTITY_ID(hass)).state == STATE_UNKNOWN


async def test_push_only_updates_target_entity(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """A push for one object must not write state on its siblings.

    ``last_reported`` advances on any write (even an unchanged value), so it
    is the signal that catches a spurious fan-out.
    """
    await setup_integration(hass, mock_config_entry)
    temperature_before = hass.states.get(TEMPERATURE_ENTITY_ID(hass)).last_reported

    await _push_value(hass, mock_client, 37, "45.5")

    assert hass.states.get(HUMIDITY_ENTITY_ID(hass)).state == "45.5"
    assert (
        hass.states.get(TEMPERATURE_ENTITY_ID(hass)).last_reported == temperature_before
    )


@pytest.mark.parametrize("tier", [AccessTier.ADMIN, AccessTier.RESTRICTED])
async def test_removed_object_becomes_unavailable(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    tier: AccessTier,
) -> None:
    """A library removal makes the object's entity unavailable on either account tier."""
    set_access_tier(mock_client, tier)
    await setup_integration(hass, mock_config_entry)

    obj = mock_client.objects.pop(43)
    emit(mock_client, ObjectRemoved(object=obj))
    await hass.async_block_till_done()

    assert hass.states.get(CO2_ENTITY_ID(hass)).state == STATE_UNAVAILABLE


async def test_removed_value_sensor_takes_a_registry_update(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A value sensor whose object is gone goes unavailable and takes a rename.

    Home Assistant reads the unit while it writes the unavailable state,
    and the display precision when the registry entry changes.
    """
    await setup_integration(hass, mock_config_entry)
    entity_id = entity_id_of(hass, "sensor", unique_id(160))

    obj = mock_client.objects.pop(160)
    emit(mock_client, ObjectRemoved(object=obj))
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    entity_registry.async_update_entity(entity_id, name="Renamed")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes["friendly_name"].endswith("Renamed")


async def test_broker_availability_flips_entities(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """A broker disconnect flips every object-backed sensor unavailable; reconnect restores."""
    await setup_integration(hass, mock_config_entry)

    mock_client.available = False
    emit(mock_client, AvailabilityChanged(available=False))
    await hass.async_block_till_done()

    assert hass.states.get(TEMPERATURE_ENTITY_ID(hass)).state == STATE_UNAVAILABLE
    assert hass.states.get(HUMIDITY_ENTITY_ID(hass)).state == STATE_UNAVAILABLE
    assert hass.states.get(CO2_ENTITY_ID(hass)).state == STATE_UNAVAILABLE

    mock_client.available = True
    emit(mock_client, AvailabilityChanged(available=True))
    await hass.async_block_till_done()

    assert hass.states.get(TEMPERATURE_ENTITY_ID(hass)).state == "24.4"


@pytest.mark.parametrize(
    ("extra", "expected_kind"),
    [
        pytest.param(
            make_object(
                202,
                # A type the library has no profile for is the generic value.
                "unknown_type",
                0,
                leaf_id="0_cb8f_74_0_10",
                funkcja=7,
                name="Status",
                state="42.0",
            ),
            "value",
            id="kind-without-description",
        ),
        pytest.param(
            make_object(
                203,
                "przekaznik",
                0,
                leaf_id="0_cb8f_257_2_1",
                funkcja=8,
                name="Relay",
                state="1",
            ),
            "relay",
            id="not-a-sensor",
        ),
    ],
)
async def test_unexposable_objects_are_skipped(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    extra: AmpioObject,
    expected_kind: str,
) -> None:
    """Kinds outside the sensor table produce no sensor entity."""
    assert extra.kind.key == expected_kind
    mock_client.objects[extra.id] = extra

    await setup_integration(hass, mock_config_entry)

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert len(entities) == 15
    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id(extra.id))
        is None
    )


async def test_hub_anchored_objects(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """An object addressed to the M-SERV's own MAC gets a child of the hub."""
    mock_client.objects[500] = make_object(
        500,
        "temp",
        1,
        leaf_id="0_1_76_0_1",
        funkcja=5,
        name="Hub sensor",
    )

    await setup_integration(hass, mock_config_entry)

    hub = device_registry.async_get_device_by_identifier(
        HUB_IDENTIFIER, mock_config_entry.entry_id
    )
    assert hub is not None
    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, unique_id(500)
    )
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id is not None
    child = device_registry.async_get(entity_entry.device_id)
    assert isinstance(child, dr.ChildDeviceEntry)
    assert child.parent_device_id == hub.id


async def test_module_without_catalogue_row_gets_bare_device(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A module row the catalogue does not list still keys its own device."""
    mock_client.objects[500] = make_object(
        500,
        "temp",
        1,
        leaf_id="0_dead_76_0_1",
        name="Dangling",
    )

    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "module_mac:0xDEAD"), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == "Ampio module 0xDEAD"
    assert device.model is None
    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, unique_id(500)
    )
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id is not None
    child = device_registry.async_get(entity_entry.device_id)
    assert isinstance(child, dr.ChildDeviceEntry)
    assert child.parent_device_id == device.id


@pytest.mark.parametrize(
    ("changes", "expected_name", "expected_model"),
    [
        pytest.param(
            {"nazwa_urzadzenia": None},
            MSENS_ROW_NAME,
            "M-SENS",
            id="nameless-module",
        ),
        pytest.param({"mac": 99999}, MSENS_ROW_NAME, None, id="disagreeing-mac"),
    ],
)
async def test_module_name_follows_the_catalogue(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    changes: dict[str, int | None],
    expected_name: str,
    expected_model: str | None,
) -> None:
    """A device reads catalogue metadata from the row with its override MAC."""
    mock_client.modules[17] = replace(mock_client.modules[17], **changes)

    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        MSENS_IDENTIFIER, mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == expected_name
    assert device.model == expected_model


@pytest.mark.usefixtures("sensor_only")
async def test_module_row_missing_from_the_catalogue(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """An addressed object keeps its module device when the catalogue row is absent."""
    del mock_client.modules[17]

    await setup_integration(hass, mock_config_entry)

    module = device_registry.async_get_device_by_identifier(
        MSENS_IDENTIFIER, mock_config_entry.entry_id
    )
    assert module is not None
    assert module.name == MSENS_ROW_NAME
    assert module.model is None
    assert module.serial_number is None


async def test_pulse_time_diagnostic(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """The Designer time surfaces as a diagnostic sensor where writes honor it.

    A timed RGBW gets none (set_colors has no timed form), a timed CCT
    light gets none (neither setWW nor setWWPower carries a time), a
    timed cover gets none (czas is the travel time there), and a timeless
    bell gets none.
    """
    for oid in (72, 76, 82):
        mock_client.objects[oid] = replace(mock_client.objects[oid], czas=500)
    await setup_integration(hass, mock_config_entry)

    entry = entity_registry.async_get(
        entity_id_of(hass, "sensor", unique_id(150, "_pulse"))
    )
    assert entry is not None
    assert entry.entity_category is EntityCategory.DIAGNOSTIC
    state = hass.states.get(entity_id_of(hass, "sensor", unique_id(150, "_pulse")))
    assert state is not None
    assert float(state.state) == 3.0

    for object_id in (149, 72, 76, 82):
        assert (
            entity_registry.async_get_entity_id(
                "sensor", DOMAIN, unique_id(object_id, "_pulse")
            )
            is None
        )


async def test_analog_flag_has_no_pulse_diagnostic(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A Designer turn-on time on an analog flag reaches no entity.

    Object 164 carries one in ``czas``. The library reports no pulse for
    this kind: a timed write measured on hardware left the object holding
    the written value long past the window, where the same form reverts
    a relay or a flag. A diagnostic reporting a length nothing applies
    would be a lie.
    """
    assert mock_client.objects[164].czas == 50
    assert mock_client.objects[164].pulse_ms == 0

    await setup_integration(hass, mock_config_entry)

    for object_id in (164, 165):
        assert (
            entity_registry.async_get_entity_id(
                "sensor", DOMAIN, unique_id(object_id, "_pulse")
            )
            is None
        )


def MODULE_VOLTAGE_ID(hass: HomeAssistant) -> str:
    """Entity id for the m-sens module's voltage sensor."""
    return entity_id_of(hass, "sensor", module_unique_id(52111, "_voltage"))


def MODULE_TEMPERATURE_ID(hass: HomeAssistant) -> str:
    """Entity id for the m-sens module's temperature sensor."""
    return entity_id_of(hass, "sensor", module_unique_id(52111, "_temperature"))


@pytest.mark.usefixtures("sensor_only")
async def test_module_sensors_read_unknown_until_a_broadcast(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Both exist on every module device, and read nothing until one arrives.

    The broker does not replay the diagnostics frame at connect, so a
    module that has not broadcast yet has no reading and a module that
    never broadcasts never gets one.
    """
    await setup_integration(hass, mock_config_entry)

    for entity_id in (MODULE_VOLTAGE_ID(hass), MODULE_TEMPERATURE_ID(hass)):
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNKNOWN

    mock_client.modules[17] = replace(
        mock_client.modules[17], supply_voltage=12.4, temperature=36.0
    )
    emit(mock_client, ModuleUpdated(module=mock_client.modules[17]))
    await hass.async_block_till_done()

    assert hass.states.get(MODULE_VOLTAGE_ID(hass)).state == "12.4"
    assert hass.states.get(MODULE_TEMPERATURE_ID(hass)).state == "36.0"


@pytest.mark.usefixtures("sensor_only")
async def test_module_sensor_reads_unknown_once_its_row_is_removed(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A module row dropped while the connection stays up reads unknown, not the old value.

    The catalogue drops a row before it unassigns the objects on it, so
    the connection and the object both survive the module's own removal.
    Nothing else writes state for this entity in that window, so the
    library's ``ModuleRemoved`` push is what moves it off the stale value.
    """
    await setup_integration(hass, mock_config_entry)

    mock_client.modules[17] = replace(mock_client.modules[17], supply_voltage=12.4)
    emit(mock_client, ModuleUpdated(module=mock_client.modules[17]))
    await hass.async_block_till_done()
    assert hass.states.get(MODULE_VOLTAGE_ID(hass)).state == "12.4"

    removed = mock_client.modules[17]
    del mock_client.modules[17]
    emit(mock_client, ModuleRemoved(module=removed))
    await hass.async_block_till_done()

    assert hass.states.get(MODULE_VOLTAGE_ID(hass)).state == STATE_UNKNOWN


@pytest.mark.usefixtures("sensor_only")
async def test_module_sensor_reads_unknown_once_its_row_moves_to_another_mac(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A row that takes a new override mac leaves the old mac's reading unknown.

    The library reports the reassignment as a ``ModuleUpdated`` carrying
    the new mac, with no removal for the old one.
    """
    await setup_integration(hass, mock_config_entry)

    mock_client.modules[17] = replace(mock_client.modules[17], supply_voltage=12.4)
    emit(mock_client, ModuleUpdated(module=mock_client.modules[17]))
    await hass.async_block_till_done()
    assert hass.states.get(MODULE_VOLTAGE_ID(hass)).state == "12.4"

    mock_client.modules[17] = replace(mock_client.modules[17], mac=0xD00A)
    emit(mock_client, ModuleUpdated(module=mock_client.modules[17]))
    await hass.async_block_till_done()

    assert hass.states.get(MODULE_VOLTAGE_ID(hass)).state == STATE_UNKNOWN


@pytest.mark.usefixtures("sensor_only")
async def test_module_sensor_ignores_another_module(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A broadcast from a different module leaves this one alone.

    The client's subscribe filters by object id and nothing else, so each
    sensor compares the module MAC itself. Module 17's own reading is set
    without emitting anything, so a guard that fails to compare the MAC
    would write it into the state a spurious event triggers.
    """
    await setup_integration(hass, mock_config_entry)

    mock_client.modules[17] = replace(mock_client.modules[17], supply_voltage=12.4)
    other = replace(mock_client.modules[3], supply_voltage=11.9)
    mock_client.modules[3] = other
    emit(mock_client, ModuleUpdated(module=other))
    await hass.async_block_till_done()

    assert hass.states.get(MODULE_VOLTAGE_ID(hass)).state == STATE_UNKNOWN


@pytest.mark.usefixtures("sensor_only")
async def test_module_sensors_are_withheld_on_a_standard_account(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """An account downgrade withholds both existing module-sensor records."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(MODULE_VOLTAGE_ID(hass)) is not None
    assert hass.states.get(MODULE_TEMPERATURE_ID(hass)) is not None

    set_access_tier(mock_client, AccessTier.RESTRICTED)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_USERNAME: "user"}
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(MODULE_VOLTAGE_ID(hass)) is not None
    assert entity_registry.async_get(MODULE_TEMPERATURE_ID(hass)) is not None
    assert hass.states.get(MODULE_VOLTAGE_ID(hass)).state == STATE_UNAVAILABLE
    assert hass.states.get(MODULE_TEMPERATURE_ID(hass)).state == STATE_UNAVAILABLE
    withheld = mock_config_entry.runtime_data.withheld_unique_ids()
    assert withheld == {
        module_unique_id(52111, "_voltage"),
        module_unique_id(52111, "_temperature"),
    }


@pytest.mark.usefixtures("sensor_only")
async def test_module_sensor_follows_the_connection(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """The module sensor reads unavailable while the broker connection is down, and back."""
    await setup_integration(hass, mock_config_entry)

    mock_client.available = False
    emit(mock_client, AvailabilityChanged(available=False))
    await hass.async_block_till_done()
    assert hass.states.get(MODULE_VOLTAGE_ID(hass)).state == STATE_UNAVAILABLE

    mock_client.available = True
    emit(mock_client, AvailabilityChanged(available=True))
    await hass.async_block_till_done()
    assert hass.states.get(MODULE_VOLTAGE_ID(hass)).state != STATE_UNAVAILABLE
