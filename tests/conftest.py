"""Pytest configuration for ha-uppcl-smart."""

from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _install_ha_stubs() -> None:
    """Install minimal Home Assistant stubs when running lightweight unit tests."""
    if "homeassistant" in sys.modules:
        return
    try:
        import homeassistant  # noqa: F401
    except ImportError:
        pass
    else:
        return

    def _module(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        sys.modules[name] = mod
        return mod

    _module("homeassistant")
    config_entries = _module("homeassistant.config_entries")
    config_entries.ConfigEntry = type(
        "ConfigEntry",
        (),
        {"__class_getitem__": classmethod(lambda cls, item: cls)},
    )

    const = _module("homeassistant.const")
    const.UnitOfEnergy = types.SimpleNamespace(KILO_WATT_HOUR="kWh")

    core = _module("homeassistant.core")
    core.HomeAssistant = type("HomeAssistant", (), {})

    exceptions = _module("homeassistant.exceptions")
    exceptions.ConfigEntryAuthFailed = type("ConfigEntryAuthFailed", (Exception,), {})
    exceptions.ConfigEntryNotReady = type("ConfigEntryNotReady", (Exception,), {})

    helpers = _module("homeassistant.helpers")
    aiohttp_client = _module("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_create_clientsession = lambda hass, **kwargs: None
    update_coordinator = _module("homeassistant.helpers.update_coordinator")
    update_coordinator.DataUpdateCoordinator = type(
        "DataUpdateCoordinator",
        (),
        {"__class_getitem__": classmethod(lambda cls, item: cls)},
    )
    update_coordinator.UpdateFailed = type("UpdateFailed", (Exception,), {})
    helpers.aiohttp_client = aiohttp_client
    helpers.update_coordinator = update_coordinator


_install_ha_stubs()
