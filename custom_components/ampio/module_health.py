"""What the M-SERV reports about each CAN module."""

from collections.abc import Callable
from datetime import datetime
from functools import partial
import logging
from typing import TYPE_CHECKING

from ampio_mqtt import (
    AmpioAdminClient,
    AmpioModule,
    AvailabilityChanged,
    ModuleRemoved,
    ModuleUpdated,
    format_mac,
)

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN, MODULE_OFFLINE_ISSUE_PREFIX, NOTICE_DELAY

if TYPE_CHECKING:
    from .data import AmpioConfigEntry

_LOGGER = logging.getLogger(__name__)


def _issue_id(mac: int) -> str:
    """The id of the offline repair of the module on ``mac``."""
    return f"{MODULE_OFFLINE_ISSUE_PREFIX}{format_mac(mac)}"


class ModuleHealth:
    """What the M-SERV reports about each CAN module.

    The module catalogue answers the administrator login alone, so with no
    admin client this subscribes to nothing and no module reads as offline.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: AmpioConfigEntry,
        admin: AmpioAdminClient | None,
        on_return: Callable[[int], None],
    ) -> None:
        """Hold no verdict until ``async_start`` reads the rows.

        ``on_return`` gets the mac of each module that starts running with no
        capability entry.
        """
        self._hass = hass
        self._entry = entry
        self._admin = admin
        self._on_return = on_return
        # ``online`` by override mac, as of the last module event.
        self._online: dict[int, bool | None] = {}
        # Each module with a logged outage and no logged return, by override
        # mac, with its ``last_seen`` from when ``online`` last became False.
        self._outages: dict[int, float | None] = {}
        self._listeners: list[Callable[[int], None]] = []
        # The cancel of each running notice time, by override mac.
        self._timers: dict[int, CALLBACK_TYPE] = {}

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Read the rows, follow their changes, and return the stop.

        An offline notice of an earlier run stays only while a row carries
        its mac and that row is not running. The stop leaves the notices.
        """
        if (admin := self._admin) is None:
            # No module state is served, so no notice could end itself.
            self._async_clear_notices(keep=set())
            return lambda: None
        # The read below clears the notice of a row that is running.
        self._async_clear_notices(
            keep={_issue_id(module.mac) for module in admin.modules.values()}
        )
        unsubscribe_modules = admin.subscribe(
            self._module_event, of=(ModuleUpdated, ModuleRemoved)
        )
        unsubscribe_availability = admin.subscribe(
            self._availability_changed, of=AvailabilityChanged
        )
        self._async_read(admin)

        @callback
        def _stop() -> None:
            unsubscribe_modules()
            unsubscribe_availability()
            self._async_cancel_timers()

        return _stop

    @callback
    def async_listen(self, listener: Callable[[int], None]) -> CALLBACK_TYPE:
        """Call ``listener`` with a mac when ``is_offline`` of it changes."""
        self._listeners.append(listener)

        @callback
        def _remove() -> None:
            self._listeners.remove(listener)

        return _remove

    def is_offline(self, mac: int) -> bool:
        """Whether the M-SERV reports the module on ``mac`` as offline.

        No verdict and no row both read as not offline.
        """
        return self._online.get(mac) is False

    @callback
    def _module_event(self, event: ModuleUpdated | ModuleRemoved) -> None:
        """Read the rows again, whichever module the event names."""
        if (admin := self._admin) is not None:
            self._async_read(admin)

    @callback
    def _availability_changed(self, event: AvailabilityChanged) -> None:
        """Count the notice time only while the connection stands."""
        if not event.available:
            self._async_cancel_timers()
            return
        for mac, online in self._online.items():
            if online is False:
                self._async_start_timer(mac)

    @callback
    def _async_read(self, admin: AmpioAdminClient) -> None:
        """Compare every row's ``online`` with what the last read held.

        The whole map is compared, because a mac reassigned on an existing
        row arrives as a ``ModuleUpdated`` that carries the new mac alone.
        """
        previous = self._online
        rows = {module.mac: module for module in admin.modules.values()}
        self._online = {mac: module.online for mac, module in rows.items()}
        # A mac that no row carries is forgotten, whatever its last verdict.
        for mac in self._outages.keys() - rows.keys():
            del self._outages[mac]
        # A row with no verdict that leaves the catalogue changes no
        # ``online``, so its notice is cleared here.
        for mac in previous.keys() - self._online.keys():
            ir.async_delete_issue(self._hass, DOMAIN, _issue_id(mac))
        moved: list[int] = []
        for mac in previous.keys() | self._online.keys():
            old, new = previous.get(mac), self._online.get(mac)
            if old != new:
                self._async_changed(admin, mac, rows.get(mac))
                if (old is False) != (new is False):
                    moved.append(mac)
        # Every row is asked, because a message moves ``last_seen`` and leaves
        # ``online`` as it is.
        for mac, module in rows.items():
            if self._has_answered(module):
                self._async_end_outage(mac)
        # No later event repeats a listener call, so one that raises must not
        # cost the entities after it their state write.
        for mac in moved:
            for listener in list(self._listeners):
                try:
                    listener(mac)
                except Exception:
                    _LOGGER.exception("Ampio module listener raised")

    @callback
    def _async_changed(
        self, admin: AmpioAdminClient, mac: int, module: AmpioModule | None
    ) -> None:
        """Log an outage, time its notice, and report a needed sweep."""
        if module is not None and module.online is False:
            self._async_start_timer(mac)
            if mac not in self._outages:
                self._log(logging.WARNING, mac, "offline")
            self._outages[mac] = module.last_seen
            return
        self._async_cancel_timer(mac)
        if module is not None and module.online and mac not in admin.capabilities:
            self._on_return(mac)

    def _has_answered(self, module: AmpioModule) -> bool:
        """Whether the module runs, or sent a message after it went offline.

        The library gives no verdict on a module that sends while the state
        messages leave it out. It also drops every verdict when those messages
        stop, which neither ends an outage nor starts another.
        """
        if module.online is None:
            return module.last_seen not in (None, self._outages.get(module.mac))
        return module.online

    @callback
    def _async_end_outage(self, mac: int) -> None:
        """Delete the notice of the module on ``mac``, and log its return."""
        ir.async_delete_issue(self._hass, DOMAIN, _issue_id(mac))
        if mac in self._outages:
            del self._outages[mac]
            self._log(logging.INFO, mac, "online again")

    @callback
    def _log(self, level: int, mac: int, change: str) -> None:
        """Write one line that names the module on ``mac``."""
        module = self._entry.runtime_data.module_row_for(mac)
        name = module.nazwa_urzadzenia if module else None
        _LOGGER.log(
            level,
            "Ampio module %s (%s) is %s",
            name or "without a name",
            format_mac(mac),
            change,
        )

    @callback
    def _async_start_timer(self, mac: int) -> None:
        """Time the notice of the module on ``mac``, unless its time runs."""
        if mac not in self._timers:
            self._timers[mac] = async_call_later(
                self._hass, NOTICE_DELAY, partial(self._async_raise_notice, mac)
            )

    @callback
    def _async_cancel_timer(self, mac: int) -> None:
        """Stop the notice time of the module on ``mac``."""
        if cancel := self._timers.pop(mac, None):
            cancel()

    @callback
    def _async_cancel_timers(self) -> None:
        """Stop every notice time."""
        for mac in list(self._timers):
            self._async_cancel_timer(mac)

    @callback
    def _async_clear_notices(self, keep: set[str]) -> None:
        """Delete the offline notices whose ids are not in ``keep``."""
        for domain, issue_id in list(ir.async_get(self._hass).issues):
            if (
                domain == DOMAIN
                and issue_id.startswith(MODULE_OFFLINE_ISSUE_PREFIX)
                and issue_id not in keep
            ):
                ir.async_delete_issue(self._hass, DOMAIN, issue_id)

    @callback
    def _async_raise_notice(self, mac: int, now: datetime) -> None:
        """Name the module on ``mac`` and its objects in a repair."""
        del self._timers[mac]
        data = self._entry.runtime_data
        module = data.module_row_for(mac)
        address = format_mac(mac)
        placeholders = {
            "name": (module and (module.nazwa_urzadzenia or module.model)) or address,
            "mac": address,
        }
        lines: list[str] = []
        for obj in data.client.objects.values():
            if obj.address.mac == mac:
                line = f"- {obj.name or f'#{obj.id}'}"
                room = data.rooms.get(obj.id)
                lines.append(f"{line}, {room}" if room else line)
        translation_key = "module_offline_no_objects"
        if lines:
            translation_key = "module_offline"
            placeholders["objects"] = "\n".join(sorted(lines, key=str.casefold))
        # This issue must stay non-persistent. Home Assistant writes the
        # placeholders of a persistent issue to the diagnostics download,
        # and these carry module, object, and room names.
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            _issue_id(mac),
            config_entry_id=self._entry.entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
            translation_placeholders=placeholders,
        )
