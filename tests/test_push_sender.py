import io
import json
import os
import unittest
from base64 import urlsafe_b64decode, urlsafe_b64encode
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPSConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import http_ece
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid

from backend import push_sender


TOKEN = 'Q' + 'abc-DEF_12' * 10
APPLE = 'https://web.push.apple.com/'
FCM = 'https://fcm.googleapis.com/'
MOZILLA = 'https://updates.push.services.mozilla.com/'
SUBJECT = 'mailto:push@example.org'


def encode(value: bytes) -> str:
    return urlsafe_b64encode(value).decode().rstrip('=')


def point(key: ec.EllipticCurvePrivateKey) -> str:
    return encode(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))


class PushSenderTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'private.pem'
        self.enterContext(patch.dict(os.environ, VAPID_PRIVATE_KEY_FILE=str(self.path), VAPID_SUBJECT=SUBJECT))
        self.signer = ec.generate_private_key(ec.SECP256R1())
        self.write_key(self.signer)
        os.environ['VAPID_PUBLIC_KEY'] = point(self.signer)
        self.browser = ec.generate_private_key(ec.SECP256R1())
        self.p256dh = point(self.browser)
        self.auth = encode(bytes(range(16)))
        # Exercise the real HTTP request/response handling, but never open a socket.
        self.socket = Mock()
        self.connect = self.enterContext(patch.object(HTTPSConnection, 'connect', autospec=True,
                                                       side_effect=lambda conn: setattr(conn, 'sock', self.socket)))

    def write_key(self, key):
        self.path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                serialization.NoEncryption()))

    def test_missing_or_invalid_configuration_disables_delivery(self):
        push_sender.check_worker_key()
        for value in ('', '!' * 87, encode(b'\x04' + bytes(64)), point(self.signer) + '=', self.p256dh):
            with self.subTest(value=value), patch.dict(os.environ, VAPID_PUBLIC_KEY=value):
                self.assertEqual(push_sender.public_key(), value if value == self.p256dh else None)
                with self.assertRaisesRegex(ValueError, 'VAPID_PUBLIC_KEY'):
                    push_sender.check_worker_key()
                self.assertEqual(push_sender.send_test(APPLE + TOKEN, self.p256dh, self.auth), 0)
        for subject in ('', 'https://example.org', 'mailto:bad', SUBJECT + '\r\nX: 1'):
            with self.subTest(subject=subject), patch.dict(os.environ, VAPID_SUBJECT=subject):
                self.assertEqual(push_sender.public_key(), point(self.signer))
                with self.assertRaisesRegex(ValueError, 'VAPID_SUBJECT'):
                    push_sender.check_worker_key()
                self.assertEqual(push_sender.send_test(APPLE + TOKEN, self.p256dh, self.auth), 0)
        self.write_key(ec.generate_private_key(ec.SECP384R1()))
        with self.assertRaises(ValueError):
            push_sender.check_worker_key()
        self.path.write_bytes(b'not a PEM')
        with self.assertRaises(ValueError):
            push_sender.check_worker_key()
        self.path.unlink()
        with patch.object(Path, 'read_bytes', side_effect=AssertionError):
            self.assertEqual(push_sender.public_key(), point(self.signer))
        self.assertEqual(push_sender.send_test(APPLE + TOKEN, self.p256dh, self.auth), 0)
        self.assertFalse(self.path.exists())
        self.connect.assert_not_called()

    def test_test_deadline_and_retry_after(self):
        with patch('time.time', return_value=1_800_000_000):
            self.assertEqual(push_sender.send_test(APPLE + TOKEN, self.p256dh, self.auth, deadline=1_800_000_000), 0)
            self.connect.assert_not_called()
            for header, seconds in [('23', 23), ('Fri, 15 Jan 2027 08:00:12 GMT', 12), ('bad', None)]:
                self.socket.makefile.return_value = io.BytesIO(
                    f'HTTP/1.1 429 Error\r\nRetry-After: {header}\r\n\r\n'.encode())
                status = push_sender.send_test(APPLE + TOKEN, self.p256dh, self.auth)
                self.assertEqual(status, 429)
                self.assertEqual(getattr(status, 'retry_after'), seconds)

    def test_provider_paths_and_size_limit(self):
        for prefix in (APPLE, FCM + 'fcm/send/browserID:', FCM + 'wp/', MOZILLA + 'wpush/v2/'):
            with self.subTest(prefix=prefix):
                self.assertTrue(push_sender.validate_subscription(prefix + TOKEN, self.p256dh, self.auth))
        self.assertTrue(push_sender.validate_subscription(APPLE.ljust(2048, 'a'), self.p256dh, self.auth))

    def test_noncanonical_and_cross_provider_targets_never_connect(self):
        for prefix in ('http://web.push.apple.com/', 'https://127.0.0.1/', 'https://[::1]/',
                       'https://web.push.apple.com@evil.example/', 'https://user@web.push.apple.com/',
                       'https://web.push.apple.com.evil.example/', 'https://web.push.apple.com./',
                       'https://web.push.apple.com:443/', 'https://web.push.apple.com:8080/',
                       'https://web.push.apple.com\\@evil.example/', 'https://web.push.apple.com\n/',
                       'https://wns2-test.notify.windows.com/', ' ' + APPLE, APPLE + '../', APPLE + '%2f',
                       APPLE + 'wp/', FCM, FCM + 'fcm/send/extra/', FCM + 'preprod/wp/', FCM + 'v1/projects/',
                       MOZILLA + 'wpush/v1/', MOZILLA + 'fcm/send/'):
            with self.subTest(prefix=prefix):
                self.assertFalse(push_sender.validate_subscription(prefix + TOKEN, self.p256dh, self.auth))
                self.assertEqual(push_sender.send_test(prefix + TOKEN, self.p256dh, self.auth), 0)
        for suffix in ('', 'short', 'a' * (2049 - len(APPLE)), TOKEN + '?', TOKEN + '#', TOKEN + '\r\n',
                       TOKEN + '/..', TOKEN + '%2F', TOKEN + 'é', TOKEN + '/other'):
            with self.subTest(suffix=suffix):
                self.assertEqual(push_sender.send_test(APPLE + suffix, self.p256dh, self.auth), 0)
        self.connect.assert_not_called()

    def test_keys_require_canonical_base64url_and_a_valid_curve_point(self):
        for p256dh, auth in ((self.p256dh + '=', self.auth), (encode(b'\x04' + bytes(64)), self.auth),
                            ('!' + self.p256dh[1:], self.auth), (self.p256dh, self.auth + '=='),
                            (self.p256dh, self.auth[:-1] + 'x'), (self.p256dh, encode(bytes(15))),
                            (self.p256dh, self.auth[:-1] + 'é')):
            with self.subTest(p256dh=p256dh, auth=auth):
                self.assertFalse(push_sender.validate_subscription(APPLE + TOKEN, p256dh, auth))
                self.assertEqual(push_sender.send_test(APPLE + TOKEN, p256dh, auth), 0)
        self.connect.assert_not_called()

    def test_signed_encrypted_test_only(self):
        self.socket.makefile.return_value = io.BytesIO(b'HTTP/1.1 201 Created\r\n\r\n')
        with patch('time.time', return_value=1_800_000_000.125):
            self.assertEqual(push_sender.send_test(FCM + 'wp/' + TOKEN, self.p256dh, self.auth), 201)
        connection, = self.connect.call_args.args
        self.assertEqual((connection.host, connection.port), ('fcm.googleapis.com', 443))
        self.assertTrue(0 < connection.timeout <= 10)
        raw = b''.join(call.args[0] for call in self.socket.sendall.call_args_list)
        head, body = raw.split(b'\r\n\r\n', 1)
        request, *lines = head.decode().split('\r\n')
        self.assertEqual(request, f'POST /wp/{TOKEN} HTTP/1.1')
        headers = dict(line.split(': ', 1) for line in lines)
        self.assertEqual(headers['Content-Encoding'], 'aes128gcm')
        self.assertEqual(headers['TTL'], '60')
        authorization = headers['Authorization']
        self.assertTrue(Vapid.verify(authorization))
        self.assertTrue(authorization.endswith(',k=' + point(self.signer)))
        claims = json.loads(urlsafe_b64decode(authorization.split('.')[1] + '=='))
        self.assertEqual(claims, {'aud': FCM.rstrip('/'), 'sub': SUBJECT, 'exp': 1_800_003_600})
        data = http_ece.decrypt(body, private_key=self.browser, auth_secret=bytes(range(16)))
        self.assertEqual(json.loads(data), {'type': 'hunt-test', 'expiresAt': 1_800_000_060_125})

    def test_hunt_expires_from_report_time_not_dispatch_time(self):
        now = 1_800_000_000
        report = dict(key='1044:叹息海:沉思之物:1', title='幻影群岛 · 沉思之物 已触发', body='叹息海 · 1 线')
        with patch('time.time', return_value=now + .5):
            for timestamp in (now - 60, now + 1):
                self.assertEqual(push_sender.send_hunt(APPLE + TOKEN, self.p256dh, self.auth,
                                                       killed=timestamp, **report), 0)
            self.connect.assert_not_called()
            self.socket.makefile.return_value = io.BytesIO(b'HTTP/1.1 201 Created\r\n\r\n')
            self.assertEqual(push_sender.send_hunt(APPLE + TOKEN, self.p256dh, self.auth,
                                                   killed=now - 38, **report), 201)
        head, body = b''.join(c.args[0] for c in self.socket.sendall.call_args_list).split(b'\r\n\r\n', 1)
        self.assertIn(b'\r\nTTL: 21', head)
        self.assertNotIn('沉思之物'.encode(), body)
        data = http_ece.decrypt(body, private_key=self.browser, auth_secret=bytes(range(16)))
        self.assertEqual(json.loads(data), {**report, 'type': 'hunt', 'killed': now - 38,
                                            'expiresAt': (now + 22) * 1000})

    def test_fate_expires_at_battle_end_or_original_deadline(self):
        now = 1_800_000_000
        report = dict(subscription='current', key='cffef5d8-2010-4a21-ac8d-87965c88c454', title='甲 · 2.0 贝希摩斯', body='受伤的魔兽——贝希摩斯')
        with patch('time.time', return_value=now + .5):
            for alerted, ends in ((now - 60, None), (now - 1, now), (now + 1, None)):
                self.assertEqual(push_sender.send_fate(APPLE + TOKEN, self.p256dh, self.auth, alerted=alerted,
                                                       ends_at=ends, **report), 0)
            self.connect.assert_not_called()
            self.socket.makefile.return_value = io.BytesIO(b'HTTP/1.1 201 Created\r\n\r\n')
            self.assertEqual(push_sender.send_fate(APPLE + TOKEN, self.p256dh, self.auth,
                                                   alerted=now - 1, ends_at=now + 5, **report), 201)
        head, body = b''.join(c.args[0] for c in self.socket.sendall.call_args_list).split(b'\r\n\r\n', 1)
        self.assertIn(b'\r\nTTL: 4', head)
        self.assertNotIn('贝希摩斯'.encode(), body)
        data = http_ece.decrypt(body, private_key=self.browser, auth_secret=bytes(range(16)))
        self.assertEqual(json.loads(data), {**report, 'type': 'fate', 'alerted': now - 1,
                                            'expiresAt': (now + 5) * 1000})

    def test_no_redirects_retries_or_sensitive_output(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output), self.assertNoLogs(level='DEBUG'):
            for status in (307, 308, 404, 410, 429, 500):
                with self.subTest(status=status):
                    self.connect.reset_mock()
                    self.socket.makefile.return_value = io.BytesIO(
                        f'HTTP/1.1 {status} Error\r\nLocation: https://localhost/{TOKEN}\r\n\r\n{self.auth}'.encode())
                    self.assertEqual(push_sender.send_test(APPLE + TOKEN, self.p256dh, self.auth), status)
                    self.connect.assert_called_once()
            self.connect.reset_mock()
            self.connect.side_effect = TimeoutError(APPLE + TOKEN + self.auth)
            self.assertEqual(push_sender.send_test(APPLE + TOKEN, self.p256dh, self.auth), 0)
            self.connect.assert_called_once()
        self.assertEqual(output.getvalue(), '')
