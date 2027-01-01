"""Config flow for the UPPCL Smart Meter integration."""

from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import UppclApiClient, UppclApiKeyError, UppclAuthError, UppclError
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

LOGIN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)


def _site_title(site: dict[str, Any]) -> str:
    conn = str(site.get("connectionId") or site.get("name") or "Smart Meter")
    discom = str(site.get("tenantId") or "UPPCL").upper()
    suffix = conn[-4:] if len(conn) >= 4 else conn
    return f"{discom} Meter ({suffix})"


def _entry_data_from_site(
    site: dict[str, Any],
    session_data: dict[str, Any],
) -> dict[str, Any]:
    return {
        **session_data,
        CONF_SITE_ID: str(site.get("_id") or ""),
        CONF_CONNECTION_ID: str(
            site.get("connectionId") or site.get("name") or site.get("code") or ""
        ),
        CONF_DEVICE_ID: str(site.get("deviceId") or ""),
        CONF_TENANT_ID: str(site.get("tenantId") or ""),
        CONF_DISCOM: str(site.get("discom") or ""),
        CONF_USER_ID: str(site.get("userId") or ""),
        CONF_CONNECTION_TYPE: str(site.get("connectionType") or "unknown").lower(),
        CONF_DATA_SOURCE: str(site.get("dataSource") or ""),
    }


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
        self._session_data: dict[str, Any] = {}

    async def _async_login(
        self, user_input: dict[str, Any], tenant_code: str = DEFAULT_TENANT_CODE
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        session = async_create_clientsession(
            self.hass, auto_cleanup=False, cookie_jar=aiohttp.DummyCookieJar()
        )
        try:
            client = UppclApiClient(session, "", tenant_code=tenant_code)
            await client.async_login(
                user_input[CONF_USERNAME].strip(), user_input[CONF_PASSWORD]
            )
            sites = await client.async_get_sites()
        finally:
            session.detach()

        session_data = {
            CONF_COOKIE: client.cookie_header,
            CONF_TENANT_CODE: client.tenant_code,
            CONF_SESSION_EXPIRES_AT: client.session_expires_at,
        }
        if client.jwt:
            session_data[CONF_JWT] = client.jwt
        return sites, session_data

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in to UPPCL SMART to discover meters."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                sites, session_data = await self._async_login(user_input)
            except UppclApiKeyError:
                errors["base"] = "invalid_api_key"
            except UppclAuthError:
                errors["base"] = "invalid_auth"
            except UppclError:
                errors["base"] = "cannot_connect"
            else:
                if sites:
                    self._sites = sites
                    self._session_data = session_data
                    if len(sites) == 1:
                        return await self._create_entry_for_site(sites[0])
                    return await self.async_step_pick_site()
                errors["base"] = "no_sites"

        return self.async_show_form(
            step_id="user", data_schema=LOGIN_SCHEMA, errors=errors
        )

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
        data = _entry_data_from_site(site, self._session_data)
        unique_id = data[CONF_CONNECTION_ID] or data[CONF_DEVICE_ID]
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=_site_title(site), data=data)

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication when the current session expires."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in again and update the session for the existing meter."""
        errors: dict[str, str] = {}
        if user_input is not None:
            entry = self._get_reauth_entry()
            tenant_code = entry.data.get(CONF_TENANT_CODE, DEFAULT_TENANT_CODE)
            try:
                sites, session_data = await self._async_login(user_input, tenant_code)
            except UppclApiKeyError:
                errors["base"] = "invalid_api_key"
            except UppclAuthError:
                errors["base"] = "invalid_auth"
            except UppclError:
                errors["base"] = "cannot_connect"
            else:
                meter_id = (
                    entry.unique_id
                    or entry.data.get(CONF_CONNECTION_ID)
                    or entry.data.get(CONF_DEVICE_ID)
                )
                for site in sites:
                    site_data = _entry_data_from_site(site, session_data)
                    site_id = site_data[CONF_CONNECTION_ID] or site_data[CONF_DEVICE_ID]
                    if not meter_id or site_id != meter_id:
                        continue
                    data = dict(entry.data)
                    data.pop(CONF_JWT, None)
                    data.update(site_data)
                    if entry.update_listeners:
                        self.hass.config_entries.async_update_entry(entry, data=data)
                        return self.async_abort(reason="reauth_successful")
                    return self.async_update_reload_and_abort(entry, data=data)
                errors["base"] = "wrong_meter" if sites else "no_sites"

        return self.async_show_form(
            step_id="reauth_confirm", data_schema=LOGIN_SCHEMA, errors=errors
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
