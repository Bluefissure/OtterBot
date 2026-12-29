import asyncio
import ssl
import threading
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

import paho.mqtt.client as mqtt
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from utils.hunt_relay.protocol import HuntEvent
from utils.hunt_relay.sonar import SonarListener
from utils.hunt_relay.transport import MqttListener


class TransportTests(unittest.TestCase):
    def listener(self, handler=None, **kwargs):
        client = Mock()
        client.connect.return_value = 0
        client.subscribe.return_value = (0, 7)
        with patch("utils.hunt_relay.transport.mqtt.Client", return_value=client):
            listener = MqttListener(host="broker", port=443, username="user",
                                    password="test-password", handler=handler or Mock(), **kwargs)
        return listener, client

    def test_backoff_spans_initial_outage_and_broker_unavailability_until_suback(self):
        listener, client = self.listener(recover=True)
        client.connect.side_effect = [OSError("private-host")] * 6 + [0, 0, 0]
        sessions = iter([3, 0, 0])

        def receive():
            rc = next(sessions)
            client.on_connect(client, None, {}, rc)
            if rc:
                return mqtt.MQTT_ERR_CONN_REFUSED
            client.on_subscribe(client, None, 7, (0,))
            return mqtt.MQTT_ERR_CONN_LOST if client.subscribe.call_count == 1 else 0

        client.loop_forever.side_effect = receive
        with patch.object(listener._stopped, "wait", return_value=False) as wait, \
                self.assertLogs("utils.hunt_relay.transport", "WARNING") as logs:
            self.assertEqual(listener.run(), 0)
        self.assertEqual(wait.call_args_list, [call(n) for n in (1, 2, 4, 8, 16, 30, 30, 1)])
        self.assertEqual(client.subscribe.call_count, 2)
        self.assertNotIn("private-host", str(logs.output))

    def test_recovery_stops_once_on_permanent_connection_or_subscription_rejection(self):
        for rc in (4, 5, 0):
            with self.subTest(rc=rc):
                listener, client = self.listener(recover=True)

                def reject():
                    client.on_connect(client, None, {}, rc)
                    if not rc:
                        client.on_subscribe(client, None, 7, (128,))
                    return mqtt.MQTT_ERR_CONN_REFUSED

                client.loop_forever.side_effect = reject
                with patch.object(listener._stopped, "wait", side_effect=AssertionError), \
                        self.assertLogs("utils.hunt_relay.transport", "ERROR") as logs:
                    self.assertEqual(listener.run(), 1)
                self.assertEqual(len(logs.output), 1)
                client.connect.assert_called_once()

    def test_invalid_certificate_stops_without_logging_connection_details(self):
        listener, client = self.listener(recover=True)
        client.connect.side_effect = ssl.SSLCertVerificationError("private-url")
        with patch.object(listener._stopped, "wait", side_effect=AssertionError), \
                self.assertLogs("utils.hunt_relay.transport", "ERROR") as logs:
            self.assertEqual(listener.run(), 1)
        self.assertNotIn("private-url", str(logs.output))
        client.connect.assert_called_once()

    def test_upgrade_failure_after_connection_loss_resubscribes_and_receives(self):
        events = []
        listener, client = self.listener(handler=events.append, recover=True)
        upgrade_error = mqtt.WebsocketConnectionError("private-url")
        client.connect.side_effect = [upgrade_error, 0, upgrade_error, upgrade_error, 0]

        def receive():
            client.on_connect(client, None, {}, 0)
            client.on_subscribe(client, None, 7, (0,))
            if client.subscribe.call_count == 1:
                return mqtt.MQTT_ERR_CONN_LOST
            client.on_message(client, None, SimpleNamespace(
                topic="h/101/1044/13150", payload=b'{"c":{"x":100,"y":200}}'))
            return mqtt.MQTT_ERR_SUCCESS

        client.loop_forever.side_effect = receive
        with patch.object(listener._stopped, "wait", return_value=False) as wait, \
                self.assertLogs("utils.hunt_relay.transport", "WARNING") as logs:
            self.assertEqual(listener.run(), 0)
        self.assertEqual(wait.call_args_list, [call(1), call(1), call(2), call(4)])
        self.assertEqual(client.subscribe.call_args_list, [call("h/+/+/+")] * 2)
        self.assertEqual([event.target_id for event in events], [13150])
        self.assertNotIn("private-url", str(logs.output))

    def test_stop_during_backoff_prevents_second_connection(self):
        listener, client = self.listener(recover=True)
        client.connect.side_effect = TimeoutError()
        with self.assertLogs("utils.hunt_relay.transport", "WARNING"):
            self.assertEqual(listener.run(duration=0.05), 0)
        client.connect.assert_called_once()

    def test_legacy_initial_failure_still_propagates(self):
        listener, client = self.listener()
        client.connect.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            listener.run()
        client.connect.assert_called_once()

    def test_recovering_listener_never_logs_untrusted_topic_or_handler_error(self):
        listener, _ = self.listener(recover=True, handler=Mock(side_effect=RuntimeError("private-sql")))
        with self.assertLogs("utils.hunt_relay.transport", "WARNING") as logs:
            listener._handle("h/private-topic/1044/13150", b"private-payload")
            listener._handle("h/101/1044/13150", b'{"c":{"x":100,"y":200}}')
        self.assertEqual(len(logs.output), 2)
        self.assertNotIn("private-", str(logs.output))
        self.assertNotIn("Traceback", str(logs.output))

    def test_group_worker_subscribes_and_delivers_a_special_fate(self):
        events = []
        listener, client = self.listener(events.append, include_fates=True)

        def receive():
            listener._on_connect(client, None, {}, 0)
            filters = client.subscribe.call_args.args[0]
            self.assertEqual(len(filters), 36)
            self.assertIn(("h/+/+/+", 0), filters)
            self.assertIn(("f/+/+/1103", 0), filters)
            self.assertIn(("f/+/+/1922", 0), filters)
            self.assertNotIn(("f/+/+/+", 0), filters)
            listener._on_subscribe(client, None, 7, (0,) * len(filters))
            listener._on_message(client, None, SimpleNamespace(
                topic="f/101/1044/1103", payload=b'{"hp":100,"m":814}'))

        client.loop_forever.side_effect = receive
        self.assertEqual(listener.run(), 0)
        self.assertEqual(events, [HuntEvent(1044, 1103, 0, None, None, kind="fate",
                                           datacenter_id=101, zone_id=814)])

    def test_rejected_subscription_exits_nonzero_and_drops_messages(self):
        for include_fates, grant in ((False, (128,)), (False, ()),
                                     (True, (0,)), (True, (0,) * 35 + (128,))):
            with self.subTest(include_fates=include_fates, grant=grant):
                handler = Mock()
                listener, client = self.listener(handler, include_fates=include_fates)

                def receive():
                    listener._on_connect(client, None, {}, 0)
                    listener._on_subscribe(client, None, 7, grant)
                    listener._on_message(client, None, SimpleNamespace(
                        topic="h/101/1044/13150", payload=b'{"c":{"x":100,"y":200}}'))

                client.loop_forever.side_effect = receive
                with self.assertLogs("utils.hunt_relay.transport", level="ERROR"):
                    self.assertEqual(listener.run(), 1)
                handler.assert_not_called()
                client.disconnect.assert_called()

    def test_subscription_and_connection_errors_exit_nonzero(self):
        for connection_rc, subscribe_rc in ((5, 0), (0, 4)):
            with self.subTest(connection_rc=connection_rc, subscribe_rc=subscribe_rc):
                listener, client = self.listener()
                client.subscribe.return_value = (subscribe_rc, 7)
                client.loop_forever.side_effect = lambda: listener._on_connect(client, None, {}, connection_rc)
                with self.assertLogs("utils.hunt_relay.transport", level="ERROR"):
                    self.assertEqual(listener.run(), 1)

    def test_guild_only_worker_resubscribes_to_hunts_and_delivers_numeric_events(self):
        events = []
        listener, client = self.listener(events.append)

        def receive():
            for world in (1044, 1042):
                listener._on_connect(client, None, {}, 0)
                listener._on_subscribe(client, None, 7, (0,))
                listener._on_message(client, None, SimpleNamespace(
                    topic=f"h/101/{world}/13150", payload=b'{"c":{"x":100,"y":200}}'))

        client.loop_forever.side_effect = receive
        self.assertEqual(listener.run(), 0)
        self.assertCountEqual(events, [HuntEvent(world, 13150, 0, 1, 2, datacenter_id=101)
                                       for world in (1044, 1042)])
        self.assertEqual(client.subscribe.call_args_list,
                         [call("h/+/+/+"), call("h/+/+/+")])

    def test_bounded_run_disconnects_without_waiting_for_message(self):
        listener, client = self.listener()
        disconnected = threading.Event()
        client.disconnect.side_effect = disconnected.set
        client.loop_forever.side_effect = lambda: self.assertTrue(disconnected.wait(1))
        self.assertEqual(listener.run(duration=0.01), 0)
        self.assertTrue(disconnected.is_set())

    def test_malformed_event_does_not_hide_subsequent_valid_event(self):
        events = []
        listener, client = self.listener(events.append)

        def receive():
            listener._on_message(client, None, SimpleNamespace(topic="h/101/1044/13150", payload=b"bad"))
            listener._on_message(client, None, SimpleNamespace(
                topic="h/101/1044/13150", payload=b'{"c":{"x":100,"y":200}}'))

        client.loop_forever.side_effect = receive
        with self.assertLogs("utils.hunt_relay.transport", level="WARNING"):
            self.assertEqual(listener.run(), 0)
        self.assertEqual(events, [HuntEvent(1044, 13150, 0, 1, 2, datacenter_id=101)])


class SonarTransportTests(unittest.TestCase):
    def test_reconnect_skips_malformed_frame_and_handles_fate_off_loop(self):
        events = []
        handler_threads = []
        connections = 0
        closed = threading.Event()

        def handle(event):
            events.append(event)
            handler_threads.append(threading.get_ident())
            listener.stop()

        async def frames():
            yield '{"Type":"Hunt","WorldId":1044,"Id":8895,"Coords":null}'
            yield ('{"Type":"Fate","WorldId":1044,"Id":1432,"InstanceId":2,'
                   '"Coords":{"X":-250,"Y":600},"ZoneId":814}')

        @asynccontextmanager
        async def connect(*args, **kwargs):
            nonlocal connections
            connections += 1
            if connections == 1:
                raise OSError("offline")
            try:
                yield frames()
            finally:
                closed.set()

        listener = SonarListener("wss://sonar.example", handle)
        with patch("utils.hunt_relay.sonar.websockets.connect", connect), patch(
                "utils.hunt_relay.sonar.asyncio.sleep", new_callable=AsyncMock):
            with self.assertLogs("utils.hunt_relay.sonar", level="WARNING") as logs:
                self.assertEqual(listener.run(duration=1), 0)
        self.assertGreaterEqual(connections, 2)
        self.assertTrue(any("Skipping malformed Sonar message" in log for log in logs.output))
        self.assertEqual(events, [HuntEvent(1044, 1432, 2, 16.5, 33.5, source="sonar",
                                            kind="fate", zone_id=814)])
        self.assertNotIn(threading.get_ident(), handler_threads)
        self.assertTrue(closed.is_set())

    def test_retries_transient_http_status_but_rejects_auth_failure(self):
        for status, attempts, exit_code in ((429, 2, 0), (503, 2, 0), (403, 1, 1)):
            with self.subTest(status=status):
                connections = 0
                handler = Mock()
                listener = SonarListener("wss://sonar.example", handler)

                @asynccontextmanager
                async def connect(*args, **kwargs):
                    nonlocal connections
                    connections += 1
                    if connections == 1:
                        raise InvalidStatus(Response(status, "Rejected", Headers()))
                    listener.stop()
                    yield AsyncMock()

                with patch("utils.hunt_relay.sonar.websockets.connect", connect), patch(
                        "utils.hunt_relay.sonar.asyncio.sleep", new_callable=AsyncMock):
                    with self.assertLogs("utils.hunt_relay.sonar", level="WARNING"):
                        self.assertEqual(listener.run(duration=1), exit_code)
                self.assertEqual(connections, attempts)
                handler.assert_not_called()

    def test_deadline_closes_idle_socket_without_waiting_for_a_frame(self):
        closed = threading.Event()

        async def frames():
            try:
                yield await asyncio.wait_for(asyncio.Future(), 0.5)
            except asyncio.TimeoutError:
                self.fail("Listener deadline did not interrupt the receive")

        @asynccontextmanager
        async def connect(*args, **kwargs):
            try:
                yield frames()
            finally:
                closed.set()

        handler = Mock()
        listener = SonarListener("wss://sonar.example", handler)
        with patch("utils.hunt_relay.sonar.websockets.connect", connect):
            self.assertEqual(listener.run(duration=0.02), 0)
        self.assertTrue(closed.is_set())
        handler.assert_not_called()
