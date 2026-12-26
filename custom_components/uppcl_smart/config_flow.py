"""Config flow for the UPPCL Smart Meter integration."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import UppclApiClient, UppclAuthError, UppclError
from .const import (
    CONF_CONNECTION_ID,
    CONF_CONNECTION_TYPE,
    CONF_COOKIE,
    CONF_DATA_SOURCE,
    CONF_DEVICE_ID,
    CONF_DISCOM,
    CONF_EXPORT_RATE,
    CONF_IMPORT_RATE,
    CONF_JWT,
    CONF_SESSION_EXPIRES_AT,
    CONF_SITE_ID,
    CONF_TENANT_CODE,
    CONF_TENANT_ID,
    CONF_USER_ID,
    DEFAULT_TENANT_CODE,
    DOMAIN,
)

COOKIE_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, multiline=False)
)


def _site_title(site: dict[str, Any]) -> str:
    conn = str(site.get("connectionId") or site.get("name") or "Smart Meter")
    discom = str(site.get("tenantId") or "UPPCL").upper()
    suffix = conn[-4:] if len(conn) >= 4 else conn
    return f"{discom} Meter ({suffix})"


def _entry_data_from_site(
    site: dict[str, Any],
    cookie: str,
    jwt: str | None,
    user_id: str | None,
    session_expires_at: float | None,
    tenant_code: str = DEFAULT_TENANT_CODE,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        CONF_COOKIE: cookie,
        CONF_SITE_ID: str(site.get("_id") or ""),
        CONF_CONNECTION_ID: str(
            site.get("connectionId") or site.get("name") or site.get("code") or ""
        ),
        CONF_DEVICE_ID: str(site.get("deviceId") or ""),
        CONF_TENANT_ID: str(site.get("tenantId") or ""),
        # Always keep the portal header UUID (never site["tenantCode"], which
        # fails auth with HTTP 401 Invalid token on eventsummary/etc.).
        CONF_TENANT_CODE: tenant_code or DEFAULT_TENANT_CODE,
        CONF_DISCOM: str(site.get("discom") or ""),
        CONF_USER_ID: str(site.get("userId") or user_id or ""),
        CONF_CONNECTION_TYPE: str(site.get("connectionType") or "unknown").lower(),
        CONF_DATA_SOURCE: str(site.get("dataSource") or ""),
    }
    if jwt:
        data[CONF_JWT] = jwt
    if session_expires_at is not None:
        data[CONF_SESSION_EXPIRES_AT] = session_expires_at
    return data


class UppclSmartConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle config flow for UPPCL Smart Meter."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow for configuring tariff rates."""
        return UppclOptionsFlow()

    def __init__(self) -> None:
        """Initialize flow state."""
        self._sites: list[dict[str, Any]] = []
        self._cookie: str = ""
        self._jwt: str | None = None
        self._user_id: str | None = None
        self._tenant_code: str = DEFAULT_TENANT_CODE
        self._session_expires_at: float | None = None
        self._reauth_entry: ConfigEntry | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle initial setup using browser session cookies."""
        errors: dict[str, str] = {}

        if user_input is not None:
            cookie = str(user_input[CONF_COOKIE]).strip()
            jwt = str(user_input.get(CONF_JWT) or "").strip() or None
            user_id = str(user_input.get(CONF_USER_ID) or "").strip() or None
            tenant_code = (
                str(user_input.get(CONF_TENANT_CODE) or "").strip()
                or DEFAULT_TENANT_CODE
            )

            session = async_get_clientsession(self.hass)
            client = UppclApiClient(
                session=session,
                cookie_header=cookie,
                jwt=jwt,
                tenant_code=tenant_code,
            )

            try:
                sites = await client.async_get_sites(user_id)
            except UppclAuthError:
                errors["base"] = "invalid_auth"
            except UppclError:
                errors["base"] = "cannot_connect"
            else:
                if not sites:
                    errors["base"] = "no_sites"
                else:
                    self._sites = sites
                    self._cookie = client.cookie_header
                    self._jwt = jwt
                    self._user_id = user_id
                    self._tenant_code = tenant_code
                    self._session_expires_at = client.session_expires_at
                    if len(sites) == 1:
                        return await self._create_entry_for_site(sites[0])
                    return await self.async_step_pick_site()

        schema = vol.Schema(
            {
                vol.Required(CONF_COOKIE): COOKIE_SELECTOR,
                vol.Optional(CONF_USER_ID, default=""): str,
                vol.Optional(CONF_TENANT_CODE, default=DEFAULT_TENANT_CODE): str,
                vol.Optional(CONF_JWT, default=""): COOKIE_SELECTOR,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_pick_site(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select a meter when multiple connections exist on the account."""
        options = {
            str(i): _site_title(site) for i, site in enumerate(self._sites)
        }
        if user_input is not None:
            idx = int(user_input["site"])
            return await self._create_entry_for_site(self._sites[idx])

        schema = vol.Schema({vol.Required("site"): vol.In(options)})
        return self.async_show_form(step_id="pick_site", data_schema=schema)

    async def _create_entry_for_site(
        self, site: dict[str, Any]
    ) -> ConfigFlowResult:
        data = _entry_data_from_site(
            site,
            self._cookie,
            self._jwt,
            self._user_id,
            self._session_expires_at,
            self._tenant_code,
        )
        unique_id = data[CONF_CONNECTION_ID] or data[CONF_DEVICE_ID]
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=_site_title(site), data=data)

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication when the 60-day refresh cookie expires."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Accept fresh browser session cookies during reauthentication."""
        errors: dict[str, str] = {}
        entry = self._reauth_entry

        if user_input is not None and entry is not None:
            cookie = str(user_input[CONF_COOKIE]).strip()
            jwt = str(user_input.get(CONF_JWT) or "").strip() or None
            tenant_code = entry.data.get(CONF_TENANT_CODE, DEFAULT_TENANT_CODE)
            user_id = entry.data.get(CONF_USER_ID) or None

            session = async_get_clientsession(self.hass)
            client = UppclApiClient(
                session=session,
                cookie_header=cookie,
                jwt=jwt,
                tenant_code=tenant_code,
            )
            try:
                sites = await client.async_get_sites(user_id)
            except UppclAuthError:
                errors["base"] = "invalid_auth"
            except UppclError:
                errors["base"] = "cannot_connect"
            else:
                if not sites:
                    errors["base"] = "no_sites"
                else:
                    new_data = dict(entry.data)
                    new_data[CONF_COOKIE] = client.cookie_header
                    if jwt:
                        new_data[CONF_JWT] = jwt
                    else:
                        new_data.pop(CONF_JWT, None)
                    if client.session_expires_at is not None:
                        new_data[CONF_SESSION_EXPIRES_AT] = client.session_expires_at
                    self.hass.config_entries.async_update_entry(entry, data=new_data)
                    await self.hass.config_entries.async_reload(entry.entry_id)
                    return self.async_abort(reason="reauth_successful")

        schema = vol.Schema(
            {
                vol.Required(CONF_COOKIE): COOKIE_SELECTOR,
                vol.Optional(CONF_JWT, default=""): COOKIE_SELECTOR,
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=schema, errors=errors
        )


class UppclOptionsFlow(OptionsFlow):
    """Handle tariff rate options for estimated cost tracking."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure optional import/export rates in currency per kWh."""
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={
                    CONF_IMPORT_RATE: float(user_input.get(CONF_IMPORT_RATE) or 0.0),
                    CONF_EXPORT_RATE: float(user_input.get(CONF_EXPORT_RATE) or 0.0),
                },
            )

        current_import = float(self.config_entry.options.get(CONF_IMPORT_RATE, 0.0))
        current_export = float(self.config_entry.options.get(CONF_EXPORT_RATE, 0.0))
        schema = vol.Schema(
            {
                vol.Optional(CONF_IMPORT_RATE, default=current_import): vol.All(
                    vol.Coerce(float), vol.Range(min=0.0, max=100.0)
                ),
                vol.Optional(CONF_EXPORT_RATE, default=current_export): vol.All(
                    vol.Coerce(float), vol.Range(min=0.0, max=100.0)
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
