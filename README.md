# Centrometal Local MQTT Protocol

Run a Centrometal boiler from Home Assistant **without the Centrometal cloud**. A small local server takes the place of the portal for the boiler's WiFi module (built-in, or the CM WiFi-Box), so readings, and on a PelTec II Lambda on/off and settings, keep working with no internet.

Community project, not affiliated with Centrometal. No firmware change and no wiring: the boiler keeps its own controller and all its safety functions.

**Tested on one boiler:** PelTec II Lambda 36, firmware v3.03dL, scheme 43 (buffer + K1 DHW). Other models and schemes need their own check.

## Supported boilers

| Boiler | Product code | Readings | On/off and settings |
|---|---|---|---|
| PelTec II Lambda | `peltec2` | yes, **tested** | yes, **tested** |
| PelTec, PelTec Compact, CM Pelet-set, BioTec (incl. BioTec-L), BioTec-Plus | `peltec`, `compact`, `cmpelet`, `biotec`, `biopl` | yes, not tested | no: read only |

The WiFi module of every Centrometal boiler speaks the same protocol; only the product code in its MQTT topics differs. The app serves any product code, and the device in Home Assistant is named after it (for example `CM Pelet-set`, so `sensor.cm_pelet_set_...`). On a boiler other than the PelTec II nothing is ever sent but read requests: no on/off, no setting written, no settings table read, because the setting numbers are the PelTec II's. Parameters get English names, the counters after the boiler's own family, and the heating circuits C1-C4 and K2-K4 after their circuit; any other one gets a diagnostic sensor under its raw name, disabled until you enable it. A BioTec-L and a CM Pelet-set get the Boiler State texts of their own controller manual, the meaning of their error and warning codes in the Alarm's `Descriptions` attribute, and, on the CM Pelet-set, the configuration marking ("A.7.2") spelled out in the Setup's attributes; the texts are the cloud integration's. A PelTec or PelTec-lambda of the first generation gets the Boiler State texts of the PelTec II (its regulation manual lists the same stages, 13.4, page 72), its configuration by name ("4. BUF") and the meaning of its error and warning codes (pages 46-49); its rated power, sent as "36kW", is read as 36 kW. Its burner grate and mixing valve readings are named after what they do on that boiler (`B_REO`, `B_REC`, `B_bup`, `B_MPO`, `B_MPC`), the 200.1 its mixing valve sends at each start is unknown, and so is a pellet level of 0 on a boiler without the fuel level option. If you run another model, an issue with your diagnostics file helps to name its parameters.

## Install

The app and the integration install separately, from these two buttons. The full steps are under [Installation](#installation), and the module's traffic still has to be redirected in your router.

[![Add the app repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FInternetrevizor%2Fcentrometal-local-mqtt)
[![Open this repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Internetrevizor&repository=centrometal-local-mqtt&category=integration)

## How it works

The module connects to `portal.centrometal.hr` on TCP 1883 using plain MQTT. You redirect that connection, for this one device, to Home Assistant. The server here then answers it the way the portal does: it acknowledges the handshake and the heartbeat, asks for values, and passes on/off.

| Sent to the module | When |
|---|---|
| `_sync_ACK`, `PING_ACK`, `E*`/`W*` acknowledgements | as replies; `_sync_ACK` tells the module to continue its message numbers from the highest one seen, its own or one the portal gave it, as the portal does |
| `REFRESH` (read request) | every `read_interval_seconds` (default 60 s) while the boiler works; at least every 60 s while it is off or on standby, and at once when the burner starts |
| `RSTAT` (counters) | every 4 minutes |
| `CMD` 0 or 1 | only when you use the switch |
| `PRD` (read a setting) | a setting not read for an hour, or never: a reconnect does not read again what is current |
| `PWR` (write a setting) | only when you change one |

Between two reads the module sends a value by itself only when it moved by a step: the boiler temperature by 1 °C, the return by 2 °C, the flue gas by 3 °C, the lambda probe by about 1 %, and every change of the stage, pumps, fan and feeder (measured on a PelTec II Lambda, a day with debug_journal). The lower buffer sensor, the DHW tank and the outside temperature come only with a read. So the read interval sets how fresh the readings are, and a change smaller than the step shows only at the next read: with reads every 60 s the return can go from 47 °C to 45 °C. A read is answered in about 0.3 s. The cloud integration asks every 240 s, which is why it shows many values at that pace.

Every send of the module can collide with the AT commands its controller sends to the WiFi chip, which is what leaks AT text into the stream and makes the module close its connection. So the app asks for nothing it already has.

Nothing else can be sent. Settings can be written only for the known slots, within the limits of the controller.

The app watches its own session. A module that connects but never completes the handshake (30 s), or that stays silent for 3 minutes while its TCP connection looks alive, is disconnected, and it reconnects within seconds. Text the boiler's controller leaks into the stream (`AT+CWLIF`) is skipped, counted and never answered. `Gateway State` shows the names of those commands in `at_commands` and `last_malformed`, never their arguments or the skipped bytes. After leaking text the module may send older messages again, with the same `clMsgId`, up to a few minutes later. Their values would overwrite newer ones, so they are counted in `stale_messages` on `Gateway State` and ignored.

## Commands

A command is finished only when the boiler says so. The switch waits up to 15 s for the module to report the requested value; the app keeps trying for 90 s, across reconnects, and the result is one of:

| Result | Meaning |
|---|---|
| `confirmed` | the module reported the requested value |
| `unchanged` | a setting the controller reported holding that value in the last 2 minutes: nothing is written |
| `expired` | no confirmation in 90 s. The boiler may or may not have received it |
| `replaced` | a newer request for the same thing took its place |
| `rate_limited` | refused: more than 6 writes to one setting in 10 minutes |

Each result is fired as the event `centrometal_local_command_result` and shown in the `commands` attribute of `Gateway State`, so an automation can react to it. CMD is repeated every 5 s until confirmed. PWR is written at most 3 times per request.

## What you get

Every parameter the boiler sends becomes a sensor, with English names. Every entity_id starts with the device name, as Home Assistant builds it: `PelTec II Lambda` gives `sensor.peltec_ii_lambda_...`; rename the device and Home Assistant offers to rename the entities with it. An install made by 1.6.10 or older is aligned once on update: only entities of this integration whose id does not start with the device name are renamed (the settings, the mode and DHW priority, the DHW circuit, the event history and the system connection), and the log lists each one. Check automations and dashboards that use them. Translate names in Home Assistant. A parameter not seen before gets a diagnostic sensor under its raw name.

- `switch.peltec_ii_lambda_boiler_switch`: boiler on/off (tested).
- On scheme 43, K1 is the DHW circuit and pump P1. Signals that repeat another one have no entity of their own, and values with an unknown meaning start disabled.
- `switch.peltec_ii_lambda_dhw_circuit` and seven `number.peltec_ii_lambda_...` settings: written with `PWR`, in steps of 1, as on the boiler panel. A value typed or clicked into a box is written once it has stayed the same for 3 s, so clicking the arrows sends one write, not one per click. `select.peltec_ii_lambda_dhw_heating_mode_setting` (DHW + heating, DHW only, Heating only, Auto; slot 4) and `switch.peltec_ii_lambda_dhw_priority_setting` (slot 898) are written the same way. The format follows the portal's own request; **writing has been tested on a real PelTec II Lambda 36**: every setting is read back from the controller after it is written.
- A reading becomes unavailable 8 minutes after the boiler last reported it, a setting after 75 minutes. What describes the boiler (software version, product name, rated power, scheme) never goes old. A sensor's `last_reported` is the moment of the boiler's last report of that value, changed or not; the app's own heartbeat does not move it.
- `binary_sensor.peltec_ii_lambda_system_connection`: on while data keeps arriving.
- `binary_sensor.peltec_ii_lambda_alarm`: on while the boiler reports an error or a warning; the codes are in its attributes, and past events survive a restart in Event History. Alarms are read only: nothing here can end one. The alarm format comes from another Centrometal model and has not been seen yet on a PelTec II.
- `sensor.peltec_ii_lambda_sessions_closed`, `_malformed_frames`, `_commands_expired`: counters that survive restarts and stay in the long-term history. `Gateway State` also shows `close_reasons`, and the integration offers Download diagnostics, without the token.


## Choose a mode

| `connection_mode` | Portal and app | Readings in Home Assistant | On/off and settings from this project |
|---|---|---|---|
| `local` (default) | Stop seeing the boiler | Always, also with no internet | Yes |
| `cloud_proxy` (bypass) | Keep working | A copy of what passes through | With `portal_email` and `portal_password`, through the portal; without them, no |

**Before you choose:**
- In every mode the module's traffic goes through Home Assistant. If Home Assistant is down, the module reaches neither this server nor the portal; only the boiler's own panel remains. If you want the cloud to be independent of Home Assistant, do not install this at all.
- `cloud_proxy` passes the bytes unchanged and sends nothing of its own to the module. With the burner off, the boiler sends temperatures only when asked. With your portal account in `portal_email` and `portal_password`, the app asks itself, through the portal, at the same moments as in `local` but at most every 60 s, and not when the portal or its app asked a moment before (the answer passes through here anyway). Each of these requests goes through Centrometal's servers on your account. It sends on/off and settings the same way: the portal passes them to the boiler as its own web application does, and the boiler's answer, seen through the proxy, confirms them. Without the account, readings depend on something else asking through the portal, such as the cloud integration, and go unavailable 8 minutes after the last answer. The state of the account is the `portal` attribute of `Gateway State`; after a refused login the app waits 10 minutes before it tries again.
- Next to the cloud integration, the sensors of this project get their own names with a `_2` suffix, because the entity_ids are taken.

Tested on one real boiler (PelTec II Lambda 36): `local` and `cloud_proxy`, readings, on/off and settings. Other boilers: see [Supported boilers](#supported-boilers).

## Requirements

- Home Assistant OS or Supervised on a 64-bit system (for the app): aarch64 or amd64.
- TCP 1883 free on the Home Assistant host. Port 1883 is the only one the app publishes.
- A fixed IP for the boiler's module (DHCP reservation).
- A firewall or gateway able to redirect traffic for one device. **This redirection is required: without it the module keeps talking to the cloud and this project receives nothing.**

## Installation

1. **Add the repository.** Use the button, or go to Settings → Apps → App store → ⋮ → Repositories and add `https://github.com/Internetrevizor/centrometal-local-mqtt`.

   [![Add the app repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FInternetrevizor%2Fcentrometal-local-mqtt)

2. **Install the app** Centrometal Local MQTT Protocol. Set `module_ip` to the module's IP. Turn on Start on boot and Watchdog, then start it.
3. **Install the integration with HACS.** In HACS, search for **Centrometal Local MQTT Protocol**, or use the button.

   [![Open this repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Internetrevizor&repository=centrometal-local-mqtt&category=integration)

   Download it and restart Home Assistant. HACS installs integrations only, which is why the app comes from the app store.
   The app announces itself: the boiler appears under Discovered in Settings → Devices & services. Confirm it, nothing has to be typed. The entry shows "Retrying setup" until the module has connected to the app once (step 4): the boiler decides the device name and which entities exist.

   [![Open Devices and services](https://my.home-assistant.io/badges/integrations.svg)](https://my.home-assistant.io/redirect/integrations/)

4. **Redirect the module's traffic to Home Assistant, last.** Allow the module's network to reach Home Assistant on TCP 1883, then add a destination NAT rule:

   | Field | Value |
   |---|---|
   | Interface | the module's network, **not WAN** |
   | Protocol | TCP |
   | Source | the module's IP |
   | Destination | the portal's IP (`nslookup portal.centrometal.hr`), port 1883 |
   | Translated to | Home Assistant's IP, port 1883 |

   On a UniFi gateway: Settings → Policy Table → Create New Policy → NAT → Dest. NAT.

   The rule catches only new connections, so the module moves over the next time it reconnects. Restarting its WiFi connection speeds this up.
5. **Check.** `Gateway state` shows `local`, and temperatures update within seconds.

**Working without internet:** the module looks up the portal's name each time it reconnects. If your DNS server cannot answer with the internet down, add a local DNS record for `portal.centrometal.hr` pointing to the same portal IP.

## Updates

The app updates from the app store and the integration from HACS, separately. Update both to the same version. A pair that no longer understands each other raises a repair notice in Home Assistant.

What changed in each version: [CHANGELOG](centrometal_local_mqtt/CHANGELOG.md), also shown on the app's page in Home Assistant.

## Options

| Option | Meaning |
|---|---|
| `module_ip` | Only this IP is accepted |
| `connection_mode` | `local` or `cloud_proxy`, see above |
| `upstream_host` | The portal's name, used only by `cloud_proxy` |
| `portal_email`, `portal_password` | Your web-boiler.com account, used only by `cloud_proxy`: reads and commands go through the portal. Set both or neither. Kept by Home Assistant in the app's options, never logged |
| `read_interval_seconds` | Time between read requests while the boiler works, 10 to 240, default 60; while it is off or on standby at least 60, and in `cloud_proxy` at least 60. One answer is about 1.3 kB. Lower it for fresher readings: between reads the boiler sends only steps of 1 °C or more |
| `debug_journal` | Writes every message to `/share/centrometal_local_mqtt/journal.jsonl`, without MQTT password, token or signature. Skipped bytes are never written. Normally only new parameter names and session events are written |

## Going back

Disable the redirection rule, then restart the app. The module reconnects to the portal by itself.

## Security

The module talks to the server over unencrypted MQTT and does not authenticate the server beyond a signature whose key derivation is already public. That is what makes this project possible, and it also means anyone able to redirect this traffic could do the same. Keep the module on a separate network, and never expose TCP 1883 to the internet. The app runs under its own AppArmor profile, and its internal API needs a token generated at the first start. The password in the module's CONNECT is also its signing key, so a signature alone does not prove who is at the other end: the only gate is `module_ip`. The app remembers a salted fingerprint of the first module it sees, and counts in `identity_changes` any other that connects.

## Development

```
python -B -m unittest discover -s tests                  # the app and the integration's own logic, standard library only
pip install pytest-homeassistant-custom-component && python -m pytest   # the integration inside a real Home Assistant, Linux or macOS
```

`protocol.py`, `session.py`, `commands.py` and `store.py` touch no socket and take the time from outside, so `tests/test_session.py` runs a day of traffic in a moment. `tests/data/module_messages.jsonl` holds real messages of the boiler: numbers and stages only. `PELTEC_PCAP` points the capture tests to a private capture.

The image is built by GitHub Actions and has to exist before a new `version` reaches `main`, because the store offers it from there: a version goes first to a `rework-<version>` branch, which builds the image, then to `main`, which publishes the GitHub release that HACS reads, with its notes from the changelog. The `rework-*` branches that `main` already holds are then removed. `custom_components/centrometal_local/parameters.py` is the only list of parameters and writable slots: the app takes it from there at build time.

## Disclaimer

Provided as is, under the Apache-2.0 license, with no warranty. You are responsible for your heating system; see `NOTICE` for credits.
