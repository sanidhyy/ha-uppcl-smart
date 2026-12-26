"""Constants for the UPPCL Smart Meter integration."""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

DOMAIN = "uppcl_smart"
PLATFORMS: list[str] = ["sensor", "binary_sensor"]

BASE_URL = "https://uppcl.sem.jio.com"
ACCOUNTS_API_URL = f"{BASE_URL}/accounts/api"
BOOTSTRAP_API_URL = f"{BASE_URL}/bootstrap/api"

# Public client identifier bundled in the official uppcl.sem.jio.com SPA.
# It identifies the web client, not a user account.
UPPCL_API_KEY = "5ab6ef2e-5051-4923-aa65-dc82883af26b"
DEFAULT_TENANT_CODE = "b3ba0ab0-05bc-11f0-bf77-932b3a8bb3cd"

IST = ZoneInfo("Asia/Kolkata")

# Utility telemetry updates daily, so hourly polling keeps API load gentle.
UPDATE_INTERVAL = timedelta(hours=1)
REQUEST_TIMEOUT_SECONDS = 30
# UPPCL caps eventsummary/aggregate daily queries at roughly 150 days.
AGGREGATE_LOOKBACK_DAYS = 145
# Refresh the 24-hour session proactively when within 6 hours of expiry.
SESSION_REFRESH_MARGIN_SECONDS = 6 * 3600
SESSION_DEFAULT_TTL_SECONDS = 24 * 3600

# Config entry keys
CONF_COOKIE = "cookie"
CONF_JWT = "jwt"
CONF_USER_ID = "user_id"
CONF_TENANT_CODE = "tenant_code"
CONF_SITE_ID = "site_id"
CONF_CONNECTION_ID = "connection_id"
CONF_DEVICE_ID = "device_id"
CONF_TENANT_ID = "tenant_id"
CONF_DISCOM = "discom"
CONF_CONNECTION_TYPE = "connection_type"
CONF_DATA_SOURCE = "data_source"
CONF_SESSION_EXPIRES_AT = "session_expires_at"

# Options keys
CONF_IMPORT_RATE = "import_rate"
CONF_EXPORT_RATE = "export_rate"

# HTTP / API defaults
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Redaction keys for diagnostics
REDACT_KEYS = frozenset(
    {
        "cookie",
        "set-cookie",
        "authorization",
        "token",
        "jwt",
        "password",
        "userId",
        "user_id",
        "connectionId",
        "connection_id",
        "deviceId",
        "device_id",
        "consumerId",
        "consumer_id",
        "customerName",
        "customer_name",
        "address",
        "pincode",
        "email",
        "phone",
        "mobile",
        "meterInstallationNumber",
        "meterNo",
        "meter_no",
        "name",
        "code",
        "invoice_id",
        "txn_id",
        "bpno",
        "subTenantCode",
        "tenantCode",
        "tenant_code",
        "discom",
        "_id",
    }
)
