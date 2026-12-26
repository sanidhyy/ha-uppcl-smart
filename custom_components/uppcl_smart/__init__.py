"""The UPPCL Smart Meter integration."""

from __future__ import annotations

from aiohttp import DummyCookieJar
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import UppclApiClient, UppclAuthError, UppclError
from .const import (
    CONF_CONNECTION_ID,
    CONF_COOKIE,
    CONF_DEVICE_ID,
    CONF_JWT,
    CONF_SESSION_EXPIRES_AT,
    CONF_TENANT_CODE,
    CONF_TENANT_ID,
    CONF_USER_ID,
    DEFAULT_TENANT_CODE,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import UppclDataCoordinator

type UppclConfigEntry = ConfigEntry[UppclDataCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: UppclConfigEntry) -> bool:
    """Set up UPPCL Smart Meter from a config entry."""
    session = async_create_clientsession(hass, cookie_jar=DummyCookieJar())
    client = UppclApiClient(
        session=session,
        cookie_header=entry.data[CONF_COOKIE],
        jwt=entry.data.get(CONF_JWT),
        tenant_code=entry.data.get(CONF_TENANT_CODE, DEFAULT_TENANT_CODE),
        session_expires_at=entry.data.get(CONF_SESSION_EXPIRES_AT),
    )

    site: dict[str, str] = {
        "connectionId": entry.data.get(CONF_CONNECTION_ID, ""),
        "deviceId": entry.data.get(CONF_DEVICE_ID, ""),
        "tenantId": entry.data.get(CONF_TENANT_ID, ""),
        "tenantCode": entry.data.get(CONF_TENANT_CODE, DEFAULT_TENANT_CODE),
        "userId": entry.data.get(CONF_USER_ID, ""),
    }

    if not site["deviceId"] or not site["connectionId"]:
        try:
            sites = await client.async_get_sites(entry.data.get(CONF_USER_ID))
        except UppclAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except UppclError as err:
            raise ConfigEntryNotReady(str(err)) from err
        if not sites:
            raise ConfigEntryNotReady("No active UPPCL smart meter sites found")
        site = sites[0]

    coordinator = UppclDataCoordinator(hass, entry, client, site)
    client.set_session_update_callback(coordinator.async_persist_session)

    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: UppclConfigEntry) -> None:
    """Reload integration when options (e.g. tariff rates) change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: UppclConfigEntry) -> bool:
    """Unload a UPPCL Smart Meter config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok and DOMAIN in hass.data:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok
