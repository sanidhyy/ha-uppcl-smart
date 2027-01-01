"""Data coordinator and payload parsing for UPPCL Smart Meter."""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    EndpointProbe,
    UppclApiClient,
    UppclApiKeyError,
    UppclAuthError,
    UppclError,
)
from .const import (
    AGGREGATE_LOOKBACK_DAYS,
    CONF_COOKIE,
    CONF_EXPORT_RATE,
    CONF_IMPORT_RATE,
    CONF_SESSION_EXPIRES_AT,
    DOMAIN,
    IST,
    UPDATE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)


def _to_float(value: Any) -> float | None:
    """Convert finite numeric API values to float."""
    if isinstance(value, dict):
        return _to_float(value.get("value"))
    if isinstance(value, str):
        value = value.strip().replace(",", "")
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _parse_date(value: Any) -> date | None:
    """Parse ISO or ``DD Mon YYYY`` date strings."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    for fmt in ("%d %b %Y", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _extract_measure_date(row: dict[str, Any]) -> date | None:
    """Extract the day date from any metric entry in an eventsummary row."""
    for key in (
        "energyImportKWH",
        "energyExportKWH",
        "energyImportKVAH",
        "energyExportKVAH",
        "power",
        "powerKVA",
    ):
        metric = row.get(key)
        if isinstance(metric, dict):
            parsed = _parse_date(metric.get("measureTime"))
            if parsed is not None:
                return parsed
    return _parse_date(row.get("measureTime") or row.get("date"))


def _compute_pf(kwh: float | None, kvah: float | None) -> float | None:
    """Compute derived power factor kWh / kVAh clamped to [0, 1]."""
    if kwh is None or kvah is None or kvah <= 0 or kwh < 0:
        return None
    return round(min(1.0, kwh / kvah), 3)


def _slugify(value: str) -> str:
    """Normalize an identifier for Recorder external statistic IDs."""
    slug = re.sub(r"[^a-z0-9_]+", "_", value.lower()).strip("_")
    return slug or "meter"


@dataclass(slots=True)
class DailyEnergyPoint:
    """One day of bidirectional smart-meter energy telemetry."""

    day: date
    import_kwh: float | None = None
    import_kvah: float | None = None
    export_kwh: float | None = None
    export_kvah: float | None = None
    power_kw: float | None = None
    power_kva: float | None = None
    power_factor: float | None = None
    voltage: float | None = None

    @property
    def net_kwh(self) -> float | None:
        """Return net grid energy (import - export); negative means net exporter."""
        if self.import_kwh is None or self.export_kwh is None:
            return None
        return round(self.import_kwh - self.export_kwh, 3)

    @property
    def net_kvah(self) -> float | None:
        """Return net apparent energy (import - export)."""
        if self.import_kvah is None or self.export_kvah is None:
            return None
        return round(self.import_kvah - self.export_kvah, 3)

    @property
    def import_pf(self) -> float | None:
        """Return derived import power factor (kWh / kVAh)."""
        return _compute_pf(self.import_kwh, self.import_kvah)

    @property
    def export_pf(self) -> float | None:
        """Return derived export power factor (kWh / kVAh)."""
        return _compute_pf(self.export_kwh, self.export_kvah)


@dataclass(slots=True)
class BillingSummary:
    """Billing and balance data across prepaid and postpaid connections."""

    prepaid_balance: float | None = None
    outstanding_balance: float | None = None
    latest_daily_charge: float | None = None
    latest_daily_closing_balance: float | None = None
    latest_invoice_amount: float | None = None
    latest_invoice_date: date | None = None
    latest_due_date: date | None = None
    latest_invoice_paid_amount: float | None = None
    latest_invoice_paid_date: date | None = None
    invoice_count: int = 0
    latest_payment_amount: float | None = None
    latest_payment_date: date | None = None
    latest_payment_status: str | None = None
    latest_payment_channel: str | None = None
    usage_budget: float | None = None


@dataclass(slots=True)
class UppclSnapshot:
    """Complete parsed snapshot returned by one coordinator refresh."""

    site: dict[str, Any]
    connection_type: str
    daily_series: list[DailyEnergyPoint] = field(default_factory=list)
    latest_day: DailyEnergyPoint | None = None
    month_import_kwh: float | None = None
    month_import_kvah: float | None = None
    month_export_kwh: float | None = None
    month_export_kvah: float | None = None
    month_net_kwh: float | None = None
    month_net_kvah: float | None = None
    month_missing_days: int = 0
    month_avg_consumption: float | None = None
    month_max_consumption: float | None = None
    month_max_power: float | None = None
    year_import_kwh: float | None = None
    year_import_kvah: float | None = None
    year_export_kwh: float | None = None
    year_export_kvah: float | None = None
    year_net_kwh: float | None = None
    year_net_kvah: float | None = None
    year_latest_power_factor: float | None = None
    last_month_import_kwh: float | None = None
    last_month_export_kwh: float | None = None
    last_month_net_kwh: float | None = None
    last_month_power_factor: float | None = None
    last_month_date: date | None = None
    import_rate: float = 0.0
    export_rate: float = 0.0
    currency: str = "INR"
    latest_import_cost: float | None = None
    latest_export_credit: float | None = None
    latest_net_cost: float | None = None
    month_import_cost: float | None = None
    month_export_credit: float | None = None
    month_net_cost: float | None = None
    year_import_cost: float | None = None
    year_export_credit: float | None = None
    year_net_cost: float | None = None
    best_export_day_kwh: float | None = None
    best_export_day_date: date | None = None
    highest_import_day_kwh: float | None = None
    highest_import_day_date: date | None = None
    solar_trend_count: int = 0
    solar_trend_latest: float | None = None
    billing: BillingSummary = field(default_factory=BillingSummary)
    alarm_count: int | None = None
    latest_alarm: str | None = None
    alert_count: int | None = None
    open_ticket_count: int | None = None
    announcement_count: int | None = None
    active_downtime: bool | None = None
    downtime_message: str | None = None
    appliances_kwh: dict[str, float] = field(default_factory=dict)
    probes: list[EndpointProbe] = field(default_factory=list)
    session_expires_at: float | None = None


def parse_daily_rows(rows: list[dict[str, Any]]) -> list[DailyEnergyPoint]:
    """Parse and deduplicate eventsummary daily rows sorted ascending by date."""
    by_day: dict[date, DailyEnergyPoint] = {}
    for row in rows:
        day = _extract_measure_date(row)
        if day is None:
            continue
        by_day[day] = DailyEnergyPoint(
            day=day,
            import_kwh=_to_float(row.get("energyImportKWH")),
            import_kvah=_to_float(row.get("energyImportKVAH")),
            export_kwh=_to_float(row.get("energyExportKWH")),
            export_kvah=_to_float(row.get("energyExportKVAH")),
            power_kw=_to_float(row.get("power")),
            power_kva=_to_float(row.get("powerKVA")),
            power_factor=_to_float(row.get("powerFactor")),
            voltage=_to_float(row.get("voltage")),
        )
    return [by_day[d] for d in sorted(by_day)]


def _compute_cost(kwh: float | None, rate: float) -> float | None:
    """Multiply kWh by tariff rate when rate is positive."""
    if kwh is None or rate <= 0:
        return None
    return round(kwh * rate, 2)


def _compute_net_cost(
    import_cost: float | None, export_credit: float | None
) -> float | None:
    """Compute net cost (import_cost - export_credit) when either side exists."""
    if import_cost is None and export_credit is None:
        return None
    return round((import_cost or 0.0) - (export_credit or 0.0), 2)


def _sum_optional(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    if not present:
        return None
    return round(sum(present), 3)


def _extract_budget_value(raw: Any) -> float | None:
    if isinstance(raw, list) and raw and isinstance(raw[0], dict):
        raw = raw[0]
    if isinstance(raw, dict):
        for key in ("budget", "amount", "limit", "threshold", "value", "monthlyBudget"):
            val = _to_float(raw.get(key))
            if val is not None:
                return val
    return None


def _extract_appliances(raw: Any) -> dict[str, float]:
    """Extract non-empty appliance breakdown values (kWh) from dadata/v2/search."""
    result: dict[str, float] = {}
    if isinstance(raw, list) and raw and isinstance(raw[0], dict):
        raw = raw[0]
    if not isinstance(raw, dict):
        return result
    nested = raw.get("appliances") if isinstance(raw.get("appliances"), dict) else raw
    if not isinstance(nested, dict):
        return result
    for key, val in nested.items():
        if key in ("_id", "deviceId", "tenantId", "fromDate", "toDate", "compare"):
            continue
        num = _to_float(val)
        if num is not None and num > 0:
            result[str(key)] = round(num, 3)
    return result


def _parse_downtime(raw: Any) -> tuple[bool, str | None]:
    if not raw:
        return False, None
    if isinstance(raw, list):
        item = raw[0] if raw else None
    elif isinstance(raw, dict):
        item = raw
    else:
        return False, None
    if not isinstance(item, dict) or not item:
        return False, None
    message = item.get("message") or item.get("title") or item.get("description")
    active = item.get("isActive", True)
    return bool(active and (message or item)), str(message) if message else None


def _parse_solar_trend(raw: Any) -> tuple[int, float | None]:
    if not isinstance(raw, list) or not raw:
        return 0, None
    latest_val: float | None = None
    for item in reversed(raw):
        if isinstance(item, dict):
            for key in ("energyExportKWH", "export", "value", "solar", "kwh"):
                val = _to_float(item.get(key))
                if val is not None:
                    latest_val = round(val, 3)
                    break
            if latest_val is not None:
                break
        else:
            val = _to_float(item)
            if val is not None:
                latest_val = round(val, 3)
                break
    return len(raw), latest_val


class UppclDataCoordinator(DataUpdateCoordinator[UppclSnapshot]):
    """Coordinate polling and external statistics import for UPPCL SMART."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: UppclApiClient,
        site: dict[str, Any],
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.entry = entry
        self._entry_data = dict(entry.data)
        self._entry_options = dict(entry.options)
        self.client = client
        self.site = site
        self.connection_id = str(
            site.get("connectionId") or site.get("name") or site.get("code") or ""
        )
        self.device_id = str(site.get("deviceId") or "")
        self.tenant_id = str(site.get("tenantId") or "")
        # Keep the portal's tenantid header UUID (DEFAULT_TENANT_CODE unless
        # explicitly overridden by the user). site["tenantCode"] is a separate
        # backend identifier and causes HTTP 401 Invalid token in headers.
        self.tenant_code = client.tenant_code
        self.user_id = str(site.get("userId") or "")
        self.connection_type = str(site.get("connectionType") or "unknown").lower()
        self._stat_slug = _slugify(self.connection_id or self.device_id or "meter")

    def stat_id(self, metric: str) -> str:
        """Return the external Recorder statistic ID for a metric."""
        return f"{DOMAIN}:{self._stat_slug}_{metric}"

    async def async_reload_on_entry_change(
        self, hass: HomeAssistant, entry: ConfigEntry
    ) -> None:
        """Reload for options and reauthentication, skipping internal cookie writes."""
        if entry.options != self._entry_options or entry.data != self._entry_data:
            await hass.config_entries.async_reload(entry.entry_id)

    async def async_persist_session(
        self, cookie_header: str, expires_at: float | None
    ) -> None:
        """Persist refreshed cookies and expiry back to the config entry."""
        if self.entry.data != self._entry_data:
            # An in-flight request can finish after reauthentication updates the entry.
            return
        new_data = dict(self._entry_data)
        new_data[CONF_COOKIE] = cookie_header
        if expires_at is not None:
            new_data[CONF_SESSION_EXPIRES_AT] = expires_at
        if new_data != self._entry_data:
            self._entry_data = new_data
            self.hass.config_entries.async_update_entry(self.entry, data=new_data)

    async def _async_update_data(self) -> UppclSnapshot:
        """Fetch the latest UPPCL SMART telemetry and billing data."""
        probes: list[EndpointProbe] = []
        now = datetime.now(IST)
        today = now.date()

        try:
            await self.client.async_ensure_fresh_session()

            # Refresh site record gracefully in case sanctioned load/type changed.
            if self.user_id:
                try:
                    sites = await self.client.async_get_sites(self.user_id)
                except (UppclApiKeyError, UppclAuthError):
                    raise
                except UppclError:
                    sites = []
                for candidate in sites:
                    cand_id = str(
                        candidate.get("connectionId") or candidate.get("name") or ""
                    )
                    if cand_id and cand_id == self.connection_id:
                        self.site = candidate
                        self.connection_type = str(
                            candidate.get("connectionType") or self.connection_type
                        ).lower()
                        break

            if not self.device_id:
                raise UpdateFailed("UPPCL site record is missing deviceId")

            # Daily aggregate (~145 days) for history + external statistics backfill.
            agg_start = now - timedelta(days=AGGREGATE_LOOKBACK_DAYS)
            agg_rows, p = await self.client.async_get_eventsummary_aggregate(
                self.device_id, agg_start, now
            )
            probes.append(p)

            # Current month daily series (ensures freshest month rows).
            month_rows, p = await self.client.async_get_eventsummary_month(
                self.device_id, today.year, today.month
            )
            probes.append(p)

            daily_series = parse_daily_rows([*agg_rows, *month_rows])
            latest_day = daily_series[-1] if daily_series else None

            # Monthly rollups for the current year.
            year_rows_raw, p = await self.client.async_get_eventsummary_year(
                self.device_id, today.year
            )
            probes.append(p)
            year_rows = parse_daily_rows(year_rows_raw)

            # Monthly average/max consumption and peak power.
            agg_summary, p = await self.client.async_get_consumption_aggregation(
                self.device_id, today.year, today.month
            )
            probes.append(p)

            # Solar trend.
            solar_raw, p = await self.client.async_get_solar_trend(
                self.tenant_id, self.device_id
            )
            probes.append(p)
            solar_count, solar_latest = _parse_solar_trend(solar_raw)

            # Billing & balance (branch on prepaid vs postpaid).
            # Note: bill/search, bill/billHistory, and payment/v2/search now
            # require encrypted request payloads on UPPCL's portal (HTTP 400),
            # so only the live JSON balance endpoints are polled here.
            billing = BillingSummary()
            if self.connection_type == "prepaid":
                pre_raw, p = await self.client.async_get_prepaid_balance(
                    self.connection_id
                )
                probes.append(p)
                if isinstance(pre_raw, dict):
                    billing.prepaid_balance = _to_float(
                        pre_raw.get("prepaidBalance")
                        or pre_raw.get("balance")
                        or pre_raw.get("amount")
                    )
            else:
                out_raw, p = await self.client.async_get_outstanding_balance(
                    self.connection_id, self.tenant_id
                )
                probes.append(p)
                if isinstance(out_raw, dict):
                    billing.outstanding_balance = _to_float(
                        out_raw.get("outstandingAmount") or out_raw.get("amount")
                    )

            # Budget.
            budget_raw, p = await self.client.async_get_budget(
                self.connection_id, self.tenant_id
            )
            probes.append(p)
            billing.usage_budget = _extract_budget_value(budget_raw)

            # Alarms, alerts, tickets.
            alarms, p = await self.client.async_get_alarms(
                self.connection_id,
                self.tenant_id,
                now - timedelta(days=30),
                now,
            )
            probes.append(p)
            alarm_count = len(alarms) if p.ok else None
            latest_alarm: str | None = None
            if alarms:
                msg = alarms[-1].get("message") or alarms[-1].get("title")
                latest_alarm = str(msg) if msg else None

            alert_count: int | None = None
            open_ticket_count: int | None = None
            if self.user_id:
                alerts, p = await self.client.async_get_alerts(
                    self.user_id, now - timedelta(days=30), now
                )
                probes.append(p)
                alert_count = len(alerts) if p.ok else None

                tickets, p = await self.client.async_get_tickets(self.user_id)
                probes.append(p)
                open_ticket_count = len(tickets) if p.ok else None

            # Appliance disaggregation.
            appliances_raw, p = await self.client.async_get_appliances(
                self.device_id,
                self.tenant_id,
                now - timedelta(days=7),
                now,
            )
            probes.append(p)
            appliances_kwh = _extract_appliances(appliances_raw)

            # Downtime & announcements.
            downtime_raw, p = await self.client.async_get_downtime_announcement()
            probes.append(p)
            active_downtime, downtime_message = (
                _parse_downtime(downtime_raw) if p.ok else (None, None)
            )

            announcements, p = await self.client.async_get_landing_announcements(
                self.tenant_id
            )
            probes.append(p)
            announcement_count = len(announcements) if p.ok else None

        except UppclAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except UppclError as err:
            raise UpdateFailed(str(err)) from err

        if not any(probe.ok for probe in probes):
            raise UpdateFailed("No UPPCL data endpoints responded successfully")

        # Current-month rollups from daily series.
        current_month_points = [
            pt
            for pt in daily_series
            if pt.day.year == today.year and pt.day.month == today.month
        ]
        expected_days = max(0, today.day - 1)
        recorded_before_today = {
            pt.day for pt in current_month_points if pt.day < today
        }
        month_missing_days = max(0, expected_days - len(recorded_before_today))

        month_import_kwh = _sum_optional([p.import_kwh for p in current_month_points])
        month_import_kvah = _sum_optional([p.import_kvah for p in current_month_points])
        month_export_kwh = _sum_optional([p.export_kwh for p in current_month_points])
        month_export_kvah = _sum_optional([p.export_kvah for p in current_month_points])
        month_net_kwh = (
            round(month_import_kwh - month_export_kwh, 3)
            if month_import_kwh is not None and month_export_kwh is not None
            else None
        )
        month_net_kvah = (
            round(month_import_kvah - month_export_kvah, 3)
            if month_import_kvah is not None and month_export_kvah is not None
            else None
        )

        # Year-to-date rollups from monthly series (plus current month when not
        # yet closed/rolled into UPPCL's groupBy=year response).
        year_months = {(p.day.year, p.day.month) for p in year_rows}
        include_current_month = (today.year, today.month) not in year_months
        year_import_kwh = _sum_optional(
            [
                *[p.import_kwh for p in year_rows],
                *([month_import_kwh] if include_current_month else []),
            ]
        )
        year_import_kvah = _sum_optional(
            [
                *[p.import_kvah for p in year_rows],
                *([month_import_kvah] if include_current_month else []),
            ]
        )
        year_export_kwh = _sum_optional(
            [
                *[p.export_kwh for p in year_rows],
                *([month_export_kwh] if include_current_month else []),
            ]
        )
        year_export_kvah = _sum_optional(
            [
                *[p.export_kvah for p in year_rows],
                *([month_export_kvah] if include_current_month else []),
            ]
        )
        year_net_kwh = (
            round(year_import_kwh - year_export_kwh, 3)
            if year_import_kwh is not None and year_export_kwh is not None
            else None
        )
        year_net_kvah = (
            round(year_import_kvah - year_export_kvah, 3)
            if year_import_kvah is not None and year_export_kvah is not None
            else None
        )
        year_pf_values = [
            pt.power_factor for pt in year_rows if pt.power_factor is not None
        ]
        year_latest_pf = year_pf_values[-1] if year_pf_values else None

        # Latest completed month from groupBy=year response (zero extra calls).
        prev_month_candidates = [
            pt
            for pt in year_rows
            if (pt.day.year, pt.day.month) < (today.year, today.month)
        ]
        last_month_pt = prev_month_candidates[-1] if prev_month_candidates else None

        # Optional tariff-based estimated costs.
        import_rate = float(self.entry.options.get(CONF_IMPORT_RATE, 0.0) or 0.0)
        export_rate = float(self.entry.options.get(CONF_EXPORT_RATE, 0.0) or 0.0)
        currency = str(getattr(self.hass.config, "currency", None) or "INR")
        latest_import_cost = _compute_cost(
            latest_day.import_kwh if latest_day else None, import_rate
        )
        latest_export_credit = _compute_cost(
            latest_day.export_kwh if latest_day else None, export_rate
        )
        month_import_cost = _compute_cost(month_import_kwh, import_rate)
        month_export_credit = _compute_cost(month_export_kwh, export_rate)
        year_import_cost = _compute_cost(year_import_kwh, import_rate)
        year_export_credit = _compute_cost(year_export_kwh, export_rate)

        # Best export & highest import days in the fetched daily window.
        best_export_pt = max(
            (p for p in daily_series if p.export_kwh is not None),
            key=lambda p: p.export_kwh or 0.0,
            default=None,
        )
        high_import_pt = max(
            (p for p in daily_series if p.import_kwh is not None),
            key=lambda p: p.import_kwh or 0.0,
            default=None,
        )

        snapshot = UppclSnapshot(
            site=self.site,
            connection_type=self.connection_type,
            daily_series=daily_series,
            latest_day=latest_day,
            month_import_kwh=month_import_kwh,
            month_import_kvah=month_import_kvah,
            month_export_kwh=month_export_kwh,
            month_export_kvah=month_export_kvah,
            month_net_kwh=month_net_kwh,
            month_net_kvah=month_net_kvah,
            month_missing_days=month_missing_days,
            month_avg_consumption=(
                _to_float(agg_summary.get("averageConsumption"))
                if agg_summary
                else None
            ),
            month_max_consumption=(
                _to_float(agg_summary.get("maximumConsumption"))
                if agg_summary
                else None
            ),
            month_max_power=(
                _to_float(agg_summary.get("maximumPower")) if agg_summary else None
            ),
            year_import_kwh=year_import_kwh,
            year_import_kvah=year_import_kvah,
            year_export_kwh=year_export_kwh,
            year_export_kvah=year_export_kvah,
            year_net_kwh=year_net_kwh,
            year_net_kvah=year_net_kvah,
            year_latest_power_factor=year_latest_pf,
            last_month_import_kwh=(
                last_month_pt.import_kwh if last_month_pt else None
            ),
            last_month_export_kwh=(
                last_month_pt.export_kwh if last_month_pt else None
            ),
            last_month_net_kwh=last_month_pt.net_kwh if last_month_pt else None,
            last_month_power_factor=(
                last_month_pt.power_factor if last_month_pt else None
            ),
            last_month_date=last_month_pt.day if last_month_pt else None,
            import_rate=import_rate,
            export_rate=export_rate,
            currency=currency,
            latest_import_cost=latest_import_cost,
            latest_export_credit=latest_export_credit,
            latest_net_cost=_compute_net_cost(
                latest_import_cost, latest_export_credit
            ),
            month_import_cost=month_import_cost,
            month_export_credit=month_export_credit,
            month_net_cost=_compute_net_cost(month_import_cost, month_export_credit),
            year_import_cost=year_import_cost,
            year_export_credit=year_export_credit,
            year_net_cost=_compute_net_cost(year_import_cost, year_export_credit),
            best_export_day_kwh=(
                round(best_export_pt.export_kwh, 3)
                if best_export_pt and best_export_pt.export_kwh is not None
                else None
            ),
            best_export_day_date=best_export_pt.day if best_export_pt else None,
            highest_import_day_kwh=(
                round(high_import_pt.import_kwh, 3)
                if high_import_pt and high_import_pt.import_kwh is not None
                else None
            ),
            highest_import_day_date=high_import_pt.day if high_import_pt else None,
            solar_trend_count=solar_count,
            solar_trend_latest=solar_latest,
            billing=billing,
            alarm_count=alarm_count,
            latest_alarm=latest_alarm,
            alert_count=alert_count,
            open_ticket_count=open_ticket_count,
            announcement_count=announcement_count,
            active_downtime=active_downtime,
            downtime_message=downtime_message,
            appliances_kwh=appliances_kwh,
            probes=probes,
            session_expires_at=self.client.session_expires_at,
        )

        if daily_series:
            await self._async_import_statistics(
                daily_series,
                import_rate=import_rate,
                export_rate=export_rate,
                currency=currency,
            )

        return snapshot

    async def _async_import_statistics(
        self,
        daily_series: list[DailyEnergyPoint],
        *,
        import_rate: float = 0.0,
        export_rate: float = 0.0,
        currency: str = "INR",
    ) -> None:
        """Import daily energy and optional cost counters as Recorder statistics."""
        if "recorder" not in self.hass.config.components:
            return
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.models import (
                StatisticData,
                StatisticMetaData,
            )
            from homeassistant.components.recorder.statistics import (
                async_add_external_statistics,
                statistics_during_period,
            )
        except ImportError:
            return

        try:
            from homeassistant.components.recorder.models import StatisticMeanType

            mean_type_kwargs: dict[str, Any] = {"mean_type": StatisticMeanType.NONE}
        except ImportError:
            mean_type_kwargs = {"has_mean": False}

        metrics: list[tuple[str, str, str, str | None, str, float, int]] = [
            (
                "grid_import_kwh",
                "UPPCL Grid Import (kWh)",
                UnitOfEnergy.KILO_WATT_HOUR,
                "energy",
                "import_kwh",
                1.0,
                3,
            ),
            (
                "grid_export_kwh",
                "UPPCL Grid Export (kWh)",
                UnitOfEnergy.KILO_WATT_HOUR,
                "energy",
                "export_kwh",
                1.0,
                3,
            ),
            (
                "grid_import_kvah",
                "UPPCL Grid Import (kVAh)",
                "kVAh",
                None,
                "import_kvah",
                1.0,
                3,
            ),
            (
                "grid_export_kvah",
                "UPPCL Grid Export (kVAh)",
                "kVAh",
                None,
                "export_kvah",
                1.0,
                3,
            ),
        ]
        if import_rate > 0:
            metrics.append(
                (
                    "grid_import_cost",
                    f"UPPCL Grid Import Cost ({currency})",
                    currency,
                    None,
                    "import_kwh",
                    import_rate,
                    2,
                )
            )
        if export_rate > 0:
            metrics.append(
                (
                    "grid_export_compensation",
                    f"UPPCL Grid Export Compensation ({currency})",
                    currency,
                    None,
                    "export_kwh",
                    export_rate,
                    2,
                )
            )

        earliest_dt = datetime(
            daily_series[0].day.year,
            daily_series[0].day.month,
            daily_series[0].day.day,
            0,
            0,
            tzinfo=UTC,
        )
        recorder = get_instance(self.hass)

        for key, name, unit, unit_class, attr, multiplier, precision in metrics:
            stat_id = self.stat_id(key)
            # Anchor the running sum immediately before our earliest fetched day
            # so repeated updates stay monotonic without resetting historical totals.
            baseline = 0.0
            try:
                prior = await recorder.async_add_executor_job(
                    statistics_during_period,
                    self.hass,
                    earliest_dt - timedelta(days=3650),
                    earliest_dt,
                    {stat_id},
                    "day",
                    None,
                    {"sum"},
                )
                rows = prior.get(stat_id) or []
                for row in reversed(rows):
                    if isinstance(row.get("sum"), int | float):
                        baseline = float(row["sum"])
                        break
            except (RuntimeError, ValueError, KeyError) as err:
                _LOGGER.debug("Could not read prior stats for %s: %s", stat_id, err)

            stats: list[StatisticData] = []
            running_sum = baseline
            for point in daily_series:
                raw_val = getattr(point, attr)
                if raw_val is None:
                    continue
                val = round(raw_val * multiplier, precision)
                running_sum = round(running_sum + val, precision)
                # 00:00 UTC is 05:30 IST on the same calendar day and satisfies
                # Recorder's top-of-hour UTC timestamp requirement.
                start_dt = datetime(
                    point.day.year,
                    point.day.month,
                    point.day.day,
                    0,
                    0,
                    tzinfo=UTC,
                )
                stats.append(StatisticData(start=start_dt, state=val, sum=running_sum))

            if not stats:
                continue

            meta_kwargs: dict[str, Any] = {
                "has_sum": True,
                "name": name,
                "source": DOMAIN,
                "statistic_id": stat_id,
                "unit_class": unit_class,
                "unit_of_measurement": unit,
                **mean_type_kwargs,
            }
            try:
                metadata = StatisticMetaData(**meta_kwargs)
            except TypeError:
                meta_kwargs.pop("unit_class", None)
                metadata = StatisticMetaData(**meta_kwargs)

            async_add_external_statistics(self.hass, metadata, stats)
