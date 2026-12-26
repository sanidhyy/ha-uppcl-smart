"""Sensor platform for UPPCL Smart Meter."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import UppclConfigEntry
from .const import CONF_EXPORT_RATE, CONF_IMPORT_RATE, DOMAIN
from .coordinator import UppclDataCoordinator, UppclSnapshot, _parse_date

INR = "INR"
KVAH = "kVAh"
KVA = "kVA"


@dataclass(frozen=True, kw_only=True)
class UppclSensorDescription(SensorEntityDescription):
    """Describe one UPPCL Smart Meter sensor."""

    value_fn: Callable[[UppclSnapshot], Any]
    attrs_fn: Callable[[UppclSnapshot], dict[str, Any]] | None = None
    only_connection_type: str | None = None
    requires_import_rate: bool = False
    requires_export_rate: bool = False
    requires_any_rate: bool = False


CORE_SENSORS: tuple[UppclSensorDescription, ...] = (
    # Latest day telemetry
    UppclSensorDescription(
        key="latest_import_kwh",
        translation_key="latest_import_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.latest_day.import_kwh if s.latest_day else None,
        attrs_fn=lambda s: (
            {"measure_date": s.latest_day.day.isoformat()} if s.latest_day else {}
        ),
    ),
    UppclSensorDescription(
        key="latest_import_kvah",
        translation_key="latest_import_kvah",
        native_unit_of_measurement=KVAH,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.latest_day.import_kvah if s.latest_day else None,
    ),
    UppclSensorDescription(
        key="latest_export_kwh",
        translation_key="latest_export_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.latest_day.export_kwh if s.latest_day else None,
        attrs_fn=lambda s: (
            {"measure_date": s.latest_day.day.isoformat()} if s.latest_day else {}
        ),
    ),
    UppclSensorDescription(
        key="latest_export_kvah",
        translation_key="latest_export_kvah",
        native_unit_of_measurement=KVAH,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.latest_day.export_kvah if s.latest_day else None,
    ),
    UppclSensorDescription(
        key="latest_net_kwh",
        translation_key="latest_net_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.latest_day.net_kwh if s.latest_day else None,
    ),
    UppclSensorDescription(
        key="latest_net_kvah",
        translation_key="latest_net_kvah",
        native_unit_of_measurement=KVAH,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.latest_day.net_kvah if s.latest_day else None,
    ),
    UppclSensorDescription(
        key="latest_import_pf",
        translation_key="latest_import_pf",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda s: s.latest_day.import_pf if s.latest_day else None,
    ),
    UppclSensorDescription(
        key="latest_export_pf",
        translation_key="latest_export_pf",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda s: s.latest_day.export_pf if s.latest_day else None,
    ),
    UppclSensorDescription(
        key="latest_power_kw",
        translation_key="latest_power_kw",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda s: s.latest_day.power_kw if s.latest_day else None,
    ),
    UppclSensorDescription(
        key="latest_power_kva",
        translation_key="latest_power_kva",
        device_class=SensorDeviceClass.APPARENT_POWER,
        native_unit_of_measurement=KVA,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda s: s.latest_day.power_kva if s.latest_day else None,
    ),
    UppclSensorDescription(
        key="latest_voltage",
        translation_key="latest_voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.latest_day.voltage if s.latest_day else None,
    ),
    UppclSensorDescription(
        key="latest_data_date",
        translation_key="latest_data_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.latest_day.day if s.latest_day else None,
    ),
    # Current month totals & stats
    UppclSensorDescription(
        key="month_import_kwh",
        translation_key="month_import_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.month_import_kwh,
    ),
    UppclSensorDescription(
        key="month_import_kvah",
        translation_key="month_import_kvah",
        native_unit_of_measurement=KVAH,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.month_import_kvah,
    ),
    UppclSensorDescription(
        key="month_export_kwh",
        translation_key="month_export_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.month_export_kwh,
    ),
    UppclSensorDescription(
        key="month_export_kvah",
        translation_key="month_export_kvah",
        native_unit_of_measurement=KVAH,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.month_export_kvah,
    ),
    UppclSensorDescription(
        key="month_net_kwh",
        translation_key="month_net_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.month_net_kwh,
    ),
    UppclSensorDescription(
        key="month_net_kvah",
        translation_key="month_net_kvah",
        native_unit_of_measurement=KVAH,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=3,
        value_fn=lambda s: s.month_net_kvah,
    ),
    UppclSensorDescription(
        key="month_avg_consumption",
        translation_key="month_avg_consumption",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda s: s.month_avg_consumption,
    ),
    UppclSensorDescription(
        key="month_max_consumption",
        translation_key="month_max_consumption",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda s: s.month_max_consumption,
    ),
    UppclSensorDescription(
        key="month_max_power",
        translation_key="month_max_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda s: s.month_max_power,
    ),
    UppclSensorDescription(
        key="month_missing_days",
        translation_key="month_missing_days",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.month_missing_days,
    ),
    # Current year totals
    UppclSensorDescription(
        key="year_import_kwh",
        translation_key="year_import_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda s: s.year_import_kwh,
    ),
    UppclSensorDescription(
        key="year_import_kvah",
        translation_key="year_import_kvah",
        native_unit_of_measurement=KVAH,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda s: s.year_import_kvah,
    ),
    UppclSensorDescription(
        key="year_export_kwh",
        translation_key="year_export_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda s: s.year_export_kwh,
    ),
    UppclSensorDescription(
        key="year_export_kvah",
        translation_key="year_export_kvah",
        native_unit_of_measurement=KVAH,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda s: s.year_export_kvah,
    ),
    UppclSensorDescription(
        key="year_net_kwh",
        translation_key="year_net_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda s: s.year_net_kwh,
    ),
    UppclSensorDescription(
        key="year_net_kvah",
        translation_key="year_net_kvah",
        native_unit_of_measurement=KVAH,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda s: s.year_net_kvah,
    ),
    UppclSensorDescription(
        key="year_latest_power_factor",
        translation_key="year_latest_power_factor",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda s: s.year_latest_power_factor,
    ),
    # Last completed month (from groupBy=year rollup)
    UppclSensorDescription(
        key="last_month_import_kwh",
        translation_key="last_month_import_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda s: s.last_month_import_kwh,
        attrs_fn=lambda s: (
            {"month": s.last_month_date.isoformat()[:7]} if s.last_month_date else {}
        ),
    ),
    UppclSensorDescription(
        key="last_month_export_kwh",
        translation_key="last_month_export_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda s: s.last_month_export_kwh,
        attrs_fn=lambda s: (
            {"month": s.last_month_date.isoformat()[:7]} if s.last_month_date else {}
        ),
    ),
    UppclSensorDescription(
        key="last_month_net_kwh",
        translation_key="last_month_net_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda s: s.last_month_net_kwh,
    ),
    UppclSensorDescription(
        key="last_month_power_factor",
        translation_key="last_month_power_factor",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda s: s.last_month_power_factor,
    ),
    # Estimated tariff-based costs (enabled via integration Configure menu)
    UppclSensorDescription(
        key="latest_import_cost",
        translation_key="latest_import_cost",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        suggested_display_precision=2,
        requires_import_rate=True,
        value_fn=lambda s: s.latest_import_cost,
    ),
    UppclSensorDescription(
        key="latest_export_credit",
        translation_key="latest_export_credit",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        suggested_display_precision=2,
        requires_export_rate=True,
        value_fn=lambda s: s.latest_export_credit,
    ),
    UppclSensorDescription(
        key="latest_net_cost",
        translation_key="latest_net_cost",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        suggested_display_precision=2,
        requires_any_rate=True,
        value_fn=lambda s: s.latest_net_cost,
    ),
    UppclSensorDescription(
        key="month_import_cost",
        translation_key="month_import_cost",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        suggested_display_precision=2,
        requires_import_rate=True,
        value_fn=lambda s: s.month_import_cost,
    ),
    UppclSensorDescription(
        key="month_export_credit",
        translation_key="month_export_credit",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        suggested_display_precision=2,
        requires_export_rate=True,
        value_fn=lambda s: s.month_export_credit,
    ),
    UppclSensorDescription(
        key="month_net_cost",
        translation_key="month_net_cost",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        suggested_display_precision=2,
        requires_any_rate=True,
        value_fn=lambda s: s.month_net_cost,
    ),
    UppclSensorDescription(
        key="year_import_cost",
        translation_key="year_import_cost",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        suggested_display_precision=2,
        requires_import_rate=True,
        value_fn=lambda s: s.year_import_cost,
    ),
    UppclSensorDescription(
        key="year_export_credit",
        translation_key="year_export_credit",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        suggested_display_precision=2,
        requires_export_rate=True,
        value_fn=lambda s: s.year_export_credit,
    ),
    UppclSensorDescription(
        key="year_net_cost",
        translation_key="year_net_cost",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        suggested_display_precision=2,
        requires_any_rate=True,
        value_fn=lambda s: s.year_net_cost,
    ),
    # Rolling history highlights
    UppclSensorDescription(
        key="best_export_day_kwh",
        translation_key="best_export_day_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda s: s.best_export_day_kwh,
        attrs_fn=lambda s: (
            {"date": s.best_export_day_date.isoformat()}
            if s.best_export_day_date
            else {}
        ),
    ),
    UppclSensorDescription(
        key="highest_import_day_kwh",
        translation_key="highest_import_day_kwh",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda s: s.highest_import_day_kwh,
        attrs_fn=lambda s: (
            {"date": s.highest_import_day_date.isoformat()}
            if s.highest_import_day_date
            else {}
        ),
    ),
    UppclSensorDescription(
        key="days_recorded",
        translation_key="days_recorded",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: len(s.daily_series),
    ),
    # Solar trend
    UppclSensorDescription(
        key="solar_trend_latest",
        translation_key="solar_trend_latest",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda s: s.solar_trend_latest,
        attrs_fn=lambda s: {"entries": s.solar_trend_count},
    ),
    # Prepaid billing
    UppclSensorDescription(
        key="prepaid_balance",
        translation_key="prepaid_balance",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        only_connection_type="prepaid",
        value_fn=lambda s: s.billing.prepaid_balance,
    ),
    UppclSensorDescription(
        key="latest_daily_charge",
        translation_key="latest_daily_charge",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        only_connection_type="prepaid",
        value_fn=lambda s: s.billing.latest_daily_charge,
    ),
    UppclSensorDescription(
        key="latest_daily_closing_balance",
        translation_key="latest_daily_closing_balance",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        only_connection_type="prepaid",
        value_fn=lambda s: s.billing.latest_daily_closing_balance,
    ),
    # Postpaid billing
    UppclSensorDescription(
        key="outstanding_balance",
        translation_key="outstanding_balance",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        only_connection_type="postpaid",
        value_fn=lambda s: s.billing.outstanding_balance,
    ),
    UppclSensorDescription(
        key="latest_invoice_amount",
        translation_key="latest_invoice_amount",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        only_connection_type="postpaid",
        value_fn=lambda s: s.billing.latest_invoice_amount,
    ),
    UppclSensorDescription(
        key="latest_invoice_date",
        translation_key="latest_invoice_date",
        device_class=SensorDeviceClass.DATE,
        only_connection_type="postpaid",
        value_fn=lambda s: s.billing.latest_invoice_date,
    ),
    UppclSensorDescription(
        key="latest_due_date",
        translation_key="latest_due_date",
        device_class=SensorDeviceClass.DATE,
        only_connection_type="postpaid",
        value_fn=lambda s: s.billing.latest_due_date,
    ),
    UppclSensorDescription(
        key="latest_invoice_paid_amount",
        translation_key="latest_invoice_paid_amount",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        only_connection_type="postpaid",
        value_fn=lambda s: s.billing.latest_invoice_paid_amount,
    ),
    UppclSensorDescription(
        key="invoice_count",
        translation_key="invoice_count",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        only_connection_type="postpaid",
        value_fn=lambda s: s.billing.invoice_count,
    ),
    # Payments & budget
    UppclSensorDescription(
        key="latest_payment_amount",
        translation_key="latest_payment_amount",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=INR,
        value_fn=lambda s: s.billing.latest_payment_amount,
        attrs_fn=lambda s: {
            k: v
            for k, v in (
                ("status", s.billing.latest_payment_status),
                ("channel", s.billing.latest_payment_channel),
            )
            if v
        },
    ),
    UppclSensorDescription(
        key="latest_payment_date",
        translation_key="latest_payment_date",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda s: s.billing.latest_payment_date,
    ),
    UppclSensorDescription(
        key="usage_budget",
        translation_key="usage_budget",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.billing.usage_budget,
    ),
    # Alarms, alerts, tickets, announcements
    UppclSensorDescription(
        key="alarm_count",
        translation_key="alarm_count",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.alarm_count,
        attrs_fn=lambda s: (
            {"latest_alarm": s.latest_alarm} if s.latest_alarm else {}
        ),
    ),
    UppclSensorDescription(
        key="alert_count",
        translation_key="alert_count",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.alert_count,
    ),
    UppclSensorDescription(
        key="open_ticket_count",
        translation_key="open_ticket_count",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.open_ticket_count,
    ),
    UppclSensorDescription(
        key="announcement_count",
        translation_key="announcement_count",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.announcement_count,
    ),
    # Diagnostic metadata
    UppclSensorDescription(
        key="connection_type",
        translation_key="connection_type",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.connection_type,
    ),
    UppclSensorDescription(
        key="sanctioned_load",
        translation_key="sanctioned_load",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.site.get("sanctionedLoad"),
    ),
    UppclSensorDescription(
        key="meter_phase",
        translation_key="meter_phase",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.site.get("meterPhase"),
    ),
    UppclSensorDescription(
        key="meter_type",
        translation_key="meter_type",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.site.get("meterType"),
    ),
    UppclSensorDescription(
        key="data_source",
        translation_key="data_source",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.site.get("dataSource"),
    ),
    UppclSensorDescription(
        key="solution_name",
        translation_key="solution_name",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.site.get("solutionName"),
    ),
    UppclSensorDescription(
        key="meter_installation_date",
        translation_key="meter_installation_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: _parse_date(s.site.get("meterInstallationDate")),
    ),
    UppclSensorDescription(
        key="connection_date",
        translation_key="connection_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: _parse_date(s.site.get("connectionDate")),
    ),
    UppclSensorDescription(
        key="paperless_bill",
        translation_key="paperless_bill",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.site.get("isPaperlessBillEnabled"),
    ),
    UppclSensorDescription(
        key="session_expires",
        translation_key="session_expires",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: (
            datetime.fromtimestamp(s.session_expires_at, tz=UTC)
            if s.session_expires_at
            else None
        ),
    ),
    UppclSensorDescription(
        key="endpoints_ok",
        translation_key="endpoints_ok",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: sum(1 for p in s.probes if p.ok),
        attrs_fn=lambda s: {
            "total": len(s.probes),
            "failed": [p.endpoint for p in s.probes if not p.ok],
        },
    ),
)


def _device_info(coordinator: UppclDataCoordinator) -> DeviceInfo:
    discom = (coordinator.tenant_id or "UPPCL").upper()
    conn = coordinator.connection_id or coordinator.device_id
    suffix = conn[-4:] if len(conn) >= 4 else conn
    model = str(coordinator.site.get("meterType") or f"{discom} Smart Meter")
    return DeviceInfo(
        identifiers={(DOMAIN, conn or "default")},
        name=f"{discom} Smart Meter ({suffix})",
        manufacturer="UPPCL",
        model=model,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UppclConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up UPPCL Smart Meter sensors."""
    coordinator = entry.runtime_data
    snapshot = coordinator.data
    import_rate = float(entry.options.get(CONF_IMPORT_RATE, 0.0) or 0.0)
    export_rate = float(entry.options.get(CONF_EXPORT_RATE, 0.0) or 0.0)

    entities: list[SensorEntity] = [
        UppclSensorEntity(coordinator, desc)
        for desc in CORE_SENSORS
        if (
            desc.only_connection_type is None
            or desc.only_connection_type == coordinator.connection_type
        )
        and (not desc.requires_import_rate or import_rate > 0)
        and (not desc.requires_export_rate or export_rate > 0)
        and (not desc.requires_any_rate or import_rate > 0 or export_rate > 0)
    ]

    if snapshot and snapshot.appliances_kwh:
        for appliance_key in sorted(snapshot.appliances_kwh):
            entities.append(UppclApplianceSensor(coordinator, appliance_key))

    async_add_entities(entities)


class UppclSensorEntity(CoordinatorEntity[UppclDataCoordinator], SensorEntity):
    """Represent one UPPCL Smart Meter sensor."""

    _attr_has_entity_name = True
    entity_description: UppclSensorDescription

    def __init__(
        self,
        coordinator: UppclDataCoordinator,
        description: UppclSensorDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        base_id = coordinator.connection_id or coordinator.device_id or "meter"
        self._attr_unique_id = f"{base_id}_{description.key}"
        self._attr_device_info = _device_info(coordinator)

    @property
    def native_value(self) -> Any:
        """Return the sensor value."""
        if self.coordinator.data is None:
            return None
        val = self.entity_description.value_fn(self.coordinator.data)
        if isinstance(val, date) and not isinstance(val, datetime):
            return val
        return val

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra state attributes when defined."""
        if self.coordinator.data is None or self.entity_description.attrs_fn is None:
            return None
        attrs = self.entity_description.attrs_fn(self.coordinator.data)
        return attrs or None


class UppclApplianceSensor(CoordinatorEntity[UppclDataCoordinator], SensorEntity):
    """Represent one DaData disaggregated appliance energy sensor."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3

    def __init__(self, coordinator: UppclDataCoordinator, appliance_key: str) -> None:
        """Initialize the appliance sensor."""
        super().__init__(coordinator)
        self._appliance_key = appliance_key
        base_id = coordinator.connection_id or coordinator.device_id or "meter"
        self._attr_unique_id = f"{base_id}_appliance_{appliance_key.lower()}"
        self._attr_name = f"Appliance {appliance_key.replace('_', ' ').title()}"
        self._attr_device_info = _device_info(coordinator)

    @property
    def native_value(self) -> float | None:
        """Return the estimated kWh for this appliance."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.appliances_kwh.get(self._appliance_key)
