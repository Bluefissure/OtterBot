"""TLS/WebSocket MQTT ingestion with explicit subscription acknowledgement."""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import paho.mqtt.client as mqtt

from .protocol import HUNT_TOPIC, parse_message
from .special_fates import FATE_TOPICS

LOGGER = logging.getLogger(__name__)


class MqttListener:
    def __init__(self, *, host, port, username, password, handler,
                 websocket_path="/mqtt", workers=16, include_fates=False, client_id="", live_only=False):
        self.host = host
        self.port = port
        self.handler = handler
        self.workers = workers
        self.live_only = live_only
        self.topics = ((HUNT_TOPIC, 0),) + (FATE_TOPICS if include_fates else ())
        self.client = mqtt.Client(client_id=client_id, transport="websockets")
        self.client.username_pw_set(username, password)
        self.client.tls_set()
        self.client.ws_set_options(path=websocket_path)
        self.client.on_connect = self._on_connect
        self.client.on_subscribe = self._on_subscribe
        self.client.on_message = self._on_message
        self.client.connect_timeout = 10
        self._stopped = threading.Event()
        self._failed = False
        self._pool = None
        self._subscription_mid = None

    def _fail(self, message, *args):
        LOGGER.error(message, *args)
        self._failed = True
        self.stop()

    def _on_connect(self, client, userdata, flags, rc):
        if rc != 0:
            self._fail("MQTT connection rejected: rc=%s", rc)
            return
        if self._stopped.is_set():
            client.disconnect()
            return
        subscription = list(self.topics) if len(self.topics) > 1 else HUNT_TOPIC
        result, self._subscription_mid = client.subscribe(subscription)
        if result != mqtt.MQTT_ERR_SUCCESS:
            self._fail("MQTT subscribe failed: filters=%s rc=%s", subscription, result)

    def _on_subscribe(self, client, userdata, mid, granted_qos):
        if mid != self._subscription_mid:
            return
        if len(granted_qos) != len(self.topics) or any(qos not in (0, 1, 2) for qos in granted_qos):
            self._fail("MQTT subscription rejected: filters=%s SUBACK=%s",
                       self.topics, granted_qos)
            return
        LOGGER.info("MQTT subscription confirmed: %s filters", len(self.topics))

    def _on_message(self, client, userdata, message):
        if self.live_only and message.retain:
            return
        if not self._stopped.is_set() and self._pool is not None:
            self._pool.submit(self._handle, message.topic, message.payload)

    def _handle(self, topic, payload):
        try:
            event = parse_message(topic, payload)
        except ValueError as exc:
            LOGGER.warning("Skipping malformed hunt: topic=%s reason=%s", topic, exc)
            return
        if event is None:
            return
        try:
            self.handler(event)
        except Exception:
            LOGGER.exception("Hunt processing failed: topic=%s", topic)

    def stop(self):
        self._stopped.set()
        self.client.disconnect()

    def run(self, duration=None):
        if self._stopped.is_set():
            return int(self._failed)
        timer = None
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            self._pool = pool
            try:
                if duration is not None:
                    timer = threading.Timer(duration, self.stop)
                    timer.daemon = True
                    timer.start()
                self.client.connect(self.host, self.port, 60)
                if not self._stopped.is_set():
                    self.client.loop_forever()
            finally:
                if timer is not None:
                    timer.cancel()
                self.stop()
        self._pool = None
        return int(self._failed)
