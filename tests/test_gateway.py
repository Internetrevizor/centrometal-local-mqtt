"""Regression tests for the gateway, on loopback only. Run with: python -B -m unittest discover -s tests -v
PELTEC_PCAP = path of the private capture (optional); its secrets are never printed."""

import asyncio
import importlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import time
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "custom_components/centrometal_local"))
sys.path.insert(0, str(ROOT / "centrometal_local_mqtt"))
import gateway as g  # noqa: E402

logging.disable(logging.CRITICAL)
PCAP = Path(os.environ.get("PELTEC_PCAP", "no-capture"))
PASSWORD = b"test-pass"
KEY = g.signing_key(PASSWORD)


def mstr(value):
    return len(value).to_bytes(2, "big") + value


def connect():
    return g.frame(
        0x10,
        mstr(b"MQTT") + bytes([4, 0xC2]) + (3600).to_bytes(2, "big") + mstr(b"BOXID") + mstr(b"BOXID") + mstr(PASSWORD),
    )


def subscribe():
    return g.frame(0x82, b"\x00\x01" + mstr(b"cm.srv.peltec2.BOXID") + b"\x00")


def up(obj):
    return g.pub_frame("cm.inst.peltec2.BOXID", g.sign_obj(obj, KEY))


def down(obj):
    return g.pub_frame("cm/srv/peltec2/BOXID", g.sign_obj(obj, KEY))


async def next_frame(reader, timeout=3):
    head = (await asyncio.wait_for(reader.readexactly(1), timeout))[0]
    size, factor = 0, 1
    while True:
        byte = (await asyncio.wait_for(reader.readexactly(1), timeout))[0]
        size += (byte & 127) * factor
        factor *= 128
        if byte < 128:
            break
    return head, (await asyncio.wait_for(reader.readexactly(size), timeout) if size else b"")


async def next_message(reader, timeout=3):
    head, body = await next_frame(reader, timeout)
    return g.verify_payload(g.get_publish(head, body)[1], KEY)


def contextlib_null():
    import contextlib

    return contextlib.nullcontext()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def config(**overrides):
    cfg = dict(
        module_ip="127.0.0.1",
        connection_mode="local",
        upstream_host="127.0.0.1",
        upstream_port=free_port(),
        listen_host="127.0.0.1",
        listen_port=0,
        api_host="127.0.0.1",
        api_port=0,
        connect_timeout=0.3,
        read_interval_seconds=60,
        first_poll_delay_seconds=60,
        cloud_retry_interval=60,
    )
    cfg.update(overrides)
    return cfg


class ProtocolTests(unittest.TestCase):
    def test_signature_and_tamper(self):
        signed = g.sign_obj({"B_Tak1_1": 55.5, "clMsgId": 10}, KEY)
        self.assertEqual(g.verify_payload(signed, KEY)["B_Tak1_1"], 55.5)
        self.assertIsNone(g.verify_payload(signed.replace(b"55.5", b"56.5"), KEY))

    def test_fragmentation(self):
        packet = g.pub_frame("cm.inst.peltec2.X", b"{}")
        decoder = g.MQTTFrames()
        self.assertEqual(decoder.feed(packet[:2]), [])
        self.assertEqual(g.get_publish(*decoder.feed(packet[2:])[0])[1], b"{}")

    def test_config(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "o.json"
            path.write_text(json.dumps({"module_ip": "192.0.2.10"}))
            cfg = g.load_config(str(path))
            self.assertEqual(cfg["connection_mode"], "local")
            self.assertEqual(cfg["read_interval_seconds"], 60)
            path.write_text(json.dumps({"module_ip": "192.0.2.10", "connection_mode": "cloud_proxy_fallback"}))
            with self.assertRaises(ValueError):
                g.load_config(str(path))
            path.write_text(json.dumps({"connection_mode": "x"}))
            with self.assertRaises(ValueError):
                g.load_config(str(path))
            path.write_text(
                json.dumps({"module_ip": "192.0.2.10", "connection_mode": "cloud_proxy", "upstream_host": "localhost"})
            )
            with self.assertRaises(ValueError):
                g.load_config(str(path))

    def test_per_key_age_and_core_ingest(self):
        state = g.State()
        state.ingest({"B_Tak1_1": 55, "clMsgId": 1})
        state.value_times["B_Tak1_1"] -= 1000
        state.ingest({"CNT_0": 7, "clMsgId": 2})
        snap = state.snapshot()
        self.assertGreater(snap["value_age_seconds"]["B_Tak1_1"], 999)
        self.assertLess(snap["value_age_seconds"]["CNT_0"], 5)
        self.assertLess(snap["age_seconds"], 5)

    def test_real_key_with_slash_and_manual_alarm_codes_are_kept(self):
        state = g.State()
        state.ingest({"B_PTV/GRI_SEL": 0, "E8.1": "A", "W2.1": "B", "I19.1": "C", "E7X": 1, "clMsgId": 1})
        self.assertEqual(state.values["B_PTV/GRI_SEL"], 0)
        self.assertEqual(state.snapshot()["alarms"], {"E8.1": "A", "W2.1": "B"})
        self.assertEqual([x["code"] for x in state.alarm_history], ["E8.1", "W2.1", "I19.1"])

    def test_settings_read_is_not_a_command(self):
        state = g.State()
        state.note_downlink({"PRD 223": "VAL", "PRD 224": "ALV", "srvMsgId": 1})
        self.assertEqual(state.last_command, "")
        state.note_downlink({"CMD": "ON", "srvMsgId": 2})
        self.assertIn("CMD", state.last_command)

    def test_values_are_capped(self):
        state = g.State()
        state.ingest({f"PVAL_1_{i}": i for i in range(800)})
        self.assertEqual(len(state.values), 750)
        self.assertEqual(len(state.value_times), 750)

    def test_journal_rotates(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "sub", "j.jsonl")
            journal = g.Journal(path, max_bytes=200, keep=3)
            for index in range(40):
                journal.write("up", n=index)
            names = sorted(os.listdir(os.path.dirname(path)))
            self.assertIn("j.jsonl.1", names)
            self.assertNotIn("j.jsonl.3", names)


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cleanup_writers = []
        self.servers = []

    async def asyncTearDown(self):
        for writer in self.cleanup_writers:
            writer.close()
        for server in self.servers:
            server.close()
        await asyncio.sleep(0)

    async def start(self, journal=None, **overrides):
        gateway = g.Gateway(config(**overrides), journal)
        server = await asyncio.start_server(gateway.handle_module, "127.0.0.1", 0)
        self.servers.append(server)
        return gateway, server.sockets[0].getsockname()[1]

    async def module(self, port):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        self.cleanup_writers.append(writer)
        return reader, writer

    async def handshake(self, port, ack=100):
        """`ack`: the number the module is told to continue from, the highest it has used plus one."""
        reader, writer = await self.module(port)
        writer.write(connect() + subscribe())
        await writer.drain()
        self.assertEqual(await next_frame(reader), (0x20, b"\x00\x00"))
        self.assertEqual(await next_frame(reader), (0x90, b"\x00\x01\x00"))
        writer.write(up({"_sync": "id", "_token": "secret-token", "clMsgId": 99}))
        await writer.drain()
        ack_number, ack = ack, await next_message(reader)
        self.assertEqual((ack["_sync_ACK"], ack["clMsgId"], ack["_token"]), ("ok", ack_number, "secret-token"))
        return reader, writer

    async def cloud(self, port=0, handler=None):
        async def default(reader, writer):
            await reader.read(65536)
            writer.write(g.frame(0x20, b"\x00\x00"))
            await writer.drain()
            await asyncio.sleep(30)

        server = await asyncio.start_server(handler or default, "127.0.0.1", port)
        self.servers.append(server)
        return server, server.sockets[0].getsockname()[1]


class LocalTests(Base):
    async def test_refresh_then_rstat_and_nothing_else(self):
        gateway, port = await self.start(first_poll_delay_seconds=0, read_interval_seconds=2)
        reader, _ = await self.handshake(port)
        seen = []
        while len(seen) < 3:
            message = await next_message(reader, 4)
            found = next(k for k in message if k not in ("srvMsgId", "_sign"))
            if not found.startswith("PRD"):
                seen.append(found)
        self.assertEqual(seen, ["REFRESH", "RSTAT", "REFRESH"])
        self.assertEqual(gateway.state.mode, "local")
        self.assertGreaterEqual(gateway.state.status_requests_sent, 3)

    async def test_refresh_payload_matches_documented_format(self):
        _, port = await self.start(first_poll_delay_seconds=0)
        reader, _ = await self.handshake(port)
        head, body = await next_frame(reader)
        raw = g.get_publish(head, body)[1]
        self.assertTrue(raw.startswith(b'{"REFRESH":0,"srvMsgId":3,"_sign":"'), raw[:40])

    async def test_local_never_contacts_cloud(self):
        hits = []

        async def handler(reader, writer):
            hits.append(1)
            writer.close()

        _, cloud_port = await self.cloud(handler=handler)
        gateway, port = await self.start(upstream_port=cloud_port, first_poll_delay_seconds=0)
        await self.handshake(port)
        await asyncio.sleep(0.5)
        self.assertEqual(hits, [])
        self.assertEqual(gateway.state.mode, "local")

    async def test_ping_alarm_ack_and_puback(self):
        gateway, port = await self.start()
        reader, writer = await self.handshake(port)
        body = mstr(b"cm.inst.peltec2.BOXID") + b"\x00\x07" + g.sign_obj({"PING": 1, "clMsgId": 102}, KEY)
        writer.write(g.frame(0x32, body))
        await writer.drain()
        self.assertEqual(await next_frame(reader), (0x40, b"\x00\x07"))
        self.assertEqual((await next_message(reader))["PING_ACK"], 1)
        writer.write(up({"E12": "A", "clMsgId": 103}) + up({"W3": "B", "clMsgId": 104}))
        await writer.drain()
        self.assertEqual((await next_message(reader))["E12_ACK"], "A")
        self.assertEqual((await next_message(reader))["W3_ACK"], "B")
        self.assertEqual(gateway.state.snapshot()["alarms"], {"E12": "A", "W3": "B"})
        writer.write(up({"Ecurie": 1, "W_nou": 2, "I19": "C", "E8.1": "D", "clMsgId": 105}))
        await writer.drain()
        self.assertEqual((await next_message(reader))["E8.1_ACK"], "D")
        with self.assertRaises(TimeoutError):
            await next_frame(reader, 0.3)

    async def test_new_connection_replaces_dead_session(self):
        gateway, port = await self.start()
        old_reader, _ = await self.handshake(port)
        reader, _ = await self.handshake(port)
        self.assertEqual(await asyncio.wait_for(old_reader.read(1), 3), b"")
        self.assertTrue(gateway.state.module_connected)
        self.assertEqual(gateway.state.mode, "local")
        await asyncio.sleep(0.1)
        self.assertTrue(gateway.state.module_connected, "the old session must not clear the state of the new one")
        self.assertEqual(gateway.state.close_reasons, {"replaced by a new connection": 1})
        self.assertEqual(gateway.state.last_session_end, "replaced by a new connection")

    async def test_etimedout_ends_session_without_blocking_loop(self):
        gateway = g.Gateway(config(first_poll_delay_seconds=3, read_interval_seconds=3))
        captured = {}
        original = gateway.local

        async def spy(reader, writer, **kwargs):
            captured["reader"] = reader
            await original(reader, writer, **kwargs)

        gateway.local = spy
        server = await asyncio.start_server(gateway.handle_module, "127.0.0.1", 0)
        self.servers.append(server)
        await self.handshake(server.sockets[0].getsockname()[1])
        ticks = []

        async def heartbeat():
            while True:
                ticks.append(time.monotonic())
                await asyncio.sleep(0.02)

        task = asyncio.create_task(heartbeat())
        await asyncio.sleep(0.1)
        captured["reader"].set_exception(TimeoutError(110, "ETIMEDOUT"))
        await asyncio.sleep(1)
        task.cancel()
        self.assertLess(max(b - a for a, b in zip(ticks, ticks[1:], strict=False)), 0.3)
        self.assertFalse(gateway.state.module_connected)

    async def test_other_ip_rejected(self):
        gateway, port = await self.start(module_ip="192.0.2.1")
        reader, writer = await self.module(port)
        writer.write(connect())
        try:
            self.assertEqual(await asyncio.wait_for(reader.read(1), 3), b"")
        except ConnectionError:
            pass  # Windows reports the unread CONNECT as a reset
        self.assertFalse(gateway.state.module_connected)

    async def test_status_api(self):
        gateway = g.Gateway(config())
        gateway.state.ingest({"B_Tak1_1": 60.0, "clMsgId": 1})
        api = await asyncio.start_server(lambda r, w: g.send_http_status(r, w, gateway), "127.0.0.1", 0)
        self.servers.append(api)
        reader, writer = await self.module(api.sockets[0].getsockname()[1])
        writer.write(b"GET /status HTTP/1.1\r\nHost: x\r\nAccept: */*\r\n\r\n")
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), 3)
        self.assertIn(b"200 OK", raw)
        data = json.loads(raw.split(b"\r\n\r\n", 1)[1])
        self.assertEqual(data["values"]["B_Tak1_1"], 60.0)
        self.assertIn("B_Tak1_1", data["value_age_seconds"])


class ProxyTests(Base):
    async def test_bytes_unchanged_and_nothing_injected(self):
        received = []

        async def handler(reader, writer):
            received.append(await reader.read(65536))
            writer.write(g.frame(0x20, b"\x00\x00"))
            await writer.drain()
            while chunk := await reader.read(65536):
                received.append(chunk)
                writer.write(down({"REFRESH": 0, "srvMsgId": 25}))
                await writer.drain()

        _, cloud_port = await self.cloud(handler=handler)
        gateway, port = await self.start(
            connection_mode="cloud_proxy",
            upstream_port=cloud_port,
            first_poll_delay_seconds=0,
            read_interval_seconds=10,
        )
        reader, writer = await self.module(port)
        writer.write(connect())
        await writer.drain()
        self.assertEqual(await next_frame(reader), (0x20, b"\x00\x00"))
        telemetry = up({"B_Tak1_1": 61.5, "clMsgId": 6})
        writer.write(telemetry)
        await writer.drain()
        self.assertEqual((await next_message(reader))["REFRESH"], 0)
        self.assertEqual(received, [connect(), telemetry])
        self.assertEqual(gateway.state.values["B_Tak1_1"], 61.5)
        self.assertEqual(gateway.state.mode, "proxy")
        self.assertEqual(gateway.state.status_requests_sent, 0)
        with self.assertRaises(TimeoutError):
            await next_frame(reader, 0.5)

    async def test_command_seen_and_secrets_not_stored(self):
        async def handler(reader, writer):
            await reader.read(65536)
            writer.write(g.frame(0x20, b"\x00\x00") + down({"CMD": "ON", "_token": "secret-token", "srvMsgId": 26}))
            await writer.drain()
            await asyncio.sleep(30)

        _, cloud_port = await self.cloud(handler=handler)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "j.jsonl")
            gateway, port = await self.start(
                g.Journal(path, debug=True), connection_mode="cloud_proxy", upstream_port=cloud_port
            )
            reader, writer = await self.module(port)
            writer.write(connect() + up({"_sync": "id", "_token": "secret-token", "clMsgId": 1}))
            await writer.drain()
            await next_frame(reader)
            await next_frame(reader)
            await asyncio.sleep(0.1)
            self.assertIn('"CMD": "ON"', gateway.state.last_command)
            self.assertIn("CMD", gateway.state.downlink_keys)
            text = Path(path).read_text(encoding="utf-8")
            self.assertIn('"CMD": "ON"', text)
            for secret in ("secret-token", PASSWORD.decode(), "BOXID", "_sign"):
                self.assertNotIn(secret, text)
            self.assertNotIn("secret-token", gateway.state.last_command)
            writer.close()
            await asyncio.sleep(0.05)

    async def test_plain_proxy_closes_when_cloud_is_down(self):
        gateway, port = await self.start(connection_mode="cloud_proxy")
        reader, writer = await self.module(port)
        writer.write(connect())
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(1), 3), b"")
        self.assertEqual(gateway.state.mode, "idle")
        self.assertEqual(gateway.state.status_requests_sent, 0)

    async def test_plain_proxy_closes_when_cloud_is_silent(self):
        async def silent(reader, writer):
            await asyncio.sleep(30)

        _, cloud_port = await self.cloud(handler=silent)
        _, port = await self.start(connection_mode="cloud_proxy", upstream_port=cloud_port)
        reader, writer = await self.module(port)
        writer.write(connect())
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(1), 3), b"")

    async def test_dead_peer_detection_is_set_on_both_sockets(self):
        _, cloud_port = await self.cloud()
        gateway, port = await self.start(connection_mode="cloud_proxy", upstream_port=cloud_port)
        seen = []
        original = g.tune_socket

        def spy(writer):
            original(writer)
            seen.append(writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE))

        g.tune_socket = spy
        try:
            reader, writer = await self.module(port)
            writer.write(connect())
            await writer.drain()
            await next_frame(reader)
        finally:
            g.tune_socket = original
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(seen))


class CaptureTests(Base):
    def read_capture(self):
        raw = PCAP.read_bytes()
        ptr, seen, ups, downs = 24, set(), [], []
        while ptr + 16 <= len(raw):
            _, _, size, _ = struct.unpack_from("<IIII", raw, ptr)
            ptr += 16
            data = raw[ptr : ptr + size]
            ptr += size
            if data[:2] != b"\x08\x00" or data[20:][9] != 6:
                continue
            ip = data[20:]
            tcp = ip[4 * (ip[0] & 15) : int.from_bytes(ip[2:4], "big")]
            source, target, seq = struct.unpack("!HHI", tcp[:8])
            payload = tcp[4 * (tcp[12] >> 4) :]
            if payload and 63060 in (source, target) and (source, target, seq, payload) not in seen:
                seen.add((source, target, seq, payload))
                (ups if target == 1883 else downs).append(payload)
        return ups, downs

    async def test_local_broker_answers_like_the_real_cloud(self):
        if not PCAP.exists():
            self.skipTest("Private capture not available")
        ups, downs = self.read_capture()
        _, port = await self.start()
        reader, writer = await self.module(port)
        answers = []
        for packet in ups:
            writer.write(packet)
            await writer.drain()
            head, body = await next_frame(reader)
            answers.append(g.frame(head, body))
        self.assertEqual(answers[0], downs[0], "CONNACK")
        self.assertEqual(answers[1], downs[1], "SUBACK")
        real_topic, real = g.get_publish(*g.MQTTFrames().feed(downs[2])[0])
        mine_topic, mine = g.get_publish(*g.MQTTFrames().feed(answers[2])[0])
        self.assertEqual(real_topic, mine_topic)
        key = g.signing_key(g.read_connect_password(g.MQTTFrames().feed(ups[0])[0][1]))
        real_obj, mine_obj = json.loads(real), json.loads(mine)
        self.assertEqual(list(real_obj), list(mine_obj))
        rebuilt = {k: real_obj["srvMsgId"] if k == "srvMsgId" else v for k, v in mine_obj.items() if k != "_sign"}
        self.assertEqual(g.sign_obj(rebuilt, key), real)

    async def test_proxy_passes_real_session_unchanged(self):
        if not PCAP.exists():
            self.skipTest("Private capture not available")
        ups, downs = self.read_capture()
        received = bytearray()

        async def replay(reader, writer):
            for index, _ in enumerate(ups):
                received.extend(await reader.read(65536))
                writer.write(downs[index])
                await writer.drain()
            await asyncio.sleep(30)

        _, cloud_port = await self.cloud(handler=replay)
        gateway, port = await self.start(connection_mode="cloud_proxy", upstream_port=cloud_port)
        reader, writer = await self.module(port)
        got = bytearray()
        for packet in ups:
            writer.write(packet)
            await writer.drain()
            got.extend(g.frame(*(await next_frame(reader))))
        self.assertEqual(bytes(received), b"".join(ups))
        self.assertEqual(bytes(got), b"".join(downs[: len(ups)]))
        self.assertEqual(gateway.state.invalid_messages, 0)
        self.assertEqual(gateway.state.verified_messages, 1)
        self.assertEqual(gateway.state.downlink_keys, {"_sync_ACK", "clMsgId"})


class ParameterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "custom_components/centrometal_local"))
        import parameters

        cls.p = parameters

    def test_commands_stay_available_during_a_short_reconnect(self):
        self.assertTrue(self.p.commands_available({"connection_mode": "local", "mode": "idle", "data_fresh": True}))
        self.assertFalse(self.p.commands_available({"connection_mode": "local", "mode": "idle", "data_fresh": False}))
        self.assertFalse(
            self.p.commands_available({"connection_mode": "cloud_proxy", "mode": "proxy", "data_fresh": True})
        )
        self.assertFalse(self.p.commands_available(None))

    def test_display_values_match_the_cloud_integration(self):
        show = self.p.display_value
        self.assertEqual(show("B_Tak1_1", 60), 60.0)
        self.assertEqual(show("B_STATE", "D3"), "D3: Power D3")
        self.assertEqual(show("B_STATE", "OFF"), "OFF: Switched off")
        self.assertEqual(show("B_STATE", "XX"), "Unknown (XX)")
        self.assertEqual(show("B_start", 3), "Cleaning")
        self.assertEqual(show("B_fireS", 0), "Off")
        self.assertEqual(show("K1B_zahP", 1), "On")
        self.assertEqual(show("K1B_P", 0), "Off")
        self.assertEqual(show("B_razina", 2), "Full")
        self.assertEqual(show("B_specG", 0), "None")
        self.assertEqual(show("B_SUP_TYPE", 2), "Supervision + control")
        self.assertEqual(show("B_KONF", 42), "43. BUF + K1 DHW")
        self.assertEqual(show("B_sng", "36"), 36.0)
        self.assertEqual(show("B_Time", "6AED0FA0"), "2026-11-05 23:22:08")
        self.assertIsNone(show("B_Time", "nu"))

    def test_stage_groups(self):
        groups = {
            "S7-3": "standby",
            "D4": "modulation",
            "SP2": "ignition_startup",
            "OFF": "off",
            "S7-1": "shutdown",
            "C0": "cleaning",
            "PF0": "power_failure_recovery",
            "S0": "ignition_startup",
        }
        for code, group in groups.items():
            self.assertEqual(self.p.stage_attributes(code)["Stage group"], group, code)

    def test_missing_sensor_values_are_filtered(self):
        self.assertIsNone(self.p.display_value("B_Ths1", -55))
        self.assertIsNone(self.p.display_value("B_Tdpl1", 0))
        self.assertEqual(self.p.display_value("B_Tdpl1", 180), 180.0)

    def test_freshness(self):
        self.assertTrue(self.p.is_fresh(241))
        self.assertFalse(self.p.is_fresh(481))
        self.assertFalse(self.p.is_fresh(None))

    def test_every_pump_is_a_pump(self):
        for number_ in (2, 3, 4, 5, 9):
            name, kind, _, _, entity_id = self.p.parameter_info(f"B_P{number_}")
            self.assertTrue(name.startswith(f"P{number_} ") and name.endswith("Pump"), name)
            self.assertEqual(kind, "map")
            self.assertEqual(entity_id, f"sensor.peltec_ii_lambda_p{number_}_pump")
        self.assertEqual(self.p.parameter_info("K1B_P")[0], "P1 DHW Pump")

    def test_unknown_parameter_gets_a_raw_diagnostic_sensor(self):
        name, kind, _, diagnostic, entity_id = self.p.parameter_info("B_nou/2")
        self.assertEqual(
            (name, kind, diagnostic, entity_id), ("B_nou/2", "raw", True, "sensor.peltec_ii_lambda_b_nou_2")
        )
        self.assertEqual(self.p.display_value("B_nou/2", 7), "7")

    def test_protocol_and_tables_are_not_entities(self):
        for key in ("PING", "CMD", "wf_req", "PVAL_67_0", "PMIN_1", "E12", "W2.1", "I19.1"):
            self.assertFalse(self.p.is_entity(key), key)
        for key in ("SE00", "CMD_TIME", "B_dop"):
            self.assertTrue(self.p.is_entity(key), key)
            self.assertFalse(self.p.enabled_by_default(key), key)
        self.assertTrue(self.p.enabled_by_default("B_Tak1_1"))

    def test_duplicates_and_missing_hardware_have_no_entity(self):
        for key in (
            "B_P1",
            "B_Pk1_k2",
            "B_zahK1_K2",
            "B_Tkm1",
            "B_CMD",
            "K1B_onOff",
            "K1B_Prec",
            "K1B_Tsob",
            "K1B_Tsob1",
            "K1B_kor",
            "K1B_korN",
            "K1B_dayNight",
            "K1B_korType",
        ):
            self.assertFalse(self.p.is_entity(key), key)
        self.assertEqual(self.p.parameter_info("K1B_Tpol1")[0], "DHW Temperature")
        self.assertEqual(self.p.parameter_info("K1B_Tpol")[0], "DHW Target Temperature")

    def test_ids_and_names_are_unique_and_english(self):
        info = [self.p.parameter_info(k) for k in self.p.PARAMETERS]
        self.assertEqual(len({x[0] for x in info}), len(info))
        self.assertEqual(len({x[4] for x in info}), len(info))
        for name, *_ in info:
            self.assertTrue(name.isascii(), name)

    def test_attributes_the_logic_reads(self):
        values = {"B_STATE": "S7-3", "B_start": 0, "B_fireS": 1, "B_Oxy1": 18.1, "B_specG": 4, "B_KONF": 42}
        self.assertEqual(self.p.extra_attributes("B_STATE", values)["Raw stage code"], "S7-3")
        self.assertEqual(self.p.extra_attributes("B_start", values)["Boiler state"], "S7-3")
        self.assertTrue(self.p.extra_attributes("B_Oxy1", values)["Flame detected"])
        self.assertIn("grate", self.p.extra_attributes("B_specG", values)["Meaning"])
        self.assertEqual(self.p.extra_attributes("B_KONF", values)["P2"], "DHW Recirculation Pump (K1)")

    def test_the_peltec_ii_keeps_every_name_and_entity(self):
        for product in (None, "peltec2"):
            for key, (name, kind, extra, diagnostic, _) in self.p.PARAMETERS.items():
                self.assertEqual(self.p.parameter_info(key, product)[:4], (name, kind, extra, diagnostic), key)
                self.assertTrue(self.p.is_entity(key, product), key)
            for key in self.p.PELTEC2_DUPLICATES:
                self.assertFalse(self.p.is_entity(key, product), key)
        self.assertEqual(self.p.display_value("B_KONF", 42, "peltec2"), "43. BUF + K1 DHW")

    def test_another_boiler_gets_the_names_of_its_family(self):
        info = self.p.parameter_info
        self.assertEqual(info("CNT_1", "biopl")[:3], ("Operation Pellets", "counter", "min"))
        self.assertEqual(info("CNT_15", "biopl")[:3], ("Grate Cleaning", "counter", None))
        self.assertEqual(info("CNT_3", "cmpelet")[:3], ("Number of Burner Starts", "counter", None))
        self.assertEqual(info("CNT_1", "cmpelet")[:3], ("Working DHW Only", "counter", "min"))
        # The return flow sensor (BioTec-L boiler manual, S7); named "Mixer Temperature" up to 1.7.7, entity_id kept.
        self.assertEqual(info("B_Tpov1", "biopl")[0], "Return Flow Temperature")
        self.assertEqual(info("B_Tpov1", "biotec")[4], "sensor.peltec_ii_lambda_mixer_temperature")
        self.assertEqual(info("B_Tpov1", "peltec")[0], "Return Flow Temperature")
        self.assertEqual(info("B_fan", "cmpelet")[:2], ("Heater Fan State", "map"))
        self.assertEqual(info("B_P2", "peltec")[0], "P2 Pump")
        # A counter that the family's own list does not have keeps its raw name, off until someone wants it.
        self.assertEqual(info("CNT_7", "biotec")[:2], ("CNT_7", "raw"))
        self.assertFalse(self.p.enabled_by_default("CNT_7", "biotec"))
        # The PelTec II duplicates are the only readings of these on a boiler without a switch.
        for key in self.p.PELTEC2_DUPLICATES:
            self.assertTrue(self.p.is_entity(key, "biopl"), key)
        self.assertEqual(info("B_P1", "biopl")[0], "Boiler Pump")
        self.assertEqual(self.p.display_value("B_KONF", 42, "biopl"), "42")

    def test_a_peltec_of_the_first_generation(self):
        """As the diagnostics of a PelTec-lambda 36 (v2.87_30L) and its regulation manual show it."""
        show = self.p.display_value
        # The stages of the PelTec II, with the same texts; "CO" is how the manual prints the grate cleaning.
        self.assertEqual(show("B_STATE", "OFF", "peltec"), "OFF: Switched off")
        self.assertEqual(show("B_STATE", "D6", "peltec"), "D6: Power D6 (max)")
        self.assertEqual(show("B_STATE", "CO", "peltec"), "C0: Grate cleaning")
        attributes = self.p.extra_attributes("B_STATE", {"B_STATE": "CO"}, "peltec")
        self.assertEqual((attributes["Raw stage code"], attributes["Stage group"]), ("CO", "cleaning"))
        # The rated power comes as text with its unit, and the app keeps it.
        self.assertEqual(show("B_sng", "36kW", "peltec"), 36.0)
        self.assertEqual(show("B_sng", 36, "peltec2"), 36)
        self.assertTrue(self.p.valid_raw("B_sng", "36kW"))
        self.assertFalse(self.p.valid_raw("B_sng", "kW"))
        # The configuration by its name in the manual; B_KONF counts from 0.
        self.assertEqual(show("B_KONF", "3", "peltec"), "4. BUF")
        self.assertEqual(show("B_KONF", 14, "peltec"), "15. CRO -- DHW")
        self.assertEqual(show("B_KONF", 40, "peltec"), "40")
        self.assertEqual(self.p.parameter_info("CNT_8", "peltec")[0], self.p.parameter_info("CNT_8", "peltec2")[0])
        # A sensor that is not connected reports -55.
        self.assertIsNone(show("B_Tva1", "-55", "peltec"))
        self.assertIsNone(show("B_Tkm1", -55, "peltec"))
        # Errors and warnings by the manual; a circuit of the code after the dot.
        self.assertEqual(self.p.code_description("E22", "peltec"), "Fuel level")
        self.assertEqual(self.p.code_description("E29.3", "peltec"), "CM2K circuit sensor")
        self.assertIsNone(self.p.code_description("E99", "peltec"))
        self.assertIsNone(self.p.code_description("E22", "compact"))
        # The grate and the mixing valve by what they do on this boiler; the entity ids stay.
        info = self.p.parameter_info
        self.assertEqual(info("B_REO", "peltec")[0], "Burner Grate Opening")
        self.assertEqual(info("B_REC", "peltec")[0], "Burner Grate Closing")
        self.assertEqual(info("B_bup", "peltec")[0], "Burner Grate At Rest")
        self.assertEqual(info("B_MPO", "peltec")[0], "Mixing Valve Opening")
        self.assertEqual(info("B_MPC", "peltec")[0], "Mixing Valve Closing")
        self.assertEqual(info("B_Out1", "peltec")[0], "Output Bitmask")
        for key in ("B_REO", "B_REC", "B_bup", "B_MPO", "B_MPC", "B_Out1"):
            self.assertEqual(info(key, "peltec")[4], info(key, "peltec2")[4], key)
            self.assertEqual(info(key, "peltec")[1], info(key, "peltec2")[1], key)
        self.assertEqual(info("B_REO", "compact")[0], "DHW Recirculation Pump")
        self.assertEqual(show("B_Out1", "a2", "peltec"), "a2")
        # The mixing valve position: 200.1 at each start is not one.
        self.assertEqual(show("B_misP", 47.9, "peltec"), 47.9)
        self.assertIsNone(show("B_misP", 200.1, "peltec"))
        # A fuel level of 0 without the fuel level option is not an empty tank.
        self.assertIsNone(show("B_razP", 0, "peltec", {"B_addConf": "0"}))
        self.assertIsNone(show("B_razP", "0", "peltec", {}))
        self.assertEqual(show("B_razP", 0, "peltec", {"B_addConf": "8"}), 0)
        self.assertEqual(show("B_razP", 35, "peltec", {"B_addConf": "0"}), 35)
        self.assertEqual(show("B_razP", 0, "peltec2", {"B_addConf": "0"}), 0)
        self.assertEqual(self.p.extra_attributes("B_KONF", {"B_KONF": 42}, "biopl"), {"Original name": "B_KONF"})

    def test_a_biotec_l_and_a_pelet_set_have_their_own_stages(self):
        """BioTec-L manual pages 60-62, CPREG-Touch manual page 49: the same texts as the cloud integration."""
        biotec_l = {"B_PRODNAME": "BioTec-L"}
        show = self.p.display_value
        self.assertEqual(
            show("B_STATE", "S1", "biotec", biotec_l), "S1: Ignition 2/3, waiting for flue gas above 50 °C"
        )
        self.assertEqual(show("B_STATE", "PF-GLW2", "biotec", biotec_l), "PF-GLW2: Power failure — Keeping the glow")
        self.assertEqual(show("B_STATE", "S7", "biotec", biotec_l), "Unknown (S7)")
        self.assertEqual(show("B_STATE", "S7-3", "cmpelet"), "S7-3: Standby, waiting for start conditions")
        self.assertEqual(show("B_STATE", "M-1", "cmpelet"), "Unknown (M-1)")
        # Another BioTec, and the PelTec II, keep the PelTec II texts.
        self.assertEqual(show("B_STATE", "S1", "biotec", {"B_PRODNAME": "BioTec"}), "S1: Not in use")
        self.assertEqual(show("B_STATE", "S1"), "S1: Not in use")
        attributes = self.p.extra_attributes("B_STATE", {"B_STATE": "GLW2", **biotec_l}, "biotec")
        self.assertEqual((attributes["Stage group"], attributes["Description"]), ("glow", "Keeping the glow"))
        attributes = self.p.extra_attributes("B_STATE", {"B_STATE": "M3"}, "cmpelet")
        self.assertEqual((attributes["Stage group"], attributes["Power level"]), ("modulation", 3))
        self.assertEqual(self.p.extra_attributes("B_STATE", {"B_STATE": "A7-1"}, "cmpelet")["Stage group"], "unknown")

    def test_codes_and_the_pelet_set_configuration_are_spelled_out(self):
        self.assertEqual(self.p.code_description("W11", "biotec", {"B_PRODNAME": "BioTec-L"}), "Out of fuel")
        self.assertEqual(self.p.code_description("E2", "cmpelet"), "Ignition error")
        self.assertIsNone(self.p.code_description("E12", "peltec2"))
        self.assertIsNone(self.p.code_description("W11", "biotec", {"B_PRODNAME": "BioTec"}))
        attributes = self.p.extra_attributes("B_KONF_STR", {"B_KONF_STR": "A.7.2"}, "cmpelet")
        self.assertEqual(attributes["Boiler connection"], "Accumulation tank via 3-way thermostatic valve")
        self.assertEqual(attributes["DHW"], "DHW tank in the boiler")
        self.assertEqual(attributes["Heating circuits with mixing valve"], "2")
        self.assertEqual(self.p.pelet_set_configuration("G.1.1"), {})
        self.assertEqual(self.p.display_value("B_KONF_STR", "A.7.2", "cmpelet"), "A.7.2")

    def test_heating_circuits_and_wood_boiler_readings_are_named(self):
        info = self.p.parameter_info
        self.assertEqual(info("C1B_Tsob1")[:2], ("Circuit 1 Room Measured Temperature", "temperature"))
        self.assertEqual(info("C2B_Tpol")[:2], ("Circuit 2 Flow Target Temperature", "setpoint"))
        self.assertEqual(info("K3B_P")[0], "K3 Circuit Pump")
        self.assertEqual(self.p.display_value("C1B_dayNight", 1), "Night")
        self.assertEqual(info("C1B_unknown")[:2], ("C1B_unknown", "raw"))
        self.assertEqual(info("B_Tk1b", "biopl")[:2], ("Boiler Temperature Wood", "temperature"))
        self.assertEqual(self.p.display_value("B_Tlo1", 650), 650.0)  # a firebox runs far above 145 °C
        self.assertIsNone(self.p.display_value("B_Tlo1", "?"))
        self.assertTrue(self.p.is_fresh(10_000, "B_WifiVER"))
        # The app checks only the PelTec II's parameters: nothing an untested boiler sends is thrown away.
        self.assertTrue(self.p.valid_raw("B_Tlo1", "?"))

    def test_names_and_ids_are_unique_for_every_family(self):
        circuits = [f"{c}B{part}" for c in ("C1", "C2", "C3", "C4", "K2", "K3", "K4") for part in self.p.CIRCUIT_PARTS]
        for product in (None, *self.p.PRODUCT_NAMES):
            keys = {
                *self.p.PARAMETERS,
                *self.p.OTHER_PARAMETERS,
                *self.p.OTHER_PRODUCTS.get(product, {}),
                *self.p.OTHER_PRODUCT_DEFAULTS,
                *circuits,
            }
            info = [self.p.parameter_info(k, product) for k in keys if self.p.is_entity(k, product)]
            self.assertEqual(len({x[0].casefold() for x in info}), len(info), product)
            self.assertEqual(len({x[4] for x in info}), len(info), product)
            for name, *_ in info:
                self.assertTrue(name.isascii(), name)


class CommandTests(Base):
    async def api(self, gateway, raw):
        server = await asyncio.start_server(lambda r, w: g.send_http_status(r, w, gateway), "127.0.0.1", 0)
        self.servers.append(server)
        reader, writer = await self.module(server.sockets[0].getsockname()[1])
        writer.write(raw)
        await writer.drain()
        return await asyncio.wait_for(reader.read(), 3)

    def post(self, body):
        return b"POST /command HTTP/1.1\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)

    async def test_command_reaches_the_module_signed_then_refresh(self):
        gateway, port = await self.start()
        reader, _ = await self.handshake(port)
        self.assertIn(b"200 OK", await self.api(gateway, self.post(b'{"CMD":1}')))
        head, body = await next_frame(reader)
        raw = g.get_publish(head, body)[1]
        self.assertTrue(raw.startswith(b'{"CMD":1,"srvMsgId":3,"_sign":"'), raw[:40])
        self.assertIsNotNone(g.verify_payload(raw, KEY))
        self.assertIn("REFRESH", await next_message(reader))
        self.assertIn('"CMD": 1', gateway.state.last_command)

    async def test_only_0_and_1_are_accepted(self):
        gateway, port = await self.start()
        await self.handshake(port)
        for body in (b'{"CMD":2}', b'{"CMD":"1"}', b'{"CMD":true}', b'{"PWR 1":1}', b"[]", b"nu"):
            self.assertFalse(b"200 OK" in await self.api(gateway, self.post(body)), body)

    async def test_refused_without_a_synchronised_session(self):
        gateway, _ = await self.start()
        self.assertIn(b"409", await self.api(gateway, self.post(b'{"CMD":1}')))

    async def test_refused_in_proxy_mode(self):
        _, cloud_port = await self.cloud()
        gateway, port = await self.start(connection_mode="cloud_proxy", upstream_port=cloud_port)
        reader, writer = await self.module(port)
        writer.write(connect())
        await writer.drain()
        await next_frame(reader)
        self.assertIn(b"409", await self.api(gateway, self.post(b'{"CMD":1}')))

    async def test_refused_after_the_session_ends(self):
        gateway, port = await self.start()
        _, writer = await self.handshake(port)
        writer.close()
        await asyncio.sleep(0.1)
        self.assertIn(b"409", await self.api(gateway, self.post(b'{"CMD":1}')))


class SettingTests(CommandTests):
    def post_setting(self, body):
        return b"POST /setting HTTP/1.1\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)

    async def test_settings_are_read_after_sync_one_at_a_time(self):
        gateway, port = await self.start(first_poll_delay_seconds=60)
        reader, _ = await self.handshake(port)
        seen = []
        for _ in range(len(g.READ_SLOTS)):
            seen.append(next(k for k in await next_message(reader, 6) if k.startswith("PRD")))
        self.assertEqual(sorted(seen), sorted(f"PRD {slot}" for slot in g.READ_SLOTS))

    async def test_setting_is_written_signed_and_read_back(self):
        gateway, port = await self.start(first_poll_delay_seconds=60)
        reader, _ = await self.handshake(port)
        self.assertIn(b"200 OK", await self.api(gateway, self.post_setting(b'{"slot":67,"value":66.0}')))
        raw = g.get_publish(*(await next_frame(reader)))[1]
        self.assertTrue(raw.startswith(b'{"PWR 67":66,"srvMsgId":'), raw[:40])
        self.assertEqual((await next_message(reader, 6)).get("PRD 67"), "VAL")

    async def test_settings_outside_limits_or_unknown_are_refused(self):
        gateway, port = await self.start(first_poll_delay_seconds=60)
        await self.handshake(port)
        for body in (
            b'{"slot":67,"value":86}',
            b'{"slot":67,"value":39}',
            b'{"slot":1,"value":50}',
            b'{"slot":67,"value":"66"}',
            b'{"slot":67,"value":true}',
            b'{"slot":"67","value":66}',
            b"{}",
            b'{"slot":71,"value":31}',
            b'{"slot":291,"value":50.3}',
            b'{"slot":292,"value":5.5}',
            b'{"slot":67,"value":66.5}',
        ):
            self.assertFalse(b"200 OK" in await self.api(gateway, self.post_setting(body)), body)

    async def test_mode_and_priority_take_only_their_values(self):
        gateway, port = await self.start(first_poll_delay_seconds=60)
        await self.handshake(port)
        for body in (b'{"slot":4,"value":3}', b'{"slot":898,"value":0}'):
            self.assertIn(b"200 OK", await self.api(gateway, self.post_setting(body)), body)
        for body in (
            b'{"slot":4,"value":4}',
            b'{"slot":4,"value":1.5}',
            b'{"slot":898,"value":2}',
            b'{"slot":5,"value":1}',
        ):
            self.assertFalse(b"200 OK" in await self.api(gateway, self.post_setting(body)), body)

    async def test_dhw_temperature_takes_whole_degrees(self):
        gateway, port = await self.start(first_poll_delay_seconds=60)
        await self.handshake(port)
        self.assertIn(b"200 OK", await self.api(gateway, self.post_setting(b'{"slot":291,"value":51}')))
        self.assertFalse(b"200 OK" in await self.api(gateway, self.post_setting(b'{"slot":291,"value":50.5}')))

    async def test_k1_circuit_is_written_as_0_or_1(self):
        gateway, port = await self.start(first_poll_delay_seconds=60)
        reader, _ = await self.handshake(port)
        self.assertIn(b"200 OK", await self.api(gateway, self.post_setting(b'{"slot":272,"value":0}')))
        raw = g.get_publish(*(await next_frame(reader)))[1]
        self.assertTrue(raw.startswith(b'{"PWR 272":0,"srvMsgId":'), raw[:40])
        self.assertFalse(b"200 OK" in await self.api(gateway, self.post_setting(b'{"slot":272,"value":2}')))

    async def test_refused_without_a_session(self):
        gateway, _ = await self.start()
        self.assertIn(b"409", await self.api(gateway, self.post_setting(b'{"slot":67,"value":66}')))


class MalformedTests(Base):
    async def test_cut_frame_does_not_end_the_local_session(self):
        gateway, port = await self.start(first_poll_delay_seconds=60)
        reader, writer = await self.handshake(port)
        writer.write(bytes([0x30]) + b"\xff\xff\xff\xff\xff" + b"x" * 8)
        await writer.drain()
        await asyncio.sleep(0.1)
        self.assertEqual(gateway.state.malformed_frames, 1)
        self.assertTrue(gateway.state.module_connected)
        writer.write(up({"PING": 7, "clMsgId": 200}))
        await writer.drain()
        for _ in range(12):
            message = await next_message(reader, 4)
            if "PING_ACK" in message:
                break
        self.assertEqual(message["PING_ACK"], 7)

    async def test_publish_before_connect_is_ignored(self):
        gateway, port = await self.start(first_poll_delay_seconds=60)
        reader, writer = await self.module(port)
        writer.write(up({"CNT_0": 1, "clMsgId": 1}) + connect() + subscribe())
        await writer.drain()
        self.assertEqual(await next_frame(reader), (0x20, b"\x00\x00"))
        self.assertEqual(gateway.state.values, {})

    async def test_data_stays_fresh_during_a_short_reconnect(self):
        state = g.State()
        state.ingest({"B_Tak1_1": 60, "clMsgId": 1})
        state.module_connected = False
        self.assertTrue(state.snapshot()["data_fresh"])


class ModuleStreamTests(Base):
    AT = b"AT+CWLIF\r\n" * 8 + b"AT+CW"

    def test_clean_frames_pass_unchanged(self):
        frames = g.ModuleFrames()
        stream = connect() + subscribe() + up({"B_Tk1": 60, "clMsgId": 1}) + g.frame(0xC0) + g.frame(0xE0)
        self.assertEqual([h >> 4 for h, _ in frames.feed(stream)], [1, 8, 3, 12, 14])
        self.assertEqual(frames.runs, 0)

    def test_a_frame_arriving_byte_by_byte_is_not_skipped(self):
        frames = g.ModuleFrames()
        seen = []
        for byte in connect() + up({"B_Tk1": 60, "clMsgId": 1}):
            seen.extend(frames.feed(bytes([byte])))
        self.assertEqual(len(seen), 2)
        self.assertEqual(frames.runs, 0)

    def test_at_text_from_the_capture_loses_nothing(self):
        frames = g.ModuleFrames()
        first, second = up({"B_Tk1": 60, "clMsgId": 1}), up({"B_Tk1": 61, "clMsgId": 2})
        decoded = frames.feed(first + self.AT + second)
        self.assertEqual(len(decoded), 2)
        self.assertEqual(frames.runs, 1)
        self.assertIn(b"AT+", frames.skipped)

    def test_at_text_inside_a_message_costs_only_that_message(self):
        frames = g.ModuleFrames()
        cut, good = up({"B_Tk1": 60, "clMsgId": 1}), up({"B_Tk1": 61, "clMsgId": 2})
        decoded = frames.feed(cut[:40] + self.AT + good + up({"B_Tk1": 62, "clMsgId": 3}))
        values = [g.verify_payload(g.get_publish(h, b)[1], KEY)["B_Tk1"] for h, b in decoded]
        self.assertEqual(values, [61, 62])

    def test_huge_declared_length_does_not_hold_back_the_next_messages(self):
        frames = g.ModuleFrames()
        decoded = frames.feed(b"\x30" + g.varint(500000) + b"\x00\x10cm.inst.peltec2" + up({"B_Tk1": 61, "clMsgId": 2}))
        self.assertEqual(len(decoded), 1)

    def test_digits_read_as_publish_do_not_stop_anything(self):
        frames = g.ModuleFrames()
        decoded = frames.feed(b"0123456789012345" + up({"B_Tk1": 61, "clMsgId": 2}))
        self.assertEqual(len(decoded), 1)
        self.assertEqual(frames.runs, 1)

    async def test_session_survives_and_counts_it(self):
        gateway, port = await self.start()
        _, writer = await self.handshake(port)
        writer.write(self.AT + b"0123" + up({"B_Tk1": 61, "clMsgId": 200}))
        await writer.drain()
        await asyncio.sleep(0.2)
        self.assertTrue(gateway.state.module_connected)
        self.assertEqual(gateway.state.values["B_Tk1"], 61)
        self.assertEqual(gateway.state.malformed_frames, 1)
        self.assertIn("AT text", gateway.state.last_malformed)
        self.assertEqual(gateway.state.sessions_closed, 0)


class PendingCommandTests(Base):
    async def wait_for_key(self, reader, key, timeout):
        end = time.monotonic() + timeout
        while True:
            message = await next_message(reader, max(0.1, end - time.monotonic()))
            if key in message:
                return message

    async def test_command_during_a_reconnect_arrives_after_it(self):
        gateway, port = await self.start(first_poll_delay_seconds=0)
        _, writer = await self.handshake(port)
        writer.write(up({"B_CMD": 0, "clMsgId": 200}))
        await writer.drain()
        await asyncio.sleep(0.1)
        writer.close()
        await asyncio.sleep(0.1)
        self.assertFalse(gateway.state.module_connected)
        self.assertTrue(gateway.command(1))
        reader, _ = await self.handshake(port, ack=201)  # the module continues after 200, the highest it used
        self.assertEqual((await self.wait_for_key(reader, "CMD", 5))["CMD"], 1)

    async def test_no_repeat_when_the_first_answer_shows_it_arrived(self):
        gateway, port = await self.start(first_poll_delay_seconds=0)
        _, writer = await self.handshake(port)
        writer.write(up({"B_CMD": 0, "clMsgId": 200}))
        await writer.drain()
        await asyncio.sleep(0.1)
        writer.close()
        await asyncio.sleep(0.1)
        gateway.command(1)
        reader, writer = await self.handshake(port, ack=201)
        writer.write(up({"B_CMD": 1, "clMsgId": 201}))
        await writer.drain()
        await asyncio.sleep(0.1)
        self.assertIsNone(gateway.status()["pending_command"])

    async def test_echo_ends_the_repeats(self):
        gateway, port = await self.start()
        reader, writer = await self.handshake(port)
        writer.write(up({"B_CMD": 0, "clMsgId": 200}))
        await writer.drain()
        await asyncio.sleep(0.1)
        self.assertTrue(gateway.command(1))
        self.assertEqual((await self.wait_for_key(reader, "CMD", 2))["CMD"], 1)
        self.assertEqual(gateway.status()["pending_command"], 1)
        writer.write(up({"B_CMD": 1, "clMsgId": 201}))
        await writer.drain()
        await asyncio.sleep(0.1)
        self.assertIsNone(gateway.status()["pending_command"])

    async def test_repeated_without_echo_then_given_up(self):
        gateway, port = await self.start()
        gateway.commands.power_retry_seconds, gateway.commands.give_up_seconds = 0.2, 1.2
        reader, _ = await self.handshake(port)
        self.assertTrue(gateway.command(1))
        await self.wait_for_key(reader, "CMD", 1)
        await self.wait_for_key(reader, "CMD", 1)
        await asyncio.sleep(1.5)
        status = gateway.status()
        self.assertIsNone(status["pending_command"])
        self.assertEqual(status["commands"]["power"]["state"], "expired")

    async def test_no_fresh_readings_no_command(self):
        gateway = g.Gateway(config())
        self.assertFalse(gateway.command(1))


class ValuesAcrossRestartTests(unittest.IsolatedAsyncioTestCase):
    async def test_values_keep_their_age(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "v.json")
            state = g.State(values_path=path)
            state.ingest({"B_Tak1_1": 60, "clMsgId": 1})
            state.value_times["B_Tak1_1"] -= 100
            state.save_values()
            again = g.State(values_path=path).snapshot()
            self.assertEqual(again["values"]["B_Tak1_1"], 60)
            self.assertGreaterEqual(again["value_age_seconds"]["B_Tak1_1"], 100)
            self.assertTrue(again["data_fresh"])

    async def test_values_older_than_eight_minutes_are_not_fresh(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "v.json")
            state = g.State(values_path=path)
            state.ingest({"B_Tak1_1": 60, "clMsgId": 1})
            state.value_times["B_Tak1_1"] -= 500
            state.save_values()
            self.assertFalse(g.State(values_path=path).snapshot()["data_fresh"])

    async def test_broken_or_missing_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "v.json")
            self.assertEqual(g.State(values_path=path).values, {})
            Path(path).write_text("{nu")
            self.assertEqual(g.State(values_path=path).values, {})


def load_integration():
    """The integration package with just enough of Home Assistant and aiohttp stubbed to run its own logic."""

    class ClientError(Exception):
        pass

    class UpdateFailed(Exception):
        pass

    class Coordinator:
        def __init__(self, hass, logger, **kwargs):
            self.hass, self.data = hass, None

    def base():
        class Base:
            def __init__(self, *args, **kwargs):
                pass

        return Base

    Base = base()
    CoordinatorEntity = base()
    issue_registry = {
        "async_create_issue": lambda *a, **k: None,
        "async_delete_issue": lambda *a, **k: None,
        "IssueSeverity": types.SimpleNamespace(WARNING="warning"),
    }
    stubs = {
        "aiohttp": {"ClientError": ClientError, "ClientTimeout": lambda **kw: None},
        "homeassistant": {},
        "homeassistant.config_entries": {"ConfigEntry": object},
        "homeassistant.const": {
            "EntityCategory": types.SimpleNamespace(DIAGNOSTIC="d", CONFIG="c"),
            "UnitOfTemperature": types.SimpleNamespace(CELSIUS="C"),
        },
        "homeassistant.core": {"HomeAssistant": object, "callback": lambda function: function},
        "homeassistant.exceptions": {"HomeAssistantError": Exception, "ConfigEntryNotReady": Exception},
        "homeassistant.components": {},
        "homeassistant.components.diagnostics": {"async_redact_data": lambda data, keys: data},
        "homeassistant.components.binary_sensor": {
            "BinarySensorDeviceClass": types.SimpleNamespace(CONNECTIVITY="c", PROBLEM="p"),
            "BinarySensorEntity": Base,
        },
        "homeassistant.components.number": {"NumberEntity": Base, "NumberMode": types.SimpleNamespace(BOX="box")},
        "homeassistant.components.switch": {"SwitchEntity": Base},
        "homeassistant.components.select": {"SelectEntity": Base},
        "homeassistant.components.sensor": {
            "SensorDeviceClass": types.SimpleNamespace(TEMPERATURE="t"),
            "SensorEntity": Base,
            "SensorStateClass": types.SimpleNamespace(MEASUREMENT="m", TOTAL_INCREASING="i"),
        },
        "homeassistant.helpers": {
            "issue_registry": types.SimpleNamespace(**issue_registry),
            "entity_registry": types.SimpleNamespace(),
        },
        "homeassistant.helpers.entity_registry": {},
        "homeassistant.helpers.device_registry": {"DeviceInfo": dict},
        "homeassistant.helpers.aiohttp_client": {"async_get_clientsession": None},
        "homeassistant.helpers.issue_registry": issue_registry,
        "homeassistant.helpers.update_coordinator": {
            "DataUpdateCoordinator": Coordinator,
            "UpdateFailed": UpdateFailed,
            "CoordinatorEntity": CoordinatorEntity,
        },
    }
    for name, fields in stubs.items():
        module = types.ModuleType(name)
        module.__dict__.update(fields)
        module.__path__ = []
        sys.modules[name] = module
    folder = ROOT / "custom_components/centrometal_local"
    spec = importlib.util.spec_from_file_location(
        "centrometal_local", folder / "__init__.py", submodule_search_locations=[str(folder)]
    )
    package = importlib.util.module_from_spec(spec)
    for name in [n for n in sys.modules if n.startswith("centrometal_local.")]:
        del sys.modules[name]
    sys.modules["centrometal_local"] = package
    spec.loader.exec_module(package)
    return package, ClientError, UpdateFailed


class CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    def coordinator(self, package, data):
        coordinator = package.GatewayCoordinator.__new__(package.GatewayCoordinator)
        coordinator.hass, coordinator.data = types.SimpleNamespace(), data
        coordinator.host, coordinator.port, coordinator.token = "h", 1, None
        coordinator._last_answer = None
        coordinator._values, coordinator._received, coordinator._reported_commands = {}, {}, None
        return coordinator

    def session_that_fails(self, package, error):
        class Failing:
            def get(self, *args, **kwargs):
                raise error

        package.async_get_clientsession = lambda hass: Failing()

    async def test_app_silence_is_tolerated_for_120_seconds_then_not(self):
        package, ClientError, UpdateFailed = load_integration()
        self.session_that_fails(package, ClientError())
        coordinator = self.coordinator(package, {"values": {"B_Tak1_1": 60}})
        coordinator._last_answer = time.monotonic() - 100
        self.assertEqual(await coordinator._async_update_data(), {"values": {"B_Tak1_1": 60}})
        coordinator._last_answer = time.monotonic() - 121
        with self.assertRaises(UpdateFailed):
            await coordinator._async_update_data()

    async def test_nothing_to_keep_at_the_first_read(self):
        package, ClientError, UpdateFailed = load_integration()
        self.session_that_fails(package, ClientError())
        with self.assertRaises(UpdateFailed):
            await self.coordinator(package, None)._async_update_data()

    def stream_coordinator(self, package):
        coordinator = self.coordinator(package, None)
        fired = []
        coordinator.hass = types.SimpleNamespace(
            bus=types.SimpleNamespace(async_fire=lambda name, data: fired.append((name, data)))
        )
        return coordinator, fired

    def test_a_delta_adds_to_the_snapshot_and_refreshes_the_age(self):
        package, *_ = load_integration()
        coordinator, _ = self.stream_coordinator(package)
        data = coordinator._apply(
            {"values": {"B_Tk1": 60, "B_Tak1_1": 55}, "value_age_seconds": {"B_Tk1": 100, "B_Tak1_1": 100}}
        )
        self.assertGreaterEqual(data["value_age_seconds"]["B_Tk1"], 100)
        data = coordinator._apply({"type": "delta", "values": {"B_Tk1": 61}, "seen": ["B_Tak1_1"], "mode": "local"})
        self.assertEqual(data["values"], {"B_Tk1": 61, "B_Tak1_1": 55})
        self.assertLess(data["value_age_seconds"]["B_Tak1_1"], 5)
        self.assertEqual(data["mode"], "local")

    def test_a_snapshot_of_a_known_report_keeps_its_moment(self):
        package, *_ = load_integration()
        coordinator, _ = self.stream_coordinator(package)
        coordinator._apply(
            {"values": {"B_Tk1": 60, "B_Tak1_1": 55}, "value_age_seconds": {"B_Tk1": 100, "B_Tak1_1": 100}}
        )
        first = coordinator.reported_at("B_Tk1")
        coordinator._apply(
            {"values": {"B_Tk1": 60, "B_Tak1_1": 55}, "value_age_seconds": {"B_Tk1": 100.4, "B_Tak1_1": 3}}
        )
        self.assertEqual(coordinator.reported_at("B_Tk1"), first, "the same report, seen again")
        self.assertGreater(coordinator.reported_at("B_Tak1_1"), first, "reported again in the meantime")
        coordinator._apply({"type": "delta", "values": {}, "seen": ["B_Tk1"]})
        self.assertGreater(coordinator.reported_at("B_Tk1"), first)
        self.assertIsNone(coordinator.reported_at("B_none"))

    def test_a_finished_command_becomes_one_event_and_old_ones_none(self):
        package, *_ = load_integration()
        coordinator, fired = self.stream_coordinator(package)
        old = {"power": {"id": 1, "state": "confirmed", "value": 1}}
        coordinator._apply({"values": {}, "commands": old})
        self.assertEqual(fired, [])
        coordinator._apply({"type": "delta", "commands": {"power": {"id": 2, "state": "pending", "value": 0}}})
        self.assertEqual(fired, [])
        done = {"power": {"id": 2, "state": "expired", "value": 0}}
        coordinator._apply({"type": "delta", "commands": done})
        coordinator._apply({"type": "delta", "commands": done})
        self.assertEqual(
            fired, [("centrometal_local_command_result", {"command": "power", "id": 2, "state": "expired", "value": 0})]
        )

    def test_all_platforms_import(self):
        load_integration()
        for name in ("sensor", "binary_sensor", "switch", "number", "select", "diagnostics"):
            importlib.import_module(f"centrometal_local.{name}")


class StopTests(Base):
    async def test_stop_request_ends_the_app_and_the_session(self):
        port = free_port()
        api_port = free_port()
        gateway = g.Gateway(config(listen_port=port, api_port=api_port))
        task = asyncio.create_task(gateway.run())
        await asyncio.sleep(0.1)
        reader, writer = await self.module(port)
        writer.write(connect())
        await writer.drain()
        await next_frame(reader)
        gateway.request_stop()
        await asyncio.wait_for(task, 4)
        self.assertEqual(await asyncio.wait_for(reader.read(1), 3), b"")
        self.assertFalse(gateway.state.module_connected)


class StopKeepsTheLastSessionTests(Base):
    async def test_the_session_closed_by_a_stop_is_counted_after_the_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "values.json")
            port = free_port()
            gateway = g.Gateway(config(listen_port=port, api_port=free_port(), values_path=path))
            task = asyncio.create_task(gateway.run())
            await asyncio.sleep(0.1)
            reader, writer = await self.module(port)
            writer.write(connect())
            await writer.drain()
            await next_frame(reader)
            gateway.request_stop()
            await asyncio.wait_for(task, 4)
            self.assertEqual(g.State(values_path=path).sessions_closed, 1)


class ApiSecurityTests(Base):
    async def call(self, gateway, raw):
        server = await asyncio.start_server(lambda r, w: g.send_http_status(r, w, gateway), "127.0.0.1", 0)
        self.servers.append(server)
        reader, writer = await self.module(server.sockets[0].getsockname()[1])
        writer.write(raw)
        await writer.drain()
        return await asyncio.wait_for(reader.read(), 3)

    async def test_token_is_required_except_for_health(self):
        gateway = g.Gateway(config(api_token="sigur"))
        self.assertIn(b"401", await self.call(gateway, b"GET /status HTTP/1.1\r\n\r\n"))
        self.assertIn(b"401", await self.call(gateway, b"GET /status HTTP/1.1\r\nAuthorization: Bearer gresit\r\n\r\n"))
        self.assertIn(
            b"200 OK", await self.call(gateway, b"GET /status HTTP/1.1\r\nAuthorization: Bearer sigur\r\n\r\n")
        )
        self.assertIn(b"200 OK", await self.call(gateway, b"GET /health HTTP/1.1\r\n\r\n"))

    async def test_command_needs_the_token(self):
        gateway, port = await self.start(api_token="sigur")
        await self.handshake(port)
        body = b'{"CMD":1}'
        raw = b"POST /command HTTP/1.1\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)
        self.assertIn(b"401", await self.call(gateway, raw))
        self.assertEqual(gateway.state.last_command, "")

    def test_token_is_kept_across_restarts(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "token")
            first = g.api_token(path)
            self.assertGreater(len(first), 30)
            self.assertEqual(g.api_token(path), first)

    async def test_rejected_address_is_shown(self):
        gateway, port = await self.start(module_ip="192.0.2.1")
        reader, writer = await self.module(port)
        writer.write(connect())
        try:
            await asyncio.wait_for(reader.read(1), 3)
        except ConnectionError:
            pass
        self.assertEqual(gateway.state.snapshot()["rejected_ip"], "127.0.0.1")


class AlarmTests(unittest.TestCase):
    def test_active_cleared_and_history(self):
        state = g.State()
        state.ingest({"E12": "A", "W3": "B", "I19.1": "C", "clMsgId": 1})
        self.assertEqual(state.snapshot()["alarms"], {"E12": "A", "W3": "B"})
        self.assertEqual(len(state.alarm_history), 3)
        state.ingest({"E12": "A", "clMsgId": 2})
        self.assertEqual(len(state.alarm_history), 3)
        state.ingest({"E12": "P", "clMsgId": 3})
        self.assertEqual(state.snapshot()["alarms"], {"W3": "B"})
        self.assertEqual(len(state.alarm_history), 4)

    def test_information_repeated_at_every_answer_is_one_event(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "alarms.json")
            state = g.State(alarm_path=path)
            state.ingest({"I19.1": "C", "clMsgId": 1})
            written = os.stat(path).st_mtime_ns
            for number in range(2, 8):
                state.ingest({"I19.1": "C", "clMsgId": number})
            self.assertEqual(len(state.alarm_history), 1)
            self.assertEqual(os.stat(path).st_mtime_ns, written, "a repeat writes nothing to the disk")
            state.ingest({"I19.1": "D", "I20": "C", "clMsgId": 8})
            self.assertEqual([x["code"] for x in state.alarm_history], ["I19.1", "I19.1", "I20"])
            self.assertEqual(state.active_alarms, {})

    def test_the_same_information_much_later_is_a_new_event(self):
        state = g.State()
        state.ingest({"I19.1": "C", "clMsgId": 1})
        code, (value, moment) = next(iter(state._info_seen.items()))
        state._info_seen[code] = (value, moment - 601)
        state.ingest({"I19.1": "C", "clMsgId": 2})
        self.assertEqual(len(state.alarm_history), 2)

    def test_alarms_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "alarms.json")
            first = g.State(alarm_path=path)
            first.ingest({"E22": "A", "clMsgId": 1})
            again = g.State(alarm_path=path)
            self.assertEqual(again.active_alarms, {"E22": "A"})
            self.assertEqual(again.alarm_history[0]["code"], "E22")

    def test_broken_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "alarms.json")
            Path(path).write_text("nu e json")
            self.assertEqual(g.State(alarm_path=path).active_alarms, {})


class LiveUpdateTests(Base):
    async def call(self, gateway, path):
        server = await asyncio.start_server(lambda r, w: g.send_http_status(r, w, gateway), "127.0.0.1", 0)
        self.servers.append(server)
        reader, writer = await self.module(server.sockets[0].getsockname()[1])
        writer.write(f"GET {path} HTTP/1.1\r\n\r\n".encode())
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), 5)
        return json.loads(raw.split(b"\r\n\r\n", 1)[1])

    async def test_answer_comes_as_soon_as_new_data_arrives(self):
        gateway = g.Gateway(config(long_poll_seconds=4))
        start = time.monotonic()
        task = asyncio.create_task(self.call(gateway, "/status?since=0"))
        await asyncio.sleep(0.2)
        gateway.state.ingest({"B_Tk1": 60.5, "clMsgId": 1})
        data = await task
        self.assertEqual(data["values"]["B_Tk1"], 60.5)
        self.assertEqual(data["revision"], 1)
        self.assertLess(time.monotonic() - start, 2)

    async def test_answer_at_once_when_already_behind(self):
        gateway = g.Gateway(config(long_poll_seconds=4))
        gateway.state.ingest({"B_Tk1": 60.5, "clMsgId": 1})
        start = time.monotonic()
        self.assertEqual((await self.call(gateway, "/status?since=-1"))["revision"], 1)
        self.assertLess(time.monotonic() - start, 1)

    async def test_answer_after_the_timeout_without_data(self):
        gateway = g.Gateway(config(long_poll_seconds=0.4))
        start = time.monotonic()
        self.assertEqual((await self.call(gateway, "/status?since=0"))["revision"], 0)
        self.assertGreater(time.monotonic() - start, 0.35)

    async def test_counters_are_not_asked_at_every_refresh(self):
        gateway, port = await self.start(first_poll_delay_seconds=0, read_interval_seconds=1)
        reader, _ = await self.handshake(port)
        seen = []
        end = time.monotonic() + 3.6
        while time.monotonic() < end:
            with self.assertRaises(TimeoutError) if False else contextlib_null():
                message = await next_message(reader, 3)
                seen.extend(k for k in message if k in ("REFRESH", "RSTAT"))
        self.assertGreaterEqual(seen.count("REFRESH"), 3)
        self.assertEqual(seen.count("RSTAT"), 1)


class JournalModeTests(Base):
    async def test_normal_mode_keeps_only_new_keys_and_events(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "j.jsonl")
            gateway, port = await self.start(g.Journal(path))
            reader, writer = await self.handshake(port)
            writer.write(up({"B_Tak1_1": 60, "clMsgId": 100}) + up({"B_Tak1_1": 61, "clMsgId": 101}))
            await writer.drain()
            await asyncio.sleep(0.1)
            lines = [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines()]
            self.assertEqual([x["key"] for x in lines if x["e"] == "new_key"], ["B_Tak1_1"])
            self.assertFalse([x for x in lines if x["e"] in ("up", "down", "local_down")])
            writer.close()
            await asyncio.sleep(0.05)


if __name__ == "__main__":
    unittest.main()
