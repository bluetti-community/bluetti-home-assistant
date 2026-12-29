# 2.3.0 2026-12-29
Fixes:
- When BLUETTI refuses to renew the sign-in, Home Assistant now asks for a new one the standard way: an "Authentication expired" notice in Repairs and on the integration's entry, which says why, then opens the BLUETTI sign-in page; the entry reloads with the new sign-in, even when its setup had failed. That refusal (an HTTP 4xx other than 429 from the sign-in server) used to be retried as a passing setup failure, so the entities stayed unavailable until a manual **Reconfigure**, and a sign-in request raised while polling found no step to start from. A 429 or a 5xx from the sign-in server is still retried. **Reconfigure** works as before.
- An account whose token the default gateway rejected for a few minutes could be moved to the US gateway `gwpry.bluettipower.com`, which answers code 0 with placeholder values for accounts it does not hold: polls succeeded but brought no real values, and **Reconfigure** kept the entry there, since a sign-in starts its search at the data center already recorded ([#131](https://github.com/bluetti-community/bluetti-home-assistant/issues/131)). The US gateway is no longer searched, at sign-in or when a fresh token is rejected. An entry that recorded it goes back to the default gateway at its next start, with nothing to do.

# 2.2.0 2026-12-08
Changed:
- The device status is no longer polled every 30 s. BLUETTI asks clients not to call that API on a timer, ahead of rate limits on it, and its own integration calls it only when a websocket message arrives ([bluetti-official/bluetti-home-assistant#212](https://github.com/bluetti-official/bluetti-home-assistant/pull/212#issuecomment-7089820400)). A realtime push now asks for a poll, at most one a minute per device, and still sends its powers to the entities at once; a push that comes less than a minute after the last poll gets its poll when that minute is up, shared with any other push in between; the timer only polls a device that has had no poll for 5 minutes, to catch a silent websocket, a rejected token or a unit gone offline. A failed poll whose values are kept is retried 1 minute later, so two of them keep the last values for about 2 minutes before the entities go unavailable, then polling goes back to every 5 minutes. A device that pushes all day is polled about once a minute instead of every 30 s; one that pushes nothing, 12 times an hour instead of 120. What only a poll brings - the battery level, a mode or a switch changed in the BLUETTI app - shows within a minute while pushes come in, within 5 minutes otherwise. The "real-time updates unavailable" repair now says data still updates every 5 minutes.
- The integration is in the Energy > Solar & batteries category (`energy.solar_batteries`), where the **Add integration** dialog of Home Assistant 2026.12 lists it when browsing by category. The Marketplace page of the repository leaves out the README's installation steps from Home Assistant 2026.12.
Fixes:
- A push stamped while a poll was still waiting for its answer is now taken. The poll used to count from the moment its answer arrived, and an answer can take 20 s and still hold the values of before the request: the newer push that came right after was ignored, and the older value stayed until the next push (seen on a Balco 500). A poll now counts from the moment it was sent.
- A token the cloud rejects with code 800 now gets a token refresh, then a sign-in request if that fails too, like codes 801, 803 and 805. The cloud answers 800 with "access token expired" on tokens that still have weeks to run; the entities went unavailable and every poll, or every setup retry, sent the same token again until the entry was reconfigured. A refresh-token grant made after an 800 has been seen accepted.
- A failed poll kept on the last values now says why in the debug log. A timed-out request has no text, so the line ended on "keeping the last values: " with nothing after it; it now ends on "no answer in time".

# 2.2.0.b1 2026-11-14 (pre-release, for testing)
Changed:
- A realtime push from the websocket no longer triggers a cloud poll. Its input and output powers and the AC switch go to the entities as it arrives, and the regular poll every 30 s, which pushes no longer delay, still brings everything else, the battery level included: a push's level often trails the polled one, and a late push could take it back a step. A push is only taken when its own timestamp is after the last poll, since pushes can arrive up to 20 s late, after a poll that already shows what came next; one with no usable timestamp is left to the poll. A unit that pushes about twice a minute was polled about every 18 s instead of 30 s (measured on a PR30V2 and a Balco 260). In exchange, a change made in the BLUETTI app to something no push carries - the working mode, the ECO switches, the DC switch - now shows within 30 s, at the next poll, instead of after the next push. A push whose powers are all 0 is ignored and the next poll decides. Other device notifications still ask the cloud.

# 2.1.1 2026-11-09
Fixes:
- European Portuguese was never shown: its translation file was named `pt-PT.json`, a code Home Assistant does not load, so Portuguese installs fell back to English. It is now `pt.json`.

# 2.1.0 2026-11-09
Fixes:
- A token the gateway does not accept was only recognized as such when the answer was code 805. The gateways answer a token that fails verification with code 803 and a missing one with 801 - both with HTTP 200, checked on `gw` and `gwde` - and those went down the generic error path: the last values were kept, then the entities went unavailable and every poll retried the same token, with no refresh and no sign-in request. Codes 801 and 803 now go the same way as 805: a token refresh first, then a sign-in request if that fails too. The data center search still only reacts to 805, the one code that can mean the account is held elsewhere.
- A token the cloud rejected and the integration then refreshed no longer logs an error. The poll that met the rejection keeps the values already shown, since the entry reloads on its own with the new token; the log said "access token refreshed after the cloud rejected it" and then "Error fetching … (code 805)" for the same poll. A rejection that brings no new token still fails the poll at once.
Changed:
- Devices are now listed from the cloud's `v2` route at sign-in and in **Add devices**, the route BLUETTI's own integration uses. A device the cloud marks as having no network connection is not offered, since this integration only reaches devices through the cloud.
- When no device can be added, the log names the data center and the models it listed, and the message says the cloud only gives this integration the models it supports.
- Battery level, PV input, grid input and AC output power (with their energy sensors), the estimated battery charge and discharge power, the AC and Standby switches and the Balco working mode now have names in every language this integration ships, worded as in the BLUETTI app. English names are unchanged, so English installs keep their entity IDs. The Balco working mode select, which showed its code (`SetCtrlWorkModeBalco`), is now named **Working Mode**. Every other entity keeps the name the cloud sends. An entity already set up keeps its entity ID; one added from now on in a language with native entity IDs (German, French, Dutch, Lithuanian, Portuguese) gets an ID in that language, as in other integrations.

# 2.0.0 2026-11-03
New:
- Four diagnostic entities per device, disabled by default: **Cloud API** (connectivity), **Cloud Response Time** (ms), **Cloud Last Result** (how the latest poll ended) and **Websocket Last Message** (when the websocket last brought readings). They are updated after every poll, failed ones included, and stay available while the cloud fails. No extra request is made to the cloud.
- **Download diagnostics** shows, for each device, how its recent cloud polls ended (answered, no readings, timed out, HTTP status, cloud error code, DNS or connection failure), how long each took and how many attempts it needed, and merges failed polls in a row into failure windows with their start and end in UTC. Failures that were ridden out on the last values are listed too, so a short cloud outage that never reached the entities shows up there. The history is kept in memory only, at least the last 24 hours per device. No extra request is made to the cloud: only the existing polls are recorded.

Removed:
- Local Modbus inside this integration, deprecated since 1.4.0. [BLUETTI Modbus](https://github.com/bluetti-community/hassio-bluetti-modbus) reads the same devices locally. On update, an entry that still had a connection configured loses its settings and its Modbus entities (sensors and the battery SoC limit numbers), its device loses the firmware version and the local web page link Modbus had put there, and a Repairs notice names the devices concerned. The integration no longer depends on `bluetti-modbus`. Going back to 1.5.x keeps working, without the Modbus connection.

Versions 1.4.1 to 1.4.4 and 1.5.1 to 1.5.12 are described in their [GitHub releases](https://github.com/bluetti-community/bluetti-home-assistant/releases) only.

# 1.5.0 2026-09-23
Fixes:
- Accounts held on another BLUETTI data center (European accounts in particular) could sign in and then be rejected on every cloud request with code 805, "token have expired", by the default gateway `gw.bluettipower.com` - the same accounts work on `gwde.bluettipower.com`, BLUETTI's own recommendation for them (bluetti-official/bluetti-home-assistant#72, #172). The token response names no data center (checked on French and German accounts), so the sign-in flow now finds it by asking: the default gateway first, then the European and US ones if it rejects the token the sign-in just issued. The answering data center is recorded in the config entry and used for every cloud request after that; an entry created before this keeps the default until its next sign-in.

# 1.4.0 2026-09-16
Deprecated:
- Local Modbus inside this integration. The dedicated [BLUETTI Modbus](https://github.com/bluetti-community/hassio-bluetti-modbus) integration reads the same registers and is where local Modbus is maintained now - it has caught up with what real hardware taught us (battery pack totals read at the aggregate unit id, registers that never report hidden, write confirmations handled), none of which this integration's copy has. A connection already configured here keeps working for now and raises a Repairs notice pointing at the replacement; no new one can be set up. The code will be removed in a later release.

# 1.3.6 2026-09-16
Internal:
- The debug line logged at setup now lists the token's key names (never its values) next to the websocket endpoint, so whether the cloud named a data center for the account is visible in a debug log.

# 1.3.5 2026-09-16
Changed:
- The real-time websocket now connects to the data center the cloud names for your account (the `host` returned with the login token), instead of always `gw.bluettipower.com`. This is what the official integration has done since 2026-08-27: the fixed gateway's DNS can route to the wrong data center behind a proxy or VPN, which is one plausible reason for a websocket that keeps being rejected. Accounts whose token carries no such host are unaffected.

# 1.3.4 2026-09-16
Internal:
- HACS now installs the `bluetti.zip` attached to each release (`zip_release` in `hacs.json`) instead of the repository archive - the same setup as hassio-bluetti-modbus. No change to what gets installed; it makes HACS's download counter work, which had stayed at "-" since the first release.

# 1.3.3 2026-09-16
Changed:
- Shows up as "BLUETTI (community)" in HACS and in Home Assistant's integrations list, instead of the same "BLUETTI" as the official integration - the two were indistinguishable side by side in HACS. `codeowners` now names this fork's maintainer rather than `@bluetti-official`. The integration domain is unchanged, so nothing moves for existing installs.

# 1.3.2 2026-09-16
Fixes:
- Real-time updates work again. The cloud sends a device notification's serial number as `data.message.deviceSn` (the official integration adapted on 2026-08-27, commit ba9e7fc), and this integration still read `data.deviceSn` - so once 1.3.0 got the websocket connection accepted, every device update failed to parse and only the 30-second polling kept things moving. Both spellings are accepted now. Found and first fixed by @MadDirtMonkey in #40, verified on live AP300/APEX 300 messages.

# 1.3.1 2026-09-15
Fixes:
- No more `error from callback ... 'deviceSn'` log spam from `pybluetti.websocket` (#42, reported in #35): a websocket message the handler cannot attribute to a device is now skipped at debug level instead of raising. (Superseded in spirit by 1.3.2 - those messages were device updates in the cloud's newer shape - but the tolerance stays as a safety net for any other message on the account's notification topic.)

# 1.3.0 2026-09-11
Fixes:
- Requires `pybluetti>=0.2.4`: the websocket connection now identifies itself to the cloud (a dedicated client key for this integration, plus its own running version) on every CONNECT frame, alongside the existing OAuth2 token. The cloud's own websocket gateway does client identification/version gating - this is very likely the real, underlying cause of the persistent msgCode 600 ("Upgrade required") rejection tracked in #35, which the 1.2.6rc3 fix only stopped from retrying forever without addressing.

Internal:
- Release tags for a pre-release must use a dot before the phase from now on (`1.3.1.rc1`, not `1.3.1rc1`) - the cloud's own version parser (which now reads this integration's reported version on every websocket connection) fails on the undotted form.

# 1.2.6rc4 2026-09-10 (pre-release, for testing)
Fixes:
- Requires `bluetti-modbus[cli]>=0.19.3`: a local Modbus connection (Balco260, EP2000) that hits the same read error on every one of its retries in a row - a real sign the device's own Modbus TCP stack has gotten stuck, not just a one-off glitch - now gets disconnected right before the final failure is raised, so the next poll cycle opens a fresh connection instead of repeating into the same stuck one. Every earlier retry that still recovers on its own is unaffected.

# 1.2.6rc3 2026-09-10 (pre-release, for testing)
Fixes:
- Requires `pybluetti>=0.2.3`: the websocket real-time update connection no longer retries forever (every ~30 seconds with backoff) once the cloud rejects it with msgCode 400, 403, or 600 - confirmed (600) or strongly implied (400, 403) to never succeed on retry (bluetti-community/bluetti-home-assistant#35). Still surfaced the same way as before (a WARNING-level Repair issue showing the real error) - this only stops the pointless retries against a connection that was never going to recover on its own.

# 1.2.6rc1 2026-09-03 (pre-release, for testing)
New:
- Balco260's battery empty/full SOC thresholds (`b_soc_low`/`b_soc_high`) are now writable number entities instead of read-only sensors - set them directly from Home Assistant. Requires `bluetti-modbus>=0.3.3`. Not available on EP2000 yet (still spec-derived, not field-tested).

# 1.2.5rc3 2026-09-02 (pre-release, for testing)
New:
- Modbus-connected devices (Balco260, EP2000) now have a "Visit device" link on their Device Info panel, pointing at the device's own local web UI (the same one Modbus TCP has to be enabled through). Matches how other local-network integrations (e.g. Shelly) expose this.

# 1.2.5rc2 2026-09-02 (pre-release, for testing)
New:
- The 65 new Balco260 fields from 1.2.5rc1 now carry proper `device_class`/`state_class`/diagnostic categorization (transcribed from `bluetti-registers`' own `balco260.json`), instead of showing up as plain, unlabeled sensors.
- Scaled Modbus fields (0.1-scale voltage, frequency, etc. - both the original 51 fields and the 65 new ones) now set `suggested_display_precision` explicitly, so e.g. grid frequency shows `50.0 Hz` instead of `50 Hz`. Ported from the same fix on the home-assistant/core `bluetti_modbus` submission.
- All 65 new fields now have proper translated names (English text seeded across every supported locale for now - a real translation per language is a welcome follow-up, not a blocker).

Changed:
- `d_serial`/`d_ver_arm`/`d_ver_dsp` are no longer separate Modbus sensors - they now feed the device's own Device Info panel (serial number stays cloud-sourced; a new firmware version field is added), matching how home-assistant/core's `bluetti_modbus` integration handles these same three fields. If you already have entities for these from an earlier version, they're removed automatically on this update - nothing to clean up by hand.

# 1.2.5rc1 2026-09-02 (pre-release, for testing)
New:
- Requires `bluetti-modbus>=0.3.1`: local Modbus TCP support for **EP2000** is back (it was pulled from `bluetti-modbus` pending confirmation it exposes Modbus TCP at all - see bluetti-official/bluetti-home-assistant#125). BLUETTI has since published an official Modbus TCP register spec confirming it does; this integration already recognized `"ep2000"` as a Modbus-capable model (`modbus_support.py`), it just needed the dependency to catch up. Still spec-derived rather than field-tested on real EP2000 hardware - if you have one and can confirm local Modbus works, that report is genuinely useful.
- Balco260 also gains 66 new fields over local Modbus (per-phase grid/AC-load/inverter breakdowns, PV per-string type, pack status/serial/software versions, and more - see `bluetti-registers`' own changelog for the full list), confirmed against real Balco260 hardware this cycle. They'll show up as plain, unstyled sensors for now (no device_class/state_class yet) - richer presentation for the ones worth it is a follow-up, not bundled into this dependency bump.

Fixes:
- `pv_1_i_type`..`pv_4_i_type` (Balco260/EP2000) no longer warn and read `None` - confirmed on real hardware, this field always reports a value (100, "DC PV") outside the small range `bluetti-modbus` originally tried to decode as a named enum. Now a plain number.

# 1.2.4rc1 2026-08-31 (pre-release, for testing)
Fixes:
- Requires `pybluetti>=0.2.1rc1`: 1.2.3 shipped with a heartbeat-task-cancellation fix that turned out to be a partial one - real production logs on 1.2.3 itself (bluetti-official/bluetti-home-assistant#145) showed `Failed to send heartbeat: Cannot write to closing transport` still repeating on every reconnect cycle. Root cause: `_run()` never closed the abandoned connection itself on this path (only a token-expiry did), so a concurrently-running heartbeat send could still slip past its own closed-check. `pybluetti` 0.2.1rc1 closes it directly. A plain floor rather than a hard pin, matching this repo's own convention - no stable `pybluetti` release satisfies it yet, so pip resolves to the pre-release regardless.

# 1.2.3 2026-08-31
Fixes:
- Fix the websocket real-time update connection getting stuck in a silent crash-reconnect loop once the cloud rejects it with a persistent (non-token-expiry) error - reported as a repeating `Upgrade required, and then reconfigure the BLUETTI integration` / `BLUETTI WebSocket task crashed` cycle every ~30 seconds (bluetti-official/bluetti-home-assistant#145). Device data kept updating via the 30-second polling fallback throughout, but real-time push stayed broken with no visible signal beyond log spam. The integration now surfaces this as a Repair issue in Settings -> Devices & services -> Repairs instead, and `pybluetti` (>= 0.2.0) no longer leaks the previous connection's heartbeat task into every retry or re-logs the same full traceback on each one.

# 1.2.0 2026-08-25
New:
- The device's serial number now shows up in its Device Info panel (Settings -> Devices & services -> BLUETTI -> device page), matching how other Home Assistant integrations surface it.
- A single device can now be removed from an existing multi-device setup via its device page's "Delete" button, without having to remove and re-add the whole integration. This only stops Home Assistant from tracking the device - it does not unbind it from your BLUETTI account, so it can be added back later via Settings -> Devices & services -> BLUETTI -> Configure.

Internal:
- The BLUETTI cloud API client (HTTP + websocket push updates) now lives in a standalone package, [`pybluetti`](https://pypi.org/project/pybluetti/), instead of being embedded in this repo. Along the way, the websocket transport moved off the blocking `websocket-client` library (run on a dedicated thread) onto `aiohttp`'s native async websocket client - fully async, no threads. No user-visible behavior change; `manifest.json` now depends on `pybluetti>=0.1.0` instead of `pydantic`/`stomper`/`websocket-client` directly.
- Adopted `mypy --strict` across the whole codebase (wired into CI via `scripts/typecheck`), fulfilling the "strict-typing" requirement of Home Assistant's Platinum integration quality scale.

Fixes:
- Fix the device's real serial number appearing in plain text in downloaded diagnostics (in the device list, the `coordinators` keys, and the enabled-devices list under `entry_options`), even though the same serial is redacted everywhere else in the dump. It's now aliased to a stable "device_N" per dump instead, so devices in a multi-device dump can still be told apart without exposing the actual serial number.
- Fix the integration getting permanently stuck failing to set up with "BLUETTI setup failed: Implementation not available" if the underlying OAuth Application Credential is ever lost (e.g. a partial backup restore, or an entry created without going through the config flow). The default credential is now automatically re-imported and setup retried once, instead of requiring a manual remove-and-re-add of the integration.
- Fix the daily proactive OAuth token-refresh timer silently failing every single time it fired (a `TypeError` from a callback signature mismatch, found while adding strict typing) - the "check again in 24 hours" mechanism had effectively never worked.
- Fix two spots (`options_flow.py`, `oauth.py`) where adding a device on an account with zero BLUETTI devices bound to it would crash instead of showing "no devices available".
- Fix `set_state_value` crashing instead of just not applying the update if the cloud ever responds to a control command with a non-JSON body.
- Fix `hassfest` validation failures: `icons.json`'s entity translation keys used the cloud's raw, mixed-case `fn_code` values, which don't match Home Assistant's required key pattern; and `manifest.json`'s `documentation` field pointed at a URL reserved for integrations already bundled in Home Assistant core, not a custom integration like this one.
- Fix the "Online" binary sensor being registered under the `sensor.*` domain instead of `binary_sensor.*` - it was being added through the `sensor` platform's `async_add_entities` instead of its own `binary_sensor` platform (entity_id domain is decided by which platform registers the entity, not by the entity class's own base class). It now lives in its own `binary_sensor.py` platform file, matching `switch.py`/`select.py`.


# 1.1.0 2026-08-20
New:
- Add more devices to an existing setup later without logging in again, via Settings -> Devices & services -> BLUETTI -> Configure.
- Diagnostics download for troubleshooting, from the integration's device page.
- Every power (W) sensor - PV input, battery charge/discharge, grid input, AC/DC output, etc., on any supported model - now also gets a companion cumulated energy (kWh) sensor automatically, computed the same way as a manually added "Integral - Riemann sum" helper. No more setting up helpers by hand to use these values in the Energy dashboard.
- On models that don't report battery charge/discharge power directly (e.g. Balco260), an estimated battery charge power and discharge power sensor (and their kWh companions) are now added automatically, computed from the PV/grid/AC load balance. Clearly labeled "(Estimated)" since it's a power-balance approximation, not a real measurement.
- Diagnostics now also include each sensor's recognized type, to make it possible to tell "this data isn't sent by the cloud for my device" apart from "this data is sent but silently skipped" without digging through logs.

Fixes:
- Fix the OAuth token-refresh timer leak that could accumulate duplicate timers on every reload, causing recurring forced re-logins.
- Fix an unrecognized sensor type crashing the whole integration setup instead of just skipping that sensor.
- Fix a blocking call, a websocket thread that could die silently without reconnecting, and several other reliability issues found during a full code review.
- Fix the integration disappearing after a Home Assistant restart when adding a device for the first time.
- Fix a control showing the device's serial number instead of its real name.
- Fix a missing "unit" key in the cloud's sensor metadata (e.g. for enum-type sensors) crashing the whole sensor setup and silently dropping every other sensor on every device on the account, not just the affected one (EL400, FP, and likely other models - #101, #102).

Internal:
- Adopted Home Assistant's DataUpdateCoordinator pattern for polling and push updates.
- Reached Home Assistant's "Gold" integration quality scale.
- Added a full automated test suite (100% line coverage).
- Filled in translation keys that had gone missing from every shipped language except English since the config flow and options flow were added, and added a regression test so a translation file falling behind again fails CI instead of going unnoticed.
- Added `hacs.json` and a `hassfest`/HACS validation CI workflow, and filled in `manifest.json`'s `issue_tracker` field - the technical requirements for HACS default-repository inclusion (actual submission is still up to the maintainers).


# 1.0.2 2026-03-31
New power station models have been supported:

- EP500Pro
- AORA300
- AORA30V2
- RV5
- Balco 260,Balco 500
- AC300,AC500
- AC200PL,AC200L

Functions changes are as follows:
- Add "PV Input Power", "Grid Input Power", "AC Ouput Power" and "DC Ouput Power", only some specific models are supported.
- Fix token expired can`t auto refesh issue.


# 1.0.1 2025-12-15
New power station models have been supported:

- AP300
- EL300
- EL320, AORA320
- PR30V2, EL30V2
- EL400
- EP760
- PR100V2, EL100V2, AORA100V2
- PR200V2, Elite 200 V2, AORA200

Functions changes are as follows:

- Add "DC ECO", only some specific models are supported.
- Add "Sleep Mode"
- Remove "Disaster Warning"

# 1.0.0 2025-10-17
The first version of BLUETTI Integration for Home Assistant.  
BLUETTI Power Station Support List:

- EP6K
- EP13K
- EP2000
- FP