"""Tests for BluettiDeviceCoordinator."""

import logging
import time
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util
from pybluetti import ApplicationRuntimeException, HttpStatusException
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.bluetti.cloud_retry import (
    CloudUnreachableError,
    RefreshDeferredError,
)
from custom_components.bluetti.const import DOMAIN
from custom_components.bluetti.coordinator import (
    PUSH_REFRESH_SPACING,
    RETRY_INTERVAL,
    UPDATE_INTERVAL,
    BluettiDeviceCoordinator,
)
from custom_components.bluetti.models import BluettiDevice


def _make_device() -> BluettiDevice:
    return BluettiDevice(device_id="SN1", on_line="1", name="Test", sn="SN1", model="AC200L")


async def test_coordinator_links_itself_to_the_device(hass):
    device = _make_device()
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)

    assert device.coordinator is coordinator
    assert coordinator.device is device


async def test_coordinator_update_success(hass):
    device = _make_device()
    device.async_refresh_from_api = AsyncMock()
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    data = await coordinator._async_update_data()

    assert data is device
    device.async_refresh_from_api.assert_awaited_once()


async def test_coordinator_raises_update_failed_on_generic_error(hass):
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(side_effect=RuntimeError("boom"))
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_coordinator_raises_update_failed_on_non_auth_api_error(hass):
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=500, errMessage="server error")
    )
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


# 801 (no token) and 803 (token fails verification) are what the gateways
# answer, with HTTP 200, for a missing or a tampered token - checked on gw
# and gwde on 2026-11-06. 805 is the expired / other-data-center one, 800 an
# access token the cloud calls expired well before its expires_at.
@pytest.mark.parametrize("msg_code", [401, 800, 801, 803, 805])
async def test_coordinator_raises_auth_failed_on_auth_error_codes(hass, msg_code):
    # No refresh hook wired (the default): straight to reauthentication.
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=msg_code, errMessage="unauthorized")
    )
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_a_rejected_token_is_refreshed_before_asking_for_a_sign_in(hass, caplog):
    # Seen on a real account (2026-09-19): a token the SSO had issued for
    # 31 days rejected with 805 after 2.9 days, refresh token at hand. The
    # refresh hook gets a go first; when it stores a new token the entry
    # reloads on its own and this poll just fails once, without reauth.
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=805, errMessage="expired")
    )
    entry = MockConfigEntry(domain=DOMAIN, data={"token": {"expires_at": time.time() + 28 * 86400}})
    entry.add_to_hass(hass)
    refresh = AsyncMock(return_value=True)

    coordinator = BluettiDeviceCoordinator(hass, entry, device, on_auth_rejected=refresh)
    with caplog.at_level(logging.INFO), pytest.raises(UpdateFailed, match=r"expired \(code 805\)"):
        await coordinator._async_update_data()

    refresh.assert_awaited_once()
    assert "rejected the access token (code 805) 28.0 days before its announced expiry" in caplog.text
    assert "access token refreshed after the cloud rejected it" in caplog.text


async def test_a_healed_rejection_keeps_the_values_already_shown(hass, caplog):
    # The refresh stored a new token and the entry reloads on its own: this
    # poll keeps the last values instead of failing, so no "Error fetching"
    # ERROR follows the line saying the token was refreshed.
    device = _make_device()
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    refresh = AsyncMock(return_value=True)
    coordinator = BluettiDeviceCoordinator(hass, entry, device, on_auth_rejected=refresh)
    device.async_refresh_from_api = AsyncMock()
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=805, errMessage="expired")
    )
    with caplog.at_level(logging.INFO):
        await coordinator.async_refresh()
    refresh.assert_awaited_once()
    assert coordinator.last_update_success is True
    assert coordinator.data is device
    assert "access token refreshed after the cloud rejected it" in caplog.text
    assert "Error fetching" not in caplog.text
    # Not a ridden-out failure: the tolerance is left for real outages.
    assert coordinator._failed_polls == 0


async def test_a_rejection_with_no_new_token_still_fails_at_once(hass):
    # Values already shown, but the refresh stored nothing: no ride-out.
    device = _make_device()
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    refresh = AsyncMock(side_effect=CloudUnreachableError("dns"))
    coordinator = BluettiDeviceCoordinator(hass, entry, device, on_auth_rejected=refresh)
    device.async_refresh_from_api = AsyncMock()
    await coordinator.async_refresh()
    device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=805, errMessage="expired")
    )
    with pytest.raises(UpdateFailed, match=r"expired \(code 805\)"):
        await coordinator._async_update_data()


async def test_a_rejected_token_is_not_a_sign_in_when_the_cloud_is_unreachable(hass, caplog):
    # 805 arriving while DNS is failing: the refresh cannot say whether the
    # credentials are still good, so the poll fails and Home Assistant
    # retries - no sign-in request the owner cannot act on (#65).
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=805, errMessage="expired")
    )
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    refresh = AsyncMock(side_effect=CloudUnreachableError("dns"))

    coordinator = BluettiDeviceCoordinator(hass, entry, device, on_auth_rejected=refresh)
    with caplog.at_level(logging.WARNING), pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    refresh.assert_awaited_once()
    assert "The rejected token was not refreshed" in caplog.text


async def test_a_rejected_token_is_not_a_sign_in_when_the_refresh_was_deferred(hass, caplog):
    # The cloud dropped a token 30 days inside its life, moments after a
    # refresh. Declining to refresh again says nothing about the credentials,
    # so the poll fails and Home Assistant retries - it does not ask the owner
    # to sign in (#65).
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=805, errMessage="expired")
    )
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    refresh = AsyncMock(side_effect=RefreshDeferredError("a refresh was made moments ago"))

    coordinator = BluettiDeviceCoordinator(hass, entry, device, on_auth_rejected=refresh)
    with caplog.at_level(logging.WARNING), pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    refresh.assert_awaited_once()
    assert "a refresh was made moments ago" in caplog.text


async def test_a_rejected_token_that_cannot_be_refreshed_needs_a_sign_in(hass):
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=805, errMessage="expired")
    )
    entry = MockConfigEntry(domain=DOMAIN)  # no token data at all: no expiry line either
    entry.add_to_hass(hass)
    refresh = AsyncMock(return_value=False)

    coordinator = BluettiDeviceCoordinator(hass, entry, device, on_auth_rejected=refresh)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()

    refresh.assert_awaited_once()


async def test_a_lone_transient_gateway_error_is_retried_once(hass):
    # #53: a single HTTP 504 after ~10 s, with the next poll succeeding,
    # failed the whole poll - every entity unavailable for 30 s and an ERROR
    # in the log. One immediate retry absorbs it.
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(
        side_effect=[HttpStatusException(504, "Gateway Timeout"), None]
    )
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    data = await coordinator._async_update_data()

    assert data is device
    assert device.async_refresh_from_api.await_count == 2


async def test_a_second_transient_failure_fails_the_poll_naming_the_cause(hass):
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(
        side_effect=HttpStatusException(504, "Gateway Timeout", data="<html>")
    )
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    with pytest.raises(UpdateFailed, match=r"HTTP 504 Gateway Timeout \(code 504\)"):
        await coordinator._async_update_data()

    assert device.async_refresh_from_api.await_count == 2


@pytest.mark.parametrize("err", [TimeoutError(), aiohttp.ClientConnectionError("reset")])
async def test_a_timeout_or_connection_error_is_retried_once(hass, err):
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(side_effect=[err, None])
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    data = await coordinator._async_update_data()

    assert data is device
    assert device.async_refresh_from_api.await_count == 2


@pytest.mark.parametrize(
    ("err", "described"),
    [
        (TimeoutError(), "no answer in time"),
        (aiohttp.ClientConnectionError(), "ClientConnectionError"),
        (aiohttp.ClientConnectionError("reset"), "reset"),
    ],
)
async def test_a_failure_with_no_text_still_says_what_happened(hass, err, described):
    # A bare TimeoutError has no text: the message used to end on "cloud: ".
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(side_effect=err)
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    with pytest.raises(UpdateFailed) as raised:
        await coordinator._async_update_data()

    assert str(raised.value) == f"Error communicating with BLUETTI cloud: {described}"


async def test_a_non_transient_http_error_is_not_retried(hass):
    # A 404 (or any 4xx but the auth codes) is not a gateway hiccup.
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(side_effect=HttpStatusException(404, "Not Found"))
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    with pytest.raises(UpdateFailed, match="HTTP 404 Not Found"):
        await coordinator._async_update_data()

    assert device.async_refresh_from_api.await_count == 1


async def test_an_api_msg_code_is_not_retried(hass):
    # An API-level failure (HTTP 200, non-zero msgCode in the body) is not a
    # gateway error, even when the code happens to look like one.
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=504, errMessage="server says no")
    )
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    with pytest.raises(UpdateFailed, match=r"server says no \(code 504\)"):
        await coordinator._async_update_data()

    assert device.async_refresh_from_api.await_count == 1


async def test_an_auth_error_on_the_http_layer_is_still_reauth(hass):
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(side_effect=HttpStatusException(401, "Unauthorized"))
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


def _coordinator_with_values(hass) -> BluettiDeviceCoordinator:
    """A coordinator that has already polled once, so it has values to keep."""
    device = _make_device()
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    coordinator = BluettiDeviceCoordinator(hass, entry, device)
    coordinator.data = device
    return coordinator


async def test_a_cloud_blip_keeps_the_last_values(hass):
    # The BLUETTI cloud drops out for a few seconds at a time and the
    # official app loses the device with it (#63). Sending every entity to
    # unavailable for that is what had owners guarding their automations
    # with "for:" delays.
    coordinator = _coordinator_with_values(hass)
    coordinator.device.async_refresh_from_api = AsyncMock(
        side_effect=HttpStatusException(504, "Gateway Time-out")
    )

    assert await coordinator._async_update_data() is coordinator.device


async def test_the_entities_go_unavailable_once_it_is_not_a_blip(hass):
    coordinator = _coordinator_with_values(hass)
    coordinator.device.async_refresh_from_api = AsyncMock(
        side_effect=HttpStatusException(504, "Gateway Time-out")
    )

    for _ in range(2):
        await coordinator._async_update_data()

    with pytest.raises(UpdateFailed, match="504"):
        await coordinator._async_update_data()


async def test_a_poll_that_succeeds_forgives_the_ones_before_it(hass):
    coordinator = _coordinator_with_values(hass)
    device = coordinator.device
    device.async_refresh_from_api = AsyncMock(
        side_effect=HttpStatusException(504, "Gateway Time-out")
    )
    await coordinator._async_update_data()
    await coordinator._async_update_data()

    device.async_refresh_from_api = AsyncMock()
    await coordinator._async_update_data()

    # Two more blips are ridden out again, where an unforgiven counter
    # would have failed on the first.
    device.async_refresh_from_api = AsyncMock(
        side_effect=HttpStatusException(504, "Gateway Time-out")
    )
    assert await coordinator._async_update_data() is device


async def test_an_expired_token_is_never_ridden_out(hass):
    # A blip is worth waiting through; a rejected token is not - it needs
    # the sign-in path at once.
    coordinator = _coordinator_with_values(hass)
    coordinator.device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=805, errMessage="token have expired")
    )

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_a_first_poll_that_fails_has_nothing_to_keep(hass):
    device = _make_device()
    device.async_refresh_from_api = AsyncMock(
        side_effect=HttpStatusException(504, "Gateway Time-out")
    )
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    coordinator = BluettiDeviceCoordinator(hass, entry, device)

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_an_api_error_that_is_not_the_token_is_ridden_out_too(hass):
    # A 500 from the cloud is as transient as a 504; only an expired token
    # is not. Past the tolerance it fails like any other.
    coordinator = _coordinator_with_values(hass)
    coordinator.device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=500, errMessage="server error")
    )

    assert await coordinator._async_update_data() is coordinator.device
    await coordinator._async_update_data()

    with pytest.raises(UpdateFailed, match="500"):
        await coordinator._async_update_data()


async def test_a_network_failure_is_ridden_out_like_a_cloud_one(hass):
    # Not everything arrives as an API error: a dropped connection or a
    # bug in the client lands here, and a single one of those is no more
    # worth flipping the entities for.
    coordinator = _coordinator_with_values(hass)
    coordinator.device.async_refresh_from_api = AsyncMock(side_effect=RuntimeError("boom"))

    assert await coordinator._async_update_data() is coordinator.device
    await coordinator._async_update_data()

    with pytest.raises(UpdateFailed, match="boom"):
        await coordinator._async_update_data()


async def test_the_not_refreshed_warning_is_logged_once_per_episode(hass, caplog):
    # The same decision repeats on every poll while the cloud keeps refusing
    # the token, and every refresh in that time reloads the entry - one log
    # carried the line 178 times in ten hours (#65). WARNING once, DEBUG after,
    # across the reload; a poll that goes through ends the episode.
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    rejected = ApplicationRuntimeException(msgCode=805, errMessage="expired")
    refresh = AsyncMock(side_effect=RefreshDeferredError("a refresh was made moments ago"))

    def _levels():
        return [r.levelno for r in caplog.records if "keeping the sign-in" in r.message]

    first = _make_device()
    first.async_refresh_from_api = AsyncMock(side_effect=rejected)
    with caplog.at_level(logging.DEBUG), pytest.raises(UpdateFailed):
        await BluettiDeviceCoordinator(hass, entry, first, on_auth_rejected=refresh)._async_update_data()
    assert _levels() == [logging.WARNING]

    caplog.clear()
    again = _make_device()  # what the reload after a refresh builds
    again.async_refresh_from_api = AsyncMock(side_effect=rejected)
    with caplog.at_level(logging.DEBUG), pytest.raises(UpdateFailed):
        await BluettiDeviceCoordinator(hass, entry, again, on_auth_rejected=refresh)._async_update_data()
    assert _levels() == [logging.DEBUG]

    recovered = _make_device()
    recovered.async_refresh_from_api = AsyncMock(side_effect=[None, rejected])
    coordinator = BluettiDeviceCoordinator(hass, entry, recovered, on_auth_rejected=refresh)
    await coordinator._async_update_data()
    caplog.clear()
    with caplog.at_level(logging.DEBUG), pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert _levels() == [logging.WARNING]


async def test_a_ridden_out_timeout_says_what_failed(hass, caplog):
    # A bare TimeoutError has no text: the line used to end on "values: ".
    coordinator = _coordinator_with_values(hass)
    coordinator.device.async_refresh_from_api = AsyncMock(side_effect=TimeoutError())
    with caplog.at_level(logging.DEBUG, logger="custom_components.bluetti.coordinator"):
        assert await coordinator._async_update_data() is coordinator.device
    assert "keeping the last values: no answer in time" in caplog.text


def test_the_timer_is_a_fallback_not_the_rhythm():
    # BLUETTI asks for no timer on the status API (official PR #212): pushes
    # set the rhythm, the timer only catches a silent websocket.
    assert UPDATE_INTERVAL.total_seconds() == 300
    assert PUSH_REFRESH_SPACING.total_seconds() == 60
    assert RETRY_INTERVAL.total_seconds() == 60


async def test_a_new_coordinator_polls_on_the_fallback_interval(hass):
    coordinator = _coordinator_with_values(hass)
    assert coordinator.update_interval == UPDATE_INTERVAL


async def test_a_kept_failure_brings_the_next_poll_closer(hass):
    coordinator = _coordinator_with_values(hass)
    coordinator.device.async_refresh_from_api = AsyncMock(
        side_effect=HttpStatusException(504, "Gateway Time-out")
    )
    await coordinator._async_update_data()
    assert coordinator.update_interval == RETRY_INTERVAL


async def test_past_the_tolerance_polling_falls_back_to_the_full_interval(hass):
    coordinator = _coordinator_with_values(hass)
    coordinator.device.async_refresh_from_api = AsyncMock(
        side_effect=HttpStatusException(504, "Gateway Time-out")
    )
    for _ in range(2):
        await coordinator._async_update_data()
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert coordinator.update_interval == UPDATE_INTERVAL


async def test_a_poll_that_succeeds_after_a_kept_failure_restores_the_interval(hass):
    coordinator = _coordinator_with_values(hass)
    device = coordinator.device
    device.async_refresh_from_api = AsyncMock(
        side_effect=HttpStatusException(504, "Gateway Time-out")
    )
    await coordinator._async_update_data()
    device.async_refresh_from_api = AsyncMock()
    await coordinator._async_update_data()
    assert coordinator.update_interval == UPDATE_INTERVAL


async def test_a_rejected_token_after_a_kept_failure_restores_the_interval(hass):
    coordinator = _coordinator_with_values(hass)
    device = coordinator.device
    device.async_refresh_from_api = AsyncMock(
        side_effect=HttpStatusException(504, "Gateway Time-out")
    )
    await coordinator._async_update_data()
    device.async_refresh_from_api = AsyncMock(
        side_effect=ApplicationRuntimeException(msgCode=805, errMessage="token have expired")
    )
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()
    assert coordinator.update_interval == UPDATE_INTERVAL


async def test_a_push_asks_for_a_poll_at_most_once_per_spacing(hass, monkeypatch):
    coordinator = _coordinator_with_values(hass)
    coordinator.async_request_refresh = AsyncMock()
    planned = _plan_calls(monkeypatch)
    now = 1000.0
    monkeypatch.setattr("custom_components.bluetti.coordinator.time.monotonic", lambda: now)

    coordinator.async_request_refresh_from_push()
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 1

    now += PUSH_REFRESH_SPACING.total_seconds() - 1
    coordinator.async_request_refresh_from_push()
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 1
    assert len(planned.calls) == 1

    # A push at the end of the spacing, just before the planned poll fires,
    # asks for the poll itself and takes the planned one with it.
    now += 1
    coordinator.async_request_refresh_from_push()
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 2
    assert planned.cancelled == 1


class _PlannedCalls:
    """Stands in for async_call_later: records each planned call, runs none."""

    def __init__(self) -> None:
        self.calls: list[tuple[float, Any]] = []
        self.cancelled = 0

    def __call__(self, hass, delay, action):
        self.calls.append((delay, action))

        def cancel() -> None:
            self.cancelled += 1

        return cancel


def _plan_calls(monkeypatch) -> _PlannedCalls:
    planned = _PlannedCalls()
    monkeypatch.setattr("custom_components.bluetti.coordinator.async_call_later", planned)
    return planned


async def test_a_push_right_after_a_poll_waits_for_the_spacing(hass, monkeypatch):
    # The fallback poll or one asked for by a setting change counts too.
    coordinator = _coordinator_with_values(hass)
    coordinator.device.async_refresh_from_api = AsyncMock()
    coordinator.async_request_refresh = AsyncMock()
    planned = _plan_calls(monkeypatch)
    monkeypatch.setattr("custom_components.bluetti.coordinator.time.monotonic", lambda: 1000.0)
    await coordinator._async_update_data()

    coordinator.async_request_refresh_from_push()
    await hass.async_block_till_done()
    coordinator.async_request_refresh.assert_not_awaited()
    assert [delay for delay, _ in planned.calls] == [PUSH_REFRESH_SPACING.total_seconds()]


async def test_a_push_inside_the_spacing_gets_its_poll_when_it_runs_out(hass, monkeypatch):
    # Seen on a Balco 260: a push 12 s after a poll asked for nothing, and the
    # battery level waited for the fallback poll 5 minutes later.
    coordinator = _coordinator_with_values(hass)
    coordinator.async_request_refresh = AsyncMock()
    planned = _plan_calls(monkeypatch)
    now = 1000.0
    monkeypatch.setattr("custom_components.bluetti.coordinator.time.monotonic", lambda: now)

    coordinator.async_request_refresh_from_push()
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 1

    now += 12
    coordinator.async_request_refresh_from_push()
    now += 20
    coordinator.async_request_refresh_from_push()
    await hass.async_block_till_done()
    # Both pushes share the one poll, planned for when the spacing runs out.
    assert coordinator.async_request_refresh.await_count == 1
    assert [delay for delay, _ in planned.calls] == [PUSH_REFRESH_SPACING.total_seconds() - 12]

    now = 1000.0 + PUSH_REFRESH_SPACING.total_seconds()
    _, action = planned.calls[0]
    action(dt_util.utcnow())
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 2

    # The planned poll counts for the spacing like any other.
    now += 1
    coordinator.async_request_refresh_from_push()
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 2
    assert len(planned.calls) == 2
    assert planned.calls[1][0] == PUSH_REFRESH_SPACING.total_seconds() - 1


async def test_the_planned_poll_runs_on_home_assistants_timer(hass):
    coordinator = _coordinator_with_values(hass)
    coordinator.async_request_refresh = AsyncMock()

    coordinator.async_request_refresh_from_push()
    coordinator.async_request_refresh_from_push()
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 1

    async_fire_time_changed(
        hass, dt_util.utcnow() + PUSH_REFRESH_SPACING + timedelta(seconds=1)
    )
    await hass.async_block_till_done()
    assert coordinator.async_request_refresh.await_count == 2


async def test_a_poll_before_the_planned_one_cancels_it(hass, monkeypatch):
    coordinator = _coordinator_with_values(hass)
    coordinator.device.async_refresh_from_api = AsyncMock()
    coordinator.async_request_refresh = AsyncMock()
    planned = _plan_calls(monkeypatch)
    monkeypatch.setattr("custom_components.bluetti.coordinator.time.monotonic", lambda: 1000.0)
    await coordinator._async_update_data()
    coordinator.async_request_refresh_from_push()
    assert len(planned.calls) == 1

    # The fallback timer, or a setting change, polls first.
    await coordinator._async_update_data()
    assert planned.cancelled == 1

    # Nothing left to cancel: the next poll does not cancel again.
    await coordinator._async_update_data()
    assert planned.cancelled == 1


async def test_unloading_cancels_the_planned_poll(hass, monkeypatch):
    coordinator = _coordinator_with_values(hass)
    coordinator.device.async_refresh_from_api = AsyncMock()
    planned = _plan_calls(monkeypatch)
    monkeypatch.setattr("custom_components.bluetti.coordinator.time.monotonic", lambda: 1000.0)
    await coordinator._async_update_data()
    coordinator.async_request_refresh_from_push()

    await coordinator.async_shutdown()

    assert planned.cancelled == 1
