"""The BLUETTI integration."""
# from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_entry_oauth2_flow, storage
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.loader import async_get_integration
from pybluetti import (
    ApplicationRuntimeException,
    ProductClient,
    StompClient,
    UserProduct,
)

from .application_credentials import async_ensure_default_credential
from .cloud_retry import describe_error
from .const import BLUETTI_APP_KEY, DOMAIN, EVENT_TOKEN_EXPIRED
from .coordinator import BluettiDeviceCoordinator
from .gateway import CONF_GATEWAY, entry_gateway, gateway_url, websocket_base_url
from .models import BluettiData
from .oauth import AsyncConfigEntryAuth, AuthTokenRefresh
from .profile.application_profile import APPLICATION_PROFILE

# Not fixable automatically: the cloud rejected the websocket subscription
# itself (a real STOMP ERROR frame, not a dropped connection), and nothing
# here knows what specifically the cloud wants fixed - see the linked
# reports at github.com/bluetti-official/bluetti-home-assistant/issues/145.
ISSUE_ID_WEBSOCKET_ERROR = "websocket_error"
# Local Modbus left this integration for bluetti-community/hassio-bluetti-modbus.
# Raised once, by the migration, for an entry that still had a connection
# configured; persistent, so it stays until the owner dismisses it.
ISSUE_ID_MODBUS_REMOVED = "modbus_removed"
# What the deprecation release raised while a connection was configured.
ISSUE_ID_MODBUS_DEPRECATED = "modbus_deprecated"
MODBUS_INTEGRATION_URL = "https://github.com/bluetti-community/hassio-bluetti-modbus"

__LOGGER__ = logging.getLogger(__name__)

_PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.SELECT,
]


@dataclass
class BluettiRuntimeData:
    """Runtime data stored on a BLUETTI config entry."""

    auth: AsyncConfigEntryAuth
    bluetti_devices: BluettiData
    stomp_client: StompClient
    coordinators: dict[str, BluettiDeviceCoordinator]


type BluettiConfigEntry = ConfigEntry[BluettiRuntimeData]


def _websocket_url(token: Mapping[str, Any], default_url: str) -> str:
    """
    The websocket base URL to connect to.

    The cloud names the data center holding the account in the token
    response's "host" - the official integration connects there since
    2026-08-27 (its commit ca73d0f), because the fixed gateway's DNS can
    land on the wrong data center behind a proxy or VPN. Observed on a
    German account (2026-11-06): the sign-in token carried no "host", the
    token its first refresh returned carried "https://gwde.bluettipower.com".
    One account, so the tolerance stays: "https://host" and a bare "host"
    both become wss, "http://host" ws; any path on it is dropped for the
    profile URL's own. Without a host, the profile URL is used as before.
    """
    host = token.get("host")
    if not isinstance(host, str) or not host.strip():
        return default_url
    scheme, sep, rest = host.strip().partition("://")
    if not sep:
        scheme, rest = "https", host.strip()
    netloc = urlsplit(f"{scheme}://{rest}").netloc
    if not netloc:
        return default_url
    ws_scheme = "ws" if scheme in ("http", "ws") else "wss"
    return f"{ws_scheme}://{netloc}{urlsplit(default_url).path}"


async def async_migrate_entry(hass: HomeAssistant, entry: BluettiConfigEntry) -> bool:
    """
    Bring an entry from an older release up to this one.

    Minor version 2: local Modbus is gone. Its connection settings leave the
    options, its entities leave the registry - otherwise they would stay
    there as "no longer provided" - and so do the firmware version and the
    local web page link it put on the device. An owner who had a connection
    gets a notice pointing at BLUETTI Modbus.
    """
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        modbus = entry.options.get("modbus") or {}
        entity_registry = er.async_get(hass)
        for reg_entry in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
            # <serial>_modbus_<field>; a cloud fn_code never starts so.
            if reg_entry.unique_id.partition("_")[2].startswith("modbus_"):
                entity_registry.async_remove(reg_entry.entity_id)
        device_registry = dr.async_get(hass)
        for sn in modbus:
            if device := device_registry.async_get_device(identifiers={(DOMAIN, sn)}):
                device_registry.async_update_device(
                    device.id, configuration_url=None, sw_version=None
                )
        ir.async_delete_issue(hass, DOMAIN, ISSUE_ID_MODBUS_DEPRECATED)
        if modbus:
            names = {
                product.get("sn"): product.get("name") or product.get("sn")
                for product in entry.data.get("products", [])
                if isinstance(product, dict)
            }
            ir.async_create_issue(
                hass,
                DOMAIN,
                ISSUE_ID_MODBUS_REMOVED,
                is_fixable=False,
                is_persistent=True,
                severity=ir.IssueSeverity.WARNING,
                learn_more_url=MODBUS_INTEGRATION_URL,
                translation_key="modbus_removed",
                translation_placeholders={
                    "devices": ", ".join(str(names.get(sn) or sn) for sn in modbus),
                },
            )
        options = {key: value for key, value in entry.options.items() if key != "modbus"}
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
        __LOGGER__.debug("Migrated BLUETTI entry to minor version 2")
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BluettiConfigEntry) -> bool:
    try:
        await APPLICATION_PROFILE.load_config(hass)

        enabled_devices = entry.options.get("devices", [])
        all_products_data: list[dict[str, Any]] = entry.data.get("products", [])
        all_products: list[UserProduct] = [
            UserProduct.model_validate(p) if isinstance(p, dict) else p
            for p in all_products_data
        ]

        """OAUTH2: get the access token."""
        try:
            implementation = (
                await config_entry_oauth2_flow.async_get_config_entry_implementation(
                    hass, entry
                )
            )
        except ValueError:
            # The OAuth2 implementation is resolved from the BLUETTI
            # Application Credential in HA storage. If that credential was
            # ever lost (e.g. a partial backup restore, or an entry that was
            # created without going through the config flow), setup would
            # otherwise fail with this same error forever. Re-import the
            # credential (a no-op if it's already there) and retry once
            # before giving up.
            __LOGGER__.warning(
                "BLUETTI OAuth implementation not found, re-importing the "
                "default credential and retrying"
            )
            await async_ensure_default_credential(hass)
            implementation = (
                await config_entry_oauth2_flow.async_get_config_entry_implementation(
                    hass, entry
                )
            )
        __LOGGER__.debug("OAuth implementation is: %s", implementation.__class__)

        httpSession = async_get_clientsession(hass)
        oAuth2Session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)
        auth = AsyncConfigEntryAuth(httpSession, oAuth2Session)

        authTokenRefresh = AuthTokenRefresh(hass,entry,oAuth2Session)
        authTokenRefresh.start_token_check()

        # start_token_check()'s own expiry check runs as a fire-and-forget
        # background task - it doesn't guarantee the token is fresh by the
        # time access_token is read below, so this must still run inline.
        await oAuth2Session.async_ensure_token_valid()
        access_token = oAuth2Session.token["access_token"]
        region = entry_gateway(entry.data)
        if entry.data.get(CONF_GATEWAY, region) != region:
            __LOGGER__.info(
                "The %s data center this entry recorded is no longer used; back on the %s one",
                entry.data[CONF_GATEWAY],
                region,
            )
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_GATEWAY: region})
        __LOGGER__.debug("Cloud gateway: %s (%s)", region, gateway_url(region))
        product_client = ProductClient(
            httpSession,
            gateway_url(region),
            access_token,
            on_auth_expired=lambda: hass.bus.fire(EVENT_TOKEN_EXPIRED),
        )
    except ConfigEntryAuthFailed:
        # Home Assistant's OAuth helper raises one when the sign-in server
        # refuses the refresh token: a sign-in is the only way out.
        raise
    except aiohttp.ClientResponseError as err:
        # Older Home Assistant versions raise the token request's own error.
        # A 4xx other than 429 is the sign-in server refusing the refresh
        # token; a 429 or a 5xx says nothing about it.
        if 400 <= err.status < 500 and err.status != 429:
            raise ConfigEntryAuthFailed(
                f"BLUETTI refused to renew the sign-in: {describe_error(err)}"
            ) from err
        raise ConfigEntryNotReady(f"BLUETTI setup failed: {describe_error(err)}") from err
    except Exception as err:
        raise ConfigEntryNotReady(f"BLUETTI setup failed: {describe_error(err)}") from err

    selected_products = [p for p in all_products if p.sn in enabled_devices]

    bluetti_devices = BluettiData(hass, selected_products)

    def _on_websocket_error(err: ApplicationRuntimeException) -> None:
        # Real-time push is degraded, not the whole integration - polling
        # still runs independently, so this is a WARNING, not the ERROR
        # severity the fully-broken oauth_expired issue uses.
        ir.async_create_issue(
            hass,
            DOMAIN,
            ISSUE_ID_WEBSOCKET_ERROR,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="websocket_error",
            translation_placeholders={"error": str(err)},
        )

    # Clear any issue a previous run of this entry left behind before
    # deciding whether this run has the same problem - same "first clear
    # old notify" pattern AuthTokenRefresh.start_token_check() uses for
    # oauth_expired, so an issue from an old, since-resolved failure doesn't
    # linger in Repairs forever.
    ir.async_delete_issue(hass, DOMAIN, ISSUE_ID_WEBSOCKET_ERROR)

    # x-app-ver must be this integration's own manifest.json version,
    # exactly as BLUETTI's own official client reads it (see BLUETTI_APP_KEY's
    # own comment in const.py) - not a hardcoded string that would drift
    # from the real installed version on the very next release.
    integration = await async_get_integration(hass, DOMAIN)

    # Register WebSocket
    ws_url = _websocket_url(
        oAuth2Session.token,
        websocket_base_url(region, APPLICATION_PROFILE.config["server"]["wss"]),
    )
    # Key names only, never values: enough to tell whether the cloud named a
    # data center ("host") for this account, without leaking the token.
    __LOGGER__.debug(
        "Websocket endpoint: %s (token keys: %s; expires_at: %s)",
        ws_url,
        ", ".join(sorted(oAuth2Session.token)),
        oAuth2Session.token.get("expires_at"),
    )
    stomp_client = StompClient(
        httpSession,
        ws_url,
        access_token,
        handler=bluetti_devices.web_socket_message_handler,
        on_auth_expired=lambda: hass.bus.fire(EVENT_TOKEN_EXPIRED),
        on_error=_on_websocket_error,
        app_key=BLUETTI_APP_KEY,
        app_ver=str(integration.version),
    )
    await stomp_client.connect()

    async def _async_close_websocket() -> None:
        try:
            await stomp_client.disconnect()
        except Exception as e:
            __LOGGER__.warning("Error while disconnecting websocket: %s", e)

    # Home Assistant runs the on_unload callbacks after any setup that does
    # not return True, a cancelled one included, as well as on unload. A
    # setup cancelled while the cloud does not answer (a reload behind a
    # proxy that drops the request) skips any except clause here, so this is
    # the one place that closes the websocket on every path.
    entry.async_on_unload(_async_close_websocket)

    coordinators: dict[str, BluettiDeviceCoordinator] = {}
    for device in bluetti_devices.devices:
        device._api_client = product_client
        device.name = device.sn
        device._hass = hass
        device._entry = entry
        device._entry_id = entry.entry_id
        coordinators[device.device_id] = BluettiDeviceCoordinator(
            hass, entry, device, on_auth_rejected=authTokenRefresh.async_force_refresh
        )

    # Assigned before the first refresh below, not after: a device already
    # unbound in the cloud triggers _handle_unbind() during that refresh,
    # which needs runtime_data to exist to remove the device - otherwise
    # it's set up anyway once this entry's runtime_data is assigned.
    entry.runtime_data = BluettiRuntimeData(
        auth=auth,
        bluetti_devices=bluetti_devices,
        stomp_client=stomp_client,
        coordinators=coordinators,
    )

    # Each device's first refresh is an independent network round-trip, so
    # run them concurrently instead of one-by-one - otherwise setup time
    # scales linearly with the number of devices on the account.
    #
    # return_exceptions=True so one device failing doesn't leave the other
    # devices' refreshes running as orphaned, uncancelled tasks in the
    # background - plain gather() propagates the first exception without
    # waiting for (or cancelling) the rest.
    results = await asyncio.gather(
        *(coordinator.async_config_entry_first_refresh() for coordinator in coordinators.values()),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, BaseException):
            raise result

    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)

    # Reload the entry when the options flow adds more devices.
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    __LOGGER__.info("bluetti init ok")

    return True


async def _async_update_listener(hass: HomeAssistant, entry: BluettiConfigEntry) -> None:
    """Reload the entry when its options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: BluettiConfigEntry) -> bool:
    """Unload a config entry."""
    # No explicit websocket or coordinator shutdown here: setup registers
    # the websocket's close, and DataUpdateCoordinator (constructed
    # with config_entry=entry) its own async_shutdown, via
    # config_entry.async_on_unload - calling them again here would run their
    # connection-closing side effects twice.
    return await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)

async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: BluettiConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """
    Allow removing a single BLUETTI device from an existing entry.

    Home Assistant calls this when the user clicks "Delete" on a device's
    page; returning True lets it sever the device<->entry link (and cascade
    to that device's entities) on its own. This only needs to stop polling
    the device and drop it from the enabled-devices list, so a reload
    doesn't recreate it - the same bookkeeping BluettiDevice._handle_unbind
    does when the cloud reports the device unbound, minus the registry
    cleanup and reload that HA already handles for a user-initiated removal.
    """
    device_ids = {
        identifier for domain, identifier in device_entry.identifiers if domain == DOMAIN
    }
    if not device_ids:
        return False

    runtime_data = getattr(entry, "runtime_data", None)
    if runtime_data:
        runtime_data.bluetti_devices.devices = [
            d for d in runtime_data.bluetti_devices.devices if d.device_id not in device_ids
        ]
        for device_id in device_ids:
            coordinator = runtime_data.coordinators.pop(device_id, None)
            if coordinator:
                await coordinator.async_shutdown()

    current_devices = entry.options.get("devices", [])
    new_devices = [d for d in current_devices if d not in device_ids]
    if new_devices != current_devices:
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "devices": new_devices}
        )

    return True


async def async_remove_entry(hass: HomeAssistant, entry: BluettiConfigEntry) -> None:
    """Handle removal of an entry."""
    runtime_data = getattr(entry, "runtime_data", None)
    if runtime_data:
        try:
            await runtime_data.stomp_client.disconnect()
        except Exception as e:
            __LOGGER__.warning("Error while disconnecting websocket: %s", e)

    device_registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        device_registry.async_remove_device(device.id)

    entity_registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        entity_registry.async_remove(entity.entity_id)

    store: storage.Store[Any] = storage.Store(hass, 1, f"{DOMAIN}_data_{entry.entry_id}.json")
    await store.async_remove()
