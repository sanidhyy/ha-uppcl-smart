# UPPCL Smart Meter for Home Assistant

Read-only Home Assistant custom integration for UPPCL SMART smart meters (`uppcl.sem.jio.com`), designed for MVVNL/PVVNL/DVVNL/PuVVNL/KESCO accounts that appear on the portal (including net-metering solar export/import meters).

## What it exposes

- **Daily bidirectional telemetry** (`eventsummary/search` & `eventsummary/aggregate`):
  - Latest day import & export (`kWh`, `kVAh`), net (`import - export`), derived import/export power factor, peak power (`kW`, `kVA`), and latest data date.
  - Month-to-date and year-to-date rollups (`kWh`, `kVAh`, net), monthly power factor (when reported), average/max daily import, max power, and missing days this month.
  - Best export day and highest import day over the ~145-day rolling window.
- **Accurate Energy dashboard history:** Imports daily `kWh` and `kVAh` readings as external Recorder statistics (`uppcl_smart:<slug>_grid_import_kwh`, `uppcl_smart:<slug>_grid_export_kwh`, etc.) anchored to each row's actual `measureTime` date, rather than dumping delayed utility totals onto today.
- **Additional verified read endpoints** (each fails gracefully in isolation if empty/unsupported for your connection type):
  - Prepaid (`site/prepaidBalance`) or postpaid (`site/outstandingBalance`) balance
  - Solar trend (`site/solarTrend`)
  - Usage budget (`connectionbudget/search`)
  - Meter alarms, app alerts, open helpdesk tickets
  - Appliance disaggregation (`dadata/v2/search`) — created only when non-empty
  - Maintenance/downtime announcements
  - *(Note: `user/search`, `bill/search`, `bill/billHistory`, and `payment/v2/search` now require encrypted request payloads on UPPCL's portal and are skipped during normal polling.)*
- **Diagnostics:** Downloadable redacted diagnostics dump containing endpoint probe statuses and response **key names** (never values, cookies, IDs, or personal details).

## Authentication

1. In Home Assistant, add **UPPCL Smart Meter** and enter your UPPCL SMART username and password.
2. If your account has multiple meters, select the one to add.
3. Home Assistant saves the session cookies and uses UPPCL's refresh endpoint when a refresh cookie is available. When the session expires, select **Reauthenticate** and sign in again.

Credentials are sent directly to UPPCL and are used only for the sign-in request.

## Credits

The sign-in flow was adapted from [Bijli Saathi (uppcl-pro-app)](https://github.com/Harry-kp/uppcl-pro-app). See its [MIT license](docs/uppcl-pro-app-LICENSE).
