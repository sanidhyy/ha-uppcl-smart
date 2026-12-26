# UPPCL SMART API Notes

This integration only calls read endpoints and `POST /accounts/api/auth/refresh` against `https://uppcl.sem.jio.com`.

## Session model

- Initial login (`auth/v2/login`, `auth/v2/login/otp`) is gated by ALTCHA proof-of-work and sealed request bodies, so the user performs initial login in a browser.
- Since Nov 2026, authenticated sessions are cookie-based (24-hour access cookie renewed by a 60-day refresh cookie via `POST /accounts/api/auth/refresh`).
- Every request includes the public SPA client identifier (`apikey`) and `tenantid: {"isMultiLevel": true, "code": "<portal UUID>"}`. **Do not** replace the header UUID with `site.tenantCode`, which causes HTTP `401 Invalid token` on telemetry endpoints.
- Redirects are disabled (`allow_redirects=False`) on cookie-bearing requests.

## Endpoints polled

| Endpoint | Method | Purpose |
|---|---|---|
| `site/search` | POST | Meter metadata, `userId`, `connectionType`, `deviceId`, `tenantId` |
| `eventsummary/aggregate` | POST | Daily import/export kWh & kVAh (~145-day window) |
| `eventsummary/search` | POST | Current month daily series + yearly monthly rollups |
| `eventsummary/consumptionAggregation` | POST | Monthly average/max import and max power |
| `site/solarTrend` | POST | Solar export trend |
| `site/prepaidBalance` / `site/outstandingBalance` | POST | Balance (branched by `connectionType`) |
| `connectionbudget/search` | POST | Configured usage budget |
| `alarms/search` | POST | Meter alarms (last 30 days) |
| `alert/search` | POST | App alerts (last 30 days) |
| `ticket/search` | POST | Open helpdesk tickets |
| `dadata/v2/search` | POST | Appliance disaggregation (created only if non-empty) |
| `announcements/activeDowntimeAnnouncement` | GET | Maintenance/downtime status |
| `announcements/landing/search` | POST | Active announcements (without invalid `types` filter) |

`user/search`, `bill/search`, `bill/billHistory`, and `payment/v2/search` currently return HTTP `400 Encrypted payload required for this endpoint` and are not polled by default.

## External Recorder statistics

Imported at `00:00 UTC` (`05:30 IST`) on each row's calendar day so timestamps are top-of-hour UTC and land on the exact IST day in the Energy dashboard.
