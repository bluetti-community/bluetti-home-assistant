"""Tests for the OAuth2 device-selection config flow step (oauth.py)."""

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_RECONFIGURE
from homeassistant.helpers.json import JSONEncoder
from pybluetti import HttpStatusException, UnifyResponse, UserProduct
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bluetti.const import ACCOUNT_UNIQUE_ID, DOMAIN, INTEGRATION_NAME
from custom_components.bluetti.oauth import OAuth2FlowHandler


def _make_flow(hass) -> OAuth2FlowHandler:
    flow = OAuth2FlowHandler()
    flow.hass = hass
    flow.context = {}
    flow._oauth_data = {
        "auth_implementation": "bluetti",
        "token": {"access_token": "tok", "expires_at": 9999999999},
    }
    return flow


async def test_new_entry_products_are_json_serializable(hass):
    flow = _make_flow(hass)
    flow._products = [UserProduct(sn="SN1", name="Device 1", stateList=[], online="1")]
    flow._product_client = AsyncMock()
    flow._product_client.bind_devices.return_value = UnifyResponse(msgId="1", msgCode=0)

    result = await flow.async_step_select_devices(user_input={"devices": ["SN1"]})

    assert result["type"] == "create_entry"
    stored_products = result["data"]["products"]
    assert all(isinstance(p, dict) for p in stored_products)
    # Must not raise: this is what Home Assistant does to persist the entry.
    json.dumps(result["data"], cls=JSONEncoder)


async def test_new_entry_gets_account_unique_id(hass):
    flow = _make_flow(hass)
    flow._products = [UserProduct(sn="SN1", name="Device 1", stateList=[], online="1")]
    flow._product_client = AsyncMock()

    await flow.async_step_select_devices(user_input={"devices": ["SN1"]})

    assert flow.unique_id == ACCOUNT_UNIQUE_ID


async def test_merge_into_existing_entry_by_unique_id(hass):
    existing_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT_UNIQUE_ID,
        title=f"{INTEGRATION_NAME} Power Integration",
        data={"products": [{"sn": "SN0", "name": "Existing", "stateList": [], "online": "1"}]},
        options={"devices": ["SN0"]},
    )
    existing_entry.add_to_hass(hass)

    flow = _make_flow(hass)
    # Merging into an existing entry is only allowed for a reauth/reconfigure
    # re-run - a plain "Add Integration" flow finding an existing entry
    # rejects it as already_configured instead (see the second-account test).
    flow.context["source"] = SOURCE_RECONFIGURE
    flow._products = [UserProduct(sn="SN1", name="New Device", stateList=[], online="1")]
    flow._product_client = AsyncMock()
    flow._product_client.bind_devices.return_value = UnifyResponse(msgId="1", msgCode=0)

    result = await flow.async_step_select_devices(user_input={"devices": ["SN1"]})

    assert result["type"] == "abort"
    assert result["reason"] == "success"

    updated = hass.config_entries.async_get_entry(existing_entry.entry_id)
    assert set(updated.options["devices"]) == {"SN0", "SN1"}
    stored_sns = {p["sn"] for p in updated.data["products"]}
    assert stored_sns == {"SN0", "SN1"}
    # Must not raise: this is what Home Assistant does to persist the entry.
    json.dumps(dict(updated.data), cls=JSONEncoder)


async def test_legacy_entry_without_unique_id_is_adopted(hass):
    """Entries created before ACCOUNT_UNIQUE_ID existed must still be found."""
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=None,
        title=f"{INTEGRATION_NAME} Power Integration",
        data={"products": []},
        options={"devices": []},
    )
    legacy_entry.add_to_hass(hass)

    flow = _make_flow(hass)
    flow.context["source"] = SOURCE_RECONFIGURE
    flow._products = [UserProduct(sn="SN1", name="New Device", stateList=[], online="1")]
    flow._product_client = AsyncMock()
    flow._product_client.bind_devices.return_value = UnifyResponse(msgId="1", msgCode=0)

    result = await flow.async_step_select_devices(user_input={"devices": ["SN1"]})

    assert result["type"] == "abort"
    assert result["reason"] == "success"

    updated = hass.config_entries.async_get_entry(legacy_entry.entry_id)
    assert updated.unique_id == ACCOUNT_UNIQUE_ID
    assert updated.options["devices"] == ["SN1"]


async def test_second_account_via_fresh_flow_aborts_already_configured(hass):
    """
    A plain (non-reauth/reconfigure) flow rejects a second account.

    Regression test: authenticating a different BLUETTI account through a
    fresh "Add Integration" flow while one is already configured used to
    silently merge into the existing entry and overwrite its stored token,
    leaving the first account's retained devices inaccessible. It must
    instead abort cleanly, before even calling bind_devices() (otherwise a
    rejected setup still performs a real, wasted cloud-side bind).
    """
    existing_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT_UNIQUE_ID,
        title=f"{INTEGRATION_NAME} Power Integration",
        data={
            "auth_implementation": "bluetti",
            "token": {"access_token": "original-token"},
            "products": [{"sn": "SN0", "name": "Existing", "stateList": [], "online": "1"}],
        },
        options={"devices": ["SN0"]},
    )
    existing_entry.add_to_hass(hass)

    flow = _make_flow(hass)
    # _make_flow's flow.context == {} - self.source is None, matching a
    # real "Add Integration" flow (never reauth/reconfigure).
    flow._products = [UserProduct(sn="SN1", name="Second Account Device", stateList=[], online="1")]
    flow._product_client = AsyncMock()
    flow._product_client.bind_devices.return_value = UnifyResponse(msgId="1", msgCode=0)

    result = await flow.async_step_select_devices(user_input={"devices": ["SN1"]})

    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"
    flow._product_client.bind_devices.assert_not_awaited()

    updated = hass.config_entries.async_get_entry(existing_entry.entry_id)
    assert updated.data["token"] == {"access_token": "original-token"}
    assert updated.options["devices"] == ["SN0"]


async def test_bind_devices_failure_aborts_cannot_connect(hass):
    flow = _make_flow(hass)
    flow._product_client = AsyncMock()
    flow._product_client.bind_devices.side_effect = RuntimeError("boom")

    result = await flow.async_step_select_devices(user_input={"devices": ["SN1"]})

    assert result["type"] == "abort"
    assert result["reason"] == "cannot_connect"


async def test_bind_devices_rejected_response_aborts_cannot_connect(hass):
    """
    A rejected bind (nonzero msgCode) must not be treated as success.

    Regression test: bind_devices() returns UnifyResponse | str and does not
    raise on a rejected bind - the result used to be discarded entirely, so
    the flow created a config entry for devices the cloud never bound.
    """
    flow = _make_flow(hass)
    flow._products = [UserProduct(sn="SN1", name="Device 1", stateList=[], online="1")]
    flow._product_client = AsyncMock()
    flow._product_client.bind_devices.return_value = UnifyResponse(msgId="1", msgCode=1)

    result = await flow.async_step_select_devices(user_input={"devices": ["SN1"]})

    assert result["type"] == "abort"
    assert result["reason"] == "cannot_connect"


async def test_new_entry_only_caches_selected_products(hass):
    """
    Regression test: entry.data["products"] used to cache every product on
    the account, not just the ones the user actually selected. A device
    left unselected here (SN2) would then, when added later, look like it
    was already cached and reuse this stale snapshot instead of a fresh
    fetch.
    """
    flow = _make_flow(hass)
    flow._products = [
        UserProduct(sn="SN1", name="Device 1", stateList=[], online="1"),
        UserProduct(sn="SN2", name="Device 2", stateList=[], online="1"),
    ]
    flow._product_client = AsyncMock()
    flow._product_client.bind_devices.return_value = UnifyResponse(msgId="1", msgCode=0)

    result = await flow.async_step_select_devices(user_input={"devices": ["SN1"]})

    assert result["type"] == "create_entry"
    stored_sns = {p["sn"] for p in result["data"]["products"]}
    assert stored_sns == {"SN1"}


async def test_get_user_products_failure_aborts_cannot_connect(hass):
    flow = _make_flow(hass)

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(side_effect=RuntimeError("boom"))
        result = await flow.async_step_select_devices(user_input=None)

    assert result["type"] == "abort"
    assert result["reason"] == "cannot_connect"


async def test_get_user_products_timeout_says_so_in_the_log(hass, caplog):
    # A cloud that never answers raises a bare TimeoutError, whose text is
    # empty: the log used to end on "Failed to fetch BLUETTI products: " (#92).
    flow = _make_flow(hass)

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(side_effect=TimeoutError())
        result = await flow.async_step_select_devices(user_input=None)

    assert result["reason"] == "cannot_connect"
    assert mock_client_cls.return_value.get_user_products_v2.await_count == 2
    assert "Failed to fetch BLUETTI products: no answer in time" in caplog.text


async def test_get_user_products_retries_once_on_a_transient_gateway_error(hass):
    # A lone 504 on this call aborted a real reauthentication the user then
    # had to redo (2026-09-19); one immediate retry absorbs it.
    flow = _make_flow(hass)
    products = SimpleNamespace(
        data=[UserProduct(sn="SN1", stateList=[], online="1", model="Balco260", name="B")],
        is_ok=lambda: True,
    )

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(
            side_effect=[HttpStatusException(504, "Gateway Timeout"), products]
        )
        result = await flow.async_step_select_devices(user_input=None)

    assert result["type"] == "form"
    assert mock_client_cls.return_value.get_user_products_v2.await_count == 2


async def test_get_user_products_failed_envelope_aborts_cannot_connect(hass):
    flow = _make_flow(hass)

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(
            return_value=SimpleNamespace(data=None, is_ok=lambda: False)
        )
        result = await flow.async_step_select_devices(user_input=None)

    assert result["type"] == "abort"
    assert result["reason"] == "cannot_connect"


async def test_no_devices_available_aborts(hass):
    flow = _make_flow(hass)

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(
            return_value=SimpleNamespace(data=[], is_ok=lambda: True)
        )
        result = await flow.async_step_select_devices(user_input=None)

    assert result["type"] == "abort"
    assert result["reason"] == "no_devices_available"


async def test_all_devices_exists_aborts(hass):
    existing_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT_UNIQUE_ID,
        title=f"{INTEGRATION_NAME} Power Integration",
        data={"products": []},
        options={"devices": ["SN1"]},
    )
    existing_entry.add_to_hass(hass)

    flow = _make_flow(hass)
    product = UserProduct(sn="SN1", name="Already Added", stateList=[], online="1")

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(
            return_value=SimpleNamespace(data=[product], is_ok=lambda: True)
        )
        result = await flow.async_step_select_devices(user_input=None)

    assert result["type"] == "abort"
    assert result["reason"] == "all_devices_exists"


async def test_reconfigure_token_updates_existing_entry(hass):
    """When re-running the flow for an existing entry_id, only the token is refreshed."""
    existing_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT_UNIQUE_ID,
        title=f"{INTEGRATION_NAME} Power Integration",
        data={"auth_implementation": "bluetti", "token": {"access_token": "old"}, "products": []},
        options={"devices": []},
    )
    existing_entry.add_to_hass(hass)

    flow = _make_flow(hass)
    flow.context = {"entry_id": existing_entry.entry_id}
    product = UserProduct(sn="SN1", name="Device", stateList=[], online="1")

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls, \
         patch.object(hass.config_entries, "async_schedule_reload"):
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(
            return_value=SimpleNamespace(data=[product], is_ok=lambda: True)
        )
        result = await flow.async_step_select_devices(user_input=None)

    assert result["type"] == "abort"
    assert result["reason"] == "success"

    updated = hass.config_entries.async_get_entry(existing_entry.entry_id)
    assert updated.data["token"] == {"access_token": "tok", "expires_at": 9999999999}
    assert updated.data["auth_implementation"] == "bluetti"


async def _sign_in_again(hass, entry, source):
    flow = _make_flow(hass)
    flow.context = {"source": source, "entry_id": entry.entry_id}
    product = UserProduct(sn="SN1", name="Device", stateList=[], online="1")

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls, \
         patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(
            return_value=SimpleNamespace(data=[product], is_ok=lambda: True)
        )
        result = await flow.async_step_select_devices(user_input=None)
    return result, mock_reload


def _signed_in_entry(hass) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT_UNIQUE_ID,
        title=f"{INTEGRATION_NAME} Power Integration",
        data={"auth_implementation": "bluetti", "token": {"access_token": "old"}, "products": []},
        options={"devices": []},
    )
    entry.add_to_hass(hass)
    return entry


async def test_a_new_sign_in_reloads_an_entry_whose_setup_failed(hass):
    # A failed setup registers no update listener, so storing the token
    # alone would leave the entry failing on the old one.
    entry = _signed_in_entry(hass)

    result, mock_reload = await _sign_in_again(hass, entry, SOURCE_REAUTH)

    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    assert entry.data["token"] == {"access_token": "tok", "expires_at": 9999999999}
    mock_reload.assert_called_once_with(entry.entry_id)


async def test_a_new_sign_in_leaves_the_reload_to_a_loaded_entrys_listener(hass):
    entry = _signed_in_entry(hass)
    reloads = []

    async def _listener(hass, entry):
        reloads.append(entry.entry_id)

    entry.add_update_listener(_listener)

    result, mock_reload = await _sign_in_again(hass, entry, SOURCE_RECONFIGURE)
    await hass.async_block_till_done()

    assert result["reason"] == "success"
    assert reloads == [entry.entry_id]
    mock_reload.assert_not_called()


async def test_reconfigure_token_missing_entry_aborts(hass):
    """entry_id in context but the entry itself is gone (e.g. removed mid-flow)."""
    flow = _make_flow(hass)
    flow.context = {"entry_id": "does-not-exist"}
    product = UserProduct(sn="SN1", name="Device", stateList=[], online="1")

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(
            return_value=SimpleNamespace(data=[product], is_ok=lambda: True)
        )
        result = await flow.async_step_select_devices(user_input=None)

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_failed"


async def test_a_token_rejected_by_the_global_gateway_is_served_from_the_eu_one(hass):
    # bluetti-official/bluetti-home-assistant#172: a German account's fresh
    # token gets msgCode 805 from gw.bluettipower.com and 200 from
    # gwde.bluettipower.com. The flow finds the data center itself and
    # records it in the entry, so setup and later device additions use it.
    flow = _make_flow(hass)
    rejected = UnifyResponse(msgId="1", msgCode=805)
    served = SimpleNamespace(
        data=[UserProduct(sn="SN1", stateList=[], online="1", model="Balco260", name="B")],
        is_ok=lambda: True,
    )
    urls: list[str] = []

    def _client(session, url, token, on_auth_expired=None):
        urls.append(url)
        client = AsyncMock()
        client.get_user_products_v2 = AsyncMock(return_value=rejected if "gwde" not in url else served)
        client.bind_devices = AsyncMock(return_value=UnifyResponse(msgId="1", msgCode=0))
        return client

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient", side_effect=_client):
        result = await flow.async_step_select_devices(user_input=None)
        assert result["type"] == "form"
        result = await flow.async_step_select_devices(user_input={"devices": ["SN1"]})

    assert result["type"] == "create_entry"
    assert result["data"]["gateway"] == "eu"
    # Probed global then EU; the client used afterwards is on the EU gateway.
    assert urls[:2] == ["https://gw.bluettipower.com", "https://gwde.bluettipower.com"]
    assert urls[-1] == "https://gwde.bluettipower.com"


async def test_an_account_the_global_gateway_serves_records_global(hass):
    flow = _make_flow(hass)
    served = SimpleNamespace(
        data=[UserProduct(sn="SN1", stateList=[], online="1", model="Balco260", name="B")],
        is_ok=lambda: True,
    )

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(return_value=served)
        mock_client_cls.return_value.bind_devices = AsyncMock(
            return_value=UnifyResponse(msgId="1", msgCode=0)
        )
        await flow.async_step_select_devices(user_input=None)
        result = await flow.async_step_select_devices(user_input={"devices": ["SN1"]})

    assert result["type"] == "create_entry"
    assert result["data"]["gateway"] == "global"
    # One fetch only: the global gateway answered, nothing else was asked.
    assert mock_client_cls.return_value.get_user_products_v2.await_count == 1



def _listing(*products):
    return UnifyResponse[list[UserProduct]](msgId="1", msgCode=0, data=list(products))


def _device(sn, model, support_network):
    return UserProduct(
        sn=sn, name=sn, model=model, stateList=[], online="1", supportNetwork=support_network
    )


async def test_device_without_cloud_access_is_not_offered(hass, caplog):
    flow = _make_flow(hass)
    caplog.set_level(logging.INFO, "custom_components.bluetti.gateway")

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(
            return_value=_listing(
                _device("SN1", "AC240P", "1"),
                _device("SN2", "EB3A", "0"),
                _device("SN3", "Balco260", None),
            )
        )
        result = await flow.async_step_select_devices(user_input=None)

    assert result["type"] == "form"
    offered = result["data_schema"].schema["devices"].options
    assert set(offered) == {"SN1", "SN3"}
    assert "['EB3A']" in caplog.text
    assert "SN2" not in caplog.text


async def test_only_devices_without_cloud_access_aborts_and_logs_the_models(hass, caplog):
    flow = _make_flow(hass)

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(
            return_value=_listing(_device("SN2", "EB3A", "0"))
        )
        result = await flow.async_step_select_devices(user_input=None)

    assert result["reason"] == "no_devices_available"
    assert "The global data center lists 1 device(s)" in caplog.text
    assert "['EB3A']" in caplog.text
    assert "SN2" not in caplog.text


async def test_empty_list_logs_the_data_center(hass, caplog):
    flow = _make_flow(hass)

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls:
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(return_value=_listing())
        result = await flow.async_step_select_devices(user_input=None)

    assert result["reason"] == "no_devices_available"
    assert "The global data center lists 0 device(s)" in caplog.text


async def test_reconfigure_keeps_working_when_no_device_has_cloud_access(hass):
    entry = MockConfigEntry(domain=DOMAIN, data={"token": {"access_token": "old"}})
    entry.add_to_hass(hass)
    flow = _make_flow(hass)
    flow.context = {"entry_id": entry.entry_id}

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient") as mock_client_cls, \
         patch.object(hass.config_entries, "async_schedule_reload"):
        mock_client_cls.return_value.get_user_products_v2 = AsyncMock(
            return_value=_listing(_device("SN2", "EB3A", "0"))
        )
        result = await flow.async_step_select_devices(user_input=None)

    assert result["reason"] == "success"
    assert entry.data["token"] == flow._oauth_data["token"]


async def test_reconfigure_brings_an_entry_on_the_us_data_center_back(hass):
    # #131: gwpry answers any account with placeholder values, so a sign-in
    # that started there stayed there. The search now starts at the default.
    entry = MockConfigEntry(domain=DOMAIN, data={"token": {"access_token": "old"}, "gateway": "us"})
    entry.add_to_hass(hass)
    flow = _make_flow(hass)
    flow.context = {"entry_id": entry.entry_id}
    urls: list[str] = []

    def _client(session, url, token, on_auth_expired=None):
        urls.append(url)
        client = AsyncMock()
        client.get_user_products_v2 = AsyncMock(return_value=_listing(_device("SN1", "EP2000", "1")))
        return client

    with patch("custom_components.bluetti.oauth.async_get_clientsession"), \
         patch("custom_components.bluetti.oauth.ProductClient", side_effect=_client), \
         patch.object(hass.config_entries, "async_schedule_reload"):
        result = await flow.async_step_select_devices(user_input=None)

    assert result["reason"] == "success"
    assert urls[0] == "https://gw.bluettipower.com"
    assert entry.data["gateway"] == "global"
