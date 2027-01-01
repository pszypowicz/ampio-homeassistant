"""What the M-SERV reports about each CAN module."""

from collections.abc import Callable
import logging
from typing import TYPE_CHECKING

from ampio_mqtt import AmpioAdminClient, ModuleRemoved, ModuleUpdated, format_mac

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback

if TYPE_CHECKING:
    from .data import AmpioConfigEntry

_LOGGER = logging.getLogger(__name__)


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
        # The macs with a logged outage and no logged return. The library
        # drops every verdict to None when the state messages stop, which
        # neither ends an outage nor starts another.
        self._warned: set[int] = set()
        self._listeners: list[Callable[[int], None]] = []

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Read the rows, follow their changes, and return the stop."""
        if (admin := self._admin) is None:
            return lambda: None
        unsubscribe = admin.subscribe(
            self._module_event, of=(ModuleUpdated, ModuleRemoved)
        )
        self._async_read(admin)
        return unsubscribe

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
    def _async_read(self, admin: AmpioAdminClient) -> None:
        """Compare every row's ``online`` with what the last read held.

        The whole map is compared, because a mac reassigned on an existing
        row arrives as a ``ModuleUpdated`` that carries the new mac alone.
        """
        previous = self._online
        self._online = {module.mac: module.online for module in admin.modules.values()}
        # A mac that no row carries is forgotten, whatever its last verdict.
        self._warned &= self._online.keys()
        moved: list[int] = []
        for mac in previous.keys() | self._online.keys():
            old, new = previous.get(mac), self._online.get(mac)
            if old != new:
                self._async_changed(admin, mac, new)
                if (old is False) != (new is False):
                    moved.append(mac)
        # The listeners run after every changed module is handled, so one
        # that raises costs no other module its log line or its request.
        for mac in moved:
            for listener in list(self._listeners):
                listener(mac)

    @callback
    def _async_changed(
        self, admin: AmpioAdminClient, mac: int, new: bool | None
    ) -> None:
        """Log an outage or its end, and report a module that needs a sweep."""
        if new is False and mac not in self._warned:
            self._warned.add(mac)
            self._log(logging.WARNING, mac, "offline")
        elif new is True and mac in self._warned:
            self._warned.remove(mac)
            self._log(logging.INFO, mac, "online again")
        if new is True and mac not in admin.capabilities:
            self._on_return(mac)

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
