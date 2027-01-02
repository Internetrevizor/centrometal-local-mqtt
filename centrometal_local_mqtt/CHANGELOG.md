# Changelog

The app and the integration always have the same version: update both.

## 1.10.3 — PelTec of the first generation: names

From three days of a PelTec-lambda 36's history through the portal (v2.87_30L, eight burns). Not run on such a boiler yet.

- **Names:** "DHW Recirculation Pump", "DHW Recirculation Active" and "Buffer Tank Heat Request" are "Burner Grate Opening", "Burner Grate Closing" and "Burner Grate At Rest": on this boiler they follow the grate in the grate cleaning. "Output Maximum Power" and "Configured Maximum Power" are "Mixing Valve Opening" and "Mixing Valve Closing", and "Auxiliary Output 1" is "Output Bitmask". Entity IDs and states stay.
- **Mixing Valve:** the 200.1 the boiler sends at each start is unknown.
- **Pelet Level:** unknown while it reads 0 on a boiler without the fuel level option.
- PelTec II and the other boilers: nothing changes.

## 1.10.2 — PelTec of the first generation

From the regulation manual of the PelTec / PelTec-lambda and the diagnostics of a PelTec-lambda 36 (v2.87_30L). Not run on such a boiler yet.

- **Rated power:** the boiler sends it as "36kW"; the app rejected the value and the sensor stayed unknown. It is read as 36 kW.
- **Configuration** by its name in the manual ("4. BUF") instead of the bare index.
- **Errors and warnings** get the manual's texts in the Alarm's `Descriptions` attribute (pages 46-49).
- The Boiler State texts are the PelTec II's, as before: the manual lists the same stages (13.4, page 72). "CO", as that table prints the grate cleaning, is shown as `C0: Grate cleaning`.
- PelTec II and the other boilers: nothing changes.

## 1.10.1 — the boiler is known before the entities are made

- **A new install waits for the module:** until the module has connected to the app once, the integration keeps retrying its setup ("The app has not heard from the boiler's WiFi module yet") instead of taking the boiler for a PelTec II. Set up before the module's first connection, a CM Pelet-set or a BioTec got a device named `PelTec II Lambda`, entity IDs with that prefix and the on/off and setting entities, which stayed unavailable. Existing installs are not affected: the app remembers the boiler across restarts.
- The app image is on Python 3.14.11.

## 1.10.0 — fewer requests to the module and the portal

- **Reads follow the boiler:** every `read_interval_seconds` while it works; at least every 60 s while it is off or on standby, and at once when the burner starts. Counters every 4 minutes instead of every minute.
- **Settings are read only when old:** a setting is read again after an hour, and a reconnect no longer reads all ten. One the controller does not answer is asked again an hour later.
- **`cloud_proxy` with an account:** at most one read a minute through the portal, and none when the portal or its app asked a moment before.
- **Message numbers:** the module is told to continue from the highest number seen, its own or one the portal gave it, as the portal does; the number is kept across restarts. Switching from `local` to `cloud_proxy`, the portal closed the first session, seeing the module far behind its count, and the module then waited 16 minutes.
- Every send of the module can collide with the AT polling of its WiFi chip: fewer sends, fewer leaks and reconnects. Entities and commands are unchanged.

## 1.9.3 — Buffer Loading; how often values change

- "Accumulator Pump" is named "Buffer Loading" and "Accumulator Pump Demand" "Buffer Loading Demand". "Aku" is the buffer tank: while the boiler fires the state follows the return temperature, and when the boiler is off it moves the boiler's leftover heat to the buffer; the pump that runs is the PWM pump, not another one. Entity IDs that exist stay; a new install gets `..._buffer_loading`.
- README: the steps at which the boiler sends a value by itself between reads, measured on a PelTec II Lambda, and what that means for `read_interval_seconds`.

## 1.9.2 — fewer state writes

- The switches, settings, DHW / heating mode, connection, alarm, `Gateway State`, its counters and the event history write their state only when it changes. They were written at every update from the app, several times per read: with `read_interval_seconds` at 10, about 17 entities written 15 times a minute with nothing changed.
- Each sensor of the boiler's readings looks up how it is shown once, at the start, instead of at every update.
- No entity, entity ID, name or state changes; the app is unchanged.

## 1.9.1 — replaced sessions are counted as such

- When the module opens a new connection while the old one is still open, the old session is now counted in `close_reasons` as `replaced by a new connection`. It was counted as `WiFi module closed`, which made the module look as if it closed its connection more often than it does. Only the counters change; the connection works as before.

## 1.9.0 — cloud_proxy reads and commands through the portal

- **cloud_proxy with a portal account:** two new options, `portal_email` and `portal_password` (your web-boiler.com account). The app then asks for readings through the portal at the same moments as in `local` (`read_interval_seconds`, counters every minute, settings every hour), so they no longer go unavailable while nobody has the portal open.
- On/off, settings, the DHW circuit, the DHW / heating mode and DHW priority work in `cloud_proxy` too: the portal sends them to the boiler as its own web application does, and a command is confirmed only when the boiler reports the new value through the proxy, as in `local`. Same limits as in `local`; PelTec II only.
- `Gateway State` has a `portal` attribute: `ok`, `unreachable: ...` or `login refused`. After a refused login the app waits 10 minutes before it tries again, so the account is not locked.
- Without the account, `cloud_proxy` is unchanged. `local` is unchanged. Update the app and the integration together: an older integration keeps the commands unavailable in `cloud_proxy`.

## 1.8.0 — BioTec-L and CM Pelet-set: their own stages and codes

From the controller manuals "Technical instructions REGULATION BioTec-L" and "Technical instructions CONTROLLER - CPREG-Touch" (CM Pelet-set), with the same texts as the cloud integration (Centrometal Cloud 1.2.0 and 1.3.0).

- **Boiler State on a BioTec-L and a CM Pelet-set** shows the stages of its own manual: `GLW2: Keeping the glow` on a BioTec-L (pages 60-62), `S7-3: Standby, waiting for start conditions` on a CM Pelet-set (page 49). They showed the PelTec II texts, which mean something else there: `S1` is "Ignition 2/3" on a BioTec-L, not "Not in use". A stage the manual does not list in that form is `Unknown (<code>)`. The BioTec-L is told from another BioTec by its product name; another BioTec keeps the texts it had.
- **Alarm:** a new `Descriptions` attribute gives what each active code means on a BioTec-L (pages 64-72) or a CM Pelet-set (pages 95-105), for example `W11: Out of fuel`.
- **CM Pelet-set Setup** keeps the marking ("A.7.2") and spells it out in its attributes (pages 50-51): Boiler connection, DHW, Heating circuits with mixing valve.
- **BioTec and BioTec-Plus:** `B_Tpov1` is the "Return Flow Temperature", as on the PelTec: the return flow sensor (S7) in the BioTec-L boiler manual, page 32. It was named "Mixer Temperature"; only the name changes, the entity ID stays.
- The PelTec II is unchanged.

## 1.7.7 — the other boilers get their own names

- **CM Pelet-set, BioTec, BioTec-Plus:** the counters are named after the boiler's own family, with its units ("Operation Pellets" in minutes, "Startup Wood" as a count). They carried the PelTec II's names, which mean something else on these boilers. A BioTec counter of unknown meaning keeps its raw name and stays disabled. On the BioTec and BioTec-Plus `B_Tpov1` is the mixer temperature and `B_Tptv1` the domestic hot water; on the CM Pelet-set `B_fan` is the heater fan on/off.
- **Every boiler other than the PelTec II:** pump P1, the boiler command state, the K1/K2 pump and the DHW tank temperature are shown; on the PelTec II they repeat another sensor and stay hidden. P2 is "P2 Pump" (the DHW recirculation pump is the PelTec II's scheme 43), and the configuration shows its number without the scheme 43 name.
- **Heating circuits C1-C4 and K2-K4** are named ("Circuit 1 Room Measured Temperature", "Circuit 1 Day Night Mode"), as are the wood and pellet boiler temperatures, the firebox temperature (up to 1500 °C), the pump demands, the air flow and the WiFi box version.
- Entity IDs that exist keep working: an existing sensor changes only its name, and a counter its unit, which Home Assistant may report under Statistics. The PelTec II is unchanged.

## 1.7.6 — up to date

- The app runs on Python 3.14 (was 3.12), on the official image pinned by digest.
- The code uses the current forms of the standard library (`datetime.UTC`, `TimeoutError`, `collections.abc`, `asyncio.timeout`). Nothing changes in what the app or the integration does.
- Ruff checks the code in CI. The unit tests run on the Python of the app image.
- This changelog: shown on the app's page in Home Assistant, and the release notes on GitHub come from it.

## 1.7.5 — the integration waits for the app

- The integration sets up only once the app has answered, because the boiler it serves decides the device name and whether the entities that write exist. Until then Home Assistant retries the setup on its own. Before, a boiler other than the PelTec II got switches, numbers and a device named "PelTec II Lambda" when the app did not answer at setup.

## 1.7.4 — any Centrometal boiler is read

- The app serves the WiFi module of any Centrometal boiler (`peltec2`, `peltec`, `compact`, `cmpelet`, `biotec`, `biopl`), built in or CM WiFi-Box: the protocol is the same, only the product code in the topics differs. It served only the PelTec II before.
- Any boiler other than the PelTec II is read only: no on/off, no setting written, no settings table read. The integration creates no switch, number or select for it.
- The device is named after the boiler ("CM Pelet-set"); the PelTec II keeps "PelTec II Lambda" and its entity_ids.
- README: a table of supported boilers.

## 1.7.3 — last_reported follows the boiler

- A sensor is written only when the boiler reports its parameter again, or when what it shows changes, so `last_reported` is the moment of the boiler's last report, not of the app's heartbeat. 10 heartbeats on 58 sensors wrote 355 states before, 90 now.
- What describes the boiler (software version, product, rated power, scheme) never becomes unavailable.
- The same information message (`I...`) within 10 minutes is one event in the history.
- A module that starts its numbering over just below the last number loses at most 64 messages, not up to 200.

## 1.7.2 — settings writes tested

- No change in behaviour: writing settings is tested on a PelTec II Lambda 36, firmware v3.03dL, scheme 43.

## 1.7.1 — no deprecated device registry call

- The one-time entity_id migration of 1.7.0 uses the device registry call that Home Assistant 2026.8 did not deprecate.

## 1.7.0 — entity_ids follow the device name

- No entity_id is forced: Home Assistant builds them from the device name and the entity name, so renaming the device renames them. An older install is aligned once, and each rename is logged.

## 1.6.10 — the stop buffer tank difference is a setting

- Slot 71 is a setting again (3 to 30), as on the panel. The DHW / heating mode and the DHW priority are controls.

## 1.6.9 — settings stay available

- A setting counts as current for 75 minutes (read once an hour); everything else keeps the 8-minute rule.

## 1.6.8 — one write per change

- A setting is written once its box has stayed the same for 3 s, not at every click. The DHW / heating mode (slot 4) and the DHW priority (slot 898) can be set.

## 1.6.7 — steps of 1

- Every setting moves in steps of 1, as on the panel. The DHW / heating mode shows its name.

## 1.6.6 — settings as the panel has them

- Setting limits and steps follow the boiler panel.

## 1.6.5 — repeated messages are ignored

- A message the module sends again after leaking AT text no longer overwrites newer values; it is counted in `stale_messages`.

## 1.6.2 – 1.6.4

- The names of the AT commands the controller leaks are shown, never their arguments.
- A version with no release yet is published from `main` after the tests.

## 1.6.1 and earlier

- 1.6.1: the integration category in the manifest.
- First releases: the local server and the integration; `local` and `cloud_proxy` modes; confirmed commands (`confirmed`, `unchanged`, `expired`, `replaced`, `rate_limited`); watched sessions; AT text skipped; values, counters and alarms kept across restarts; discovery through the Supervisor; AppArmor profile, API token, prebuilt images.
