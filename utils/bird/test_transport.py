import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from utils.bird.protocol import HuntEvent
from utils.bird.transport import MqttListener


class TransportTests(unittest.TestCase):
    def listener(self, handler=None, **kwargs):
        client = Mock()
        client.subscribe.return_value = (0, 7)
        with patch("utils.bird.transport.mqtt.Client", return_value=client):
            listener = MqttListener(host="broker", port=443, username="user",
                                    password="test-password", handler=handler or Mock(), **kwargs)
        return listener, client

    def test_group_worker_subscribes_to_the_sonar_fate_ids(self):
        listener, client = self.listener(include_fates=True)
        listener._on_connect(client, None, {}, 0)
        filters = client.subscribe.call_args.args[0]
        self.assertEqual(len(filters), 36)
        self.assertIn(("h/+/+/+", 0), filters)
        self.assertIn(("f/+/+/1103", 0), filters)
        self.assertIn(("f/+/+/1922", 0), filters)
        self.assertNotIn(("f/+/+/+", 0), filters)
        listener._on_subscribe(client, None, 7, (0,) * len(filters))
        self.assertFalse(listener._failed)

    def test_rejected_subscription_exits_nonzero_and_drops_messages(self):
        for grant in ((128,), ()):
            with self.subTest(grant=grant):
                handler = Mock()
                listener, client = self.listener(handler)

                def receive():
                    listener._on_connect(client, None, {}, 0)
                    listener._on_subscribe(client, None, 7, grant)
                    listener._on_message(client, None, SimpleNamespace(
                        topic="h/101/1044/13150", payload=b'{"c":{"x":100,"y":200}}'))

                client.loop_forever.side_effect = receive
                with self.assertLogs("utils.bird.transport", level="ERROR"):
                    self.assertEqual(listener.run(), 1)
                handler.assert_not_called()
                client.disconnect.assert_called()

    def test_subscription_and_connection_errors_exit_nonzero(self):
        for connection_rc, subscribe_rc in ((5, 0), (0, 4)):
            with self.subTest(connection_rc=connection_rc, subscribe_rc=subscribe_rc):
                listener, client = self.listener()
                client.subscribe.return_value = (subscribe_rc, 7)
                client.loop_forever.side_effect = lambda: listener._on_connect(client, None, {}, connection_rc)
                with self.assertLogs("utils.bird.transport", level="ERROR"):
                    self.assertEqual(listener.run(), 1)

    def test_reconnect_resubscribes_and_delivers_numeric_events(self):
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
        self.assertCountEqual(events, [HuntEvent(101, world, 13150, 0, 100, 200)
                                       for world in (1044, 1042)])
        self.assertEqual(client.subscribe.call_args_list,
                         [unittest.mock.call("h/+/+/+"), unittest.mock.call("h/+/+/+")])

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
        with self.assertLogs("utils.bird.transport", level="WARNING"):
            self.assertEqual(listener.run(), 0)
        self.assertEqual(events, [HuntEvent(101, 1044, 13150, 0, 100, 200)])
