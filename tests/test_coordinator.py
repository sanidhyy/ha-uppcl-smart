"""Unit tests for UPPCL SMART parsing and diagnostics helpers."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import frame

from custom_components.uppcl_smart.api import UppclApiClient
from custom_components.uppcl_smart.const import (
    CONF_COOKIE,
    CONF_IMPORT_RATE,
    CONF_SESSION_EXPIRES_AT,
    REDACT_KEYS,
)
from custom_components.uppcl_smart.coordinator import (
    UppclDataCoordinator,
    _compute_cost,
    _compute_net_cost,
    _extract_appliances,
    _extract_budget_value,
    _parse_date,
    _parse_downtime,
    _parse_solar_trend,
    _slugify,
    parse_daily_rows,
)


async def test_cookie_refresh_keeps_the_active_coordinator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Persist refreshed cookies without reloading or overwriting reauthentication."""
    hass = HomeAssistant(str(tmp_path))
    monkeypatch.setattr(frame, "report_usage", Mock())
    entry = Mock(spec=ConfigEntry)
    entry.entry_id = "test-entry"
    entry.data = {CONF_COOKIE: "old"}
    entry.options = {}
    hass.config_entries = Mock()
    hass.config_entries.async_reload = AsyncMock()

    def update_entry(config_entry: ConfigEntry, *, data: dict) -> None:
        config_entry.data = data

    hass.config_entries.async_update_entry.side_effect = update_entry
    coordinator = UppclDataCoordinator(hass, entry, Mock(spec=UppclApiClient), {})

    await coordinator.async_persist_session("refreshed", 1234)
    await coordinator.async_reload_on_entry_change(hass, entry)
    assert entry.data == {CONF_COOKIE: "refreshed", CONF_SESSION_EXPIRES_AT: 1234}
    hass.config_entries.async_reload.assert_not_awaited()

    entry.options = {CONF_IMPORT_RATE: 6}
    await coordinator.async_reload_on_entry_change(hass, entry)
    hass.config_entries.async_reload.assert_awaited_once_with(entry.entry_id)
    hass.config_entries.async_reload.reset_mock()
    entry.options = {}

    entry.data = {CONF_COOKIE: "signed-in"}
    await coordinator.async_persist_session("stale-cookie", 1235)
    await coordinator.async_reload_on_entry_change(hass, entry)
    assert entry.data == {CONF_COOKIE: "signed-in"}
    hass.config_entries.async_reload.assert_awaited_once_with(entry.entry_id)


# Redacted sample matching the verified MVVNL/Polaris daily payload shape.
SAMPLE_DAILY_ROWS = [
    {
        "energyImportKWH": {
            "unit": "kwh",
            "value": 3.354,
            "measureTime": "2026-11-06T00:00:00",
        },
        "energyImportKVAH": {
            "unit": "kvah",
            "value": 3.414,
            "measureTime": "2026-11-06T00:00:00",
        },
        "energyExportKWH": {
            "unit": "kwh",
            "value": 9.957,
            "measureTime": "2026-11-06T00:00:00",
        },
        "energyExportKVAH": {
            "unit": "kvah",
            "value": 9.98,
            "measureTime": "2026-11-06T00:00:00",
        },
        "power": {"unit": "KW", "value": 2.25, "measureTime": "2026-11-06T00:00:00"},
        "powerKVA": {
            "unit": "KVA",
            "value": 2.25,
            "measureTime": "2026-11-06T00:00:00",
        },
    },
    {
        "energyImportKWH": {
            "unit": "kwh",
            "value": 4.441,
            "measureTime": "2026-11-08T00:00:00",
        },
        "energyImportKVAH": {
            "unit": "kvah",
            "value": 4.517,
            "measureTime": "2026-11-08T00:00:00",
        },
        "energyExportKWH": {
            "unit": "kwh",
            "value": 8.57,
            "measureTime": "2026-11-08T00:00:00",
        },
        "energyExportKVAH": {
            "unit": "kvah",
            "value": 8.612,
            "measureTime": "2026-11-08T00:00:00",
        },
        "power": {"unit": "KW", "value": 2.25, "measureTime": "2026-11-08T00:00:00"},
        "powerKVA": {
            "unit": "KVA",
            "value": 2.25,
            "measureTime": "2026-11-08T00:00:00",
        },
    },
    # Duplicate day should replace earlier row cleanly.
    {
        "energyImportKWH": {
            "unit": "kwh",
            "value": 5.346,
            "measureTime": "2026-11-09T00:00:00",
        },
        "energyImportKVAH": {
            "unit": "kvah",
            "value": 5.477,
            "measureTime": "2026-11-09T00:00:00",
        },
        "energyExportKWH": {
            "unit": "kwh",
            "value": 9.725,
            "measureTime": "2026-11-09T00:00:00",
        },
        "energyExportKVAH": {
            "unit": "kvah",
            "value": 9.751,
            "measureTime": "2026-11-09T00:00:00",
        },
        "power": {"unit": "KW", "value": 2.25, "measureTime": "2026-11-09T00:00:00"},
        "powerKVA": {
            "unit": "KVA",
            "value": 2.25,
            "measureTime": "2026-11-09T00:00:00",
        },
    },
]


def test_parse_daily_rows_and_derived_metrics() -> None:
    """Parse bidirectional daily rows and derive net energy and power factor."""
    points = parse_daily_rows(list(reversed(SAMPLE_DAILY_ROWS)))
    assert [p.day for p in points] == [
        date(2026, 11, 6),
        date(2026, 11, 8),
        date(2026, 11, 9),
    ]
    first = points[0]
    assert first.import_kwh == 3.354
    assert first.export_kwh == 9.957
    assert first.net_kwh == round(3.354 - 9.957, 3)
    assert first.net_kvah == round(3.414 - 9.98, 3)
    assert first.import_pf == round(3.354 / 3.414, 3)
    assert first.export_pf == round(9.957 / 9.98, 3)
    assert first.power_kw == 2.25
    assert first.power_kva == 2.25


@pytest.mark.parametrize(
    "value", [float("nan"), "NaN", float("inf"), "-Infinity", {"value": "NaN"}]
)
def test_parse_daily_rows_rejects_nonfinite_power_factor(value: object) -> None:
    """Treat non-finite power factors as missing while keeping valid metrics."""
    row = {
        "date": "2026-11-08",
        "powerFactor": value,
        "energyImportKWH": {"value": "1,234.5"},
        "energyExportKWH": {"value": 0},
    }
    (point,) = parse_daily_rows([row])
    assert point.power_factor is None
    assert point.import_kwh == 1234.5
    assert point.export_kwh == 0.0


def test_parse_date_formats() -> None:
    """Parse ISO and billing human date formats."""
    assert _parse_date("2026-11-08T00:00:00") == date(2026, 11, 8)
    assert _parse_date("03 Jun 2026") == date(2026, 6, 3)
    assert _parse_date("") is None


def test_helper_parsers() -> None:
    """Optional endpoint parsers handle both populated and empty payloads."""
    assert _extract_budget_value([{"monthlyBudget": "1500"}]) == 1500.0
    assert _extract_budget_value([]) is None

    assert _extract_appliances({"ac": 12.5, "fridge": 0, "_id": "skip"}) == {"ac": 12.5}
    assert _extract_appliances([]) == {}

    assert _parse_downtime({"isActive": True, "message": "Planned maintenance"}) == (
        True,
        "Planned maintenance",
    )
    assert _parse_downtime(None) == (False, None)

    trend = [{"energyExportKWH": 6.1}, {"energyExportKWH": 8.57}]
    assert _parse_solar_trend(trend) == (2, 8.57)
    assert _parse_solar_trend([]) == (0, None)

    assert _slugify("PO10-DEMO") == "po10_demo"
    assert {
        "cookie",
        "authorization",
        "connectionId",
        "deviceId",
        "userId",
    } <= REDACT_KEYS


def test_cost_helpers() -> None:
    """Tariff helpers return None when disabled and round cleanly when enabled."""
    assert _compute_cost(3.814, 0.0) is None
    assert _compute_cost(None, 6.5) is None
    assert _compute_cost(3.814, 6.5) == 24.79
    assert _compute_cost(3.126, 6.5) == 20.32
    assert _compute_net_cost(24.79, 20.32) == 4.47
    assert _compute_net_cost(None, 20.32) == -20.32
    assert _compute_net_cost(None, None) is None
