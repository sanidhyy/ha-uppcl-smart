"""Diagnostics support for UPPCL Smart Meter."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import UppclConfigEntry
from .const import REDACT_KEYS


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: UppclConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostics and endpoint probe summaries."""
    coordinator = entry.runtime_data
    snapshot = coordinator.data

    return {
        "entry": async_redact_data(dict(entry.data), REDACT_KEYS),
        "connection_type": coordinator.connection_type,
        "site": async_redact_data(coordinator.site, REDACT_KEYS),
        "probes": [asdict(probe) for probe in (snapshot.probes if snapshot else [])],
        "daily_series_count": len(snapshot.daily_series) if snapshot else 0,
        "latest_day": (
            asdict(snapshot.latest_day) if snapshot and snapshot.latest_day else None
        ),
        "appliances_detected": (
            sorted(snapshot.appliances_kwh) if snapshot else []
        ),
    }
