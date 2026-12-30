import os
import signal
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from backend import background as bg


_DB = 'POSTGRES_USER=relay\nPOSTGRES_PASSWORD="literal-${POSTGRES_USER}"\nPOSTGRES_DB=hunts\n'
_QQ = 'QQ_APP_ID=123\nQQ_APP_SECRET=synthetic\nOTTERBOT_GROUP_UNION_ISSUER=issuer\n'


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(bg, '_ROLE_DIR', self.directory))
        self.enterContext(patch.dict(os.environ, clear=True))
        self.enterContext(patch.object(sys, 'argv', []))
        self.enterContext(patch.object(os, 'geteuid', return_value=1234))
        self.enterContext(patch.object(os, 'getegid', return_value=2345))
        self.enterContext(patch.object(os, 'getgroups', return_value=[]))
        self.info = Mock(st_uid=1234, st_gid=2345, st_mode=stat.S_IFREG | 0o400)
        self.enterContext(patch.object(os, 'fstat', return_value=self.info))

    def test_fixed_commands_and_only_role_scoped_values(self):
        for role, command, extra in (
            ('bird', 'backend.relay receive bird --config /run/bird/config.json --enqueue', ''),
            ('sonar', 'backend.relay receive sonar --enqueue', ''),
            ('publisher', 'backend.relay publish', 'AMQP_URL=amqp://synthetic\n'),
            ('group-worker', 'backend.group_registry listen', _QQ),
            ('hunt-retention', 'backend.hunt_retention', 'POSTGRES_PORT=5555\n'),
        ):
            with self.subTest(role=role), patch.dict(os.environ, clear=True), patch.object(bg.runpy, 'run_module') as run:
                (self.directory / f'{role}.env').write_text(_DB + extra)
                self.assertEqual(bg._child(role), 0)
                self.assertEqual(sys.argv, command.split())
                run.assert_called_once_with(sys.argv[0], run_name='__main__', alter_sys=True)
                expected = {key: value for key, _, value in map(lambda s: s.partition('='), extra.splitlines())}
                if role == 'bird':
                    expected['BIRD_HUNTS_ONLY'] = '1'
                elif role == 'group-worker':
                    expected['OTTERBOT_GROUP_SOCKET'] = '/run/ob-group-registry/events.sock'
                self.assertEqual(dict(os.environ), dict(
                    POSTGRES_USER='relay', POSTGRES_PASSWORD='literal-${POSTGRES_USER}',
                    POSTGRES_DB='hunts', POSTGRES_HOST='db', **expected))

    def test_database_switch_overrides_only_the_role_database(self):
        (self.directory / 'sonar.env').write_text(_DB)
        for database in ('otterbot', 'stage'):
            with self.subTest(database=database), patch.dict(os.environ, OTTER_DB_NAME=database, clear=True):
                bg._load_environment('sonar')
                self.assertEqual(os.environ['POSTGRES_DB'], database)
                self.assertEqual(os.environ['POSTGRES_USER'], 'relay')
                self.assertNotIn('OTTER_DB_NAME', os.environ)

    def test_separate_group_credentials_do_not_override_db_or_leak_to_bird(self):
        (self.directory / 'group-worker.env').write_text(_DB)
        qq = self.directory / 'group-qq.env'
        qq.write_text(_QQ)
        with patch.dict(os.environ, clear=True):
            bg._load_environment('group-worker')
            self.assertEqual(os.environ['QQ_APP_ID'], '123')
            self.assertEqual(os.environ['POSTGRES_USER'], 'relay')
        (self.directory / 'bird.env').write_text(_DB)
        bg._load_environment('bird')
        self.assertNotIn('QQ_APP_SECRET', os.environ)
        qq.write_text(_QQ + 'POSTGRES_USER=other\n')
        with self.assertRaises(ValueError):
            bg._load_environment('group-worker')

    def test_rejects_missing_cross_role_and_override_keys_without_logging_values(self):
        for role, extra in (
            ('publisher', ''), ('group-worker', 'AMQP_URL=synthetic'), ('bird', _QQ),
            ('sonar', 'SONAR_API=synthetic'), ('hunt-retention', 'POSTGRES_HOST=synthetic'),
            ('group-worker', _QQ + 'QQ_APP_SECRET='), ('bird', 'PYTHONPATH=synthetic'),
        ):
            with self.subTest(role=role, extra=extra), redirect_stderr(StringIO()) as errors, \
                    patch.object(bg.runpy, 'run_module') as run:
                (self.directory / f'{role}.env').write_text(_DB + extra)
                self.assertEqual(bg._child(role), 1)
                run.assert_not_called()
                self.assertNotIn('synthetic', errors.getvalue())

    def test_private_regular_file_and_unprivileged_user_required(self):
        path = self.directory / 'sonar.env'
        path.write_text(_DB)
        for attr, value in (('st_uid', 0), ('st_gid', 0), ('st_mode', stat.S_IFREG | 0o640),
                            ('st_mode', stat.S_IFIFO | 0o600)):
            with self.subTest(attr=attr), patch.object(self.info, attr, value), self.assertRaises(PermissionError):
                bg._load_environment('sonar')
        for method, identity in (('geteuid', 0), ('getegid', 0), ('getgroups', [123])):
            with patch.object(os, method, return_value=identity), self.assertRaises(PermissionError):
                bg._load_environment('sonar')
        (self.directory / 'bird.env').symlink_to(path)
        with self.assertRaises(OSError):
            bg._load_environment('bird')

    def test_does_not_expose_uncaught_module_errors(self):
        self.info.st_mode = stat.S_IFREG | 0o600
        (self.directory / 'publisher.env').write_text(_DB + 'AMQP_URL=amqp://synthetic\n')
        with patch.object(bg.runpy, 'run_module', side_effect=ValueError('amqp://synthetic')), \
                redirect_stderr(StringIO()) as errors:
            self.assertEqual(bg._child('publisher'), 1)
            self.assertNotIn('synthetic', errors.getvalue())


class SupervisorTests(unittest.TestCase):
    def test_unsafe_bird_config_stops_every_role_before_launch(self):
        private = Mock(st_uid=65534, st_gid=65534, st_mode=stat.S_IFREG | 0o400)
        for uid, gid, mode in ((0, 65534, 0o400), (65534, 0, 0o400), (65534, 65534, 0o644)):
            config = Mock(st_uid=uid, st_gid=gid, st_mode=stat.S_IFREG | mode)
            with self.subTest(uid=uid, gid=gid, mode=mode), patch.dict(os.environ, clear=True), \
                    patch.object(Path, 'lstat', side_effect=[private, config]), \
                    patch.object(subprocess, 'Popen') as launch, self.assertRaises(PermissionError):
                bg._supervise()
            launch.assert_not_called()

    def test_isolated_launch_health_and_signal_shutdown(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig=sig), patch.object(bg, '_preflight') as preflight, \
                    patch.dict(os.environ, GROUP_UID='1420', GROUP_GID='1421', AMQP_URL='synthetic', OTTER_DB_NAME='otterbot'), \
                    patch.object(subprocess, 'Popen', side_effect=lambda *a, **kw: Mock()) as launch, \
                    patch.object(bg.signal, 'signal') as register, patch.object(bg.socket, 'socket') as sock:
                def stop():
                    handlers = {call.args[0]: call.args[1] for call in register.call_args_list}
                    handlers[sig](sig, None)
                    raise TimeoutError

                sock.return_value.__enter__.return_value.accept.side_effect = stop
                self.assertEqual(bg._supervise(), 0)
                identities = {}
                for call in launch.call_args_list:
                    argv, options = call.args[0], call.kwargs
                    self.assertEqual(argv[:-1], [sys.executable, '-m', 'backend.background', 'child'])
                    self.assertNotIn('synthetic', str(options))
                    self.assertEqual(options['env']['OTTER_DB_NAME'], 'otterbot')
                    self.assertEqual(options['extra_groups'], [])
                    identities[argv[-1]] = options['user'], options['group']
                self.assertEqual(identities, {
                    'bird': (65534, 65534), 'sonar': (61543, 61543), 'publisher': (61544, 61544),
                    'hunt-retention': (61545, 61545), 'group-worker': (1420, 1421),
                })
                children = preflight.call_args.args[0]
                for child in children:
                    child.process.wait.assert_called_once()
                    child.process.poll.return_value = None
                start = max(c.started for c in children)
                self.assertFalse(bg._healthy(children, start + 1))
                self.assertTrue(bg._healthy(children, start + 2))
                children[0].process.poll.return_value = 1
                self.assertFalse(bg._healthy(children, start + 3))
                children[0].process = None
                self.assertFalse(bg._healthy(children, start + 3))

        with patch.dict(os.environ, clear=True):
            self.assertEqual((bg._group_id('GROUP_UID'), bg._group_id('GROUP_GID')), (61542, 61542))

    def test_no_privileged_or_overlapping_group_identity(self):
        for key in ('GROUP_UID', 'GROUP_GID'):
            for value in ('0', '-1', '65534', '61543', '61544', '61545', '4294967295', 'abc'):
                with self.subTest(key=key, value=value), patch.dict(os.environ, {key: value}), \
                        self.assertRaises(ValueError):
                    bg._group_id(key)

    def test_receivers_stay_down_even_on_clean_exit(self):
        for name, code in (('bird', 1), ('sonar', 0)):
            with patch.object(subprocess, 'Popen') as launch, redirect_stderr(StringIO()):
                launch.return_value.poll.return_value = code
                child = bg.Child(name, 1234, 1234)
                child.maintain(0)
                child.maintain(1)
                child.maintain(86400)
                self.assertIsNone(child.process)
                launch.assert_called_once()

    def test_restart_backoff_is_bounded_and_resets_after_stable_run(self):
        with patch.object(subprocess, 'Popen') as launch, redirect_stderr(StringIO()):
            launch.side_effect = OSError('synthetic')
            child = bg.Child('publisher', 61544, 61544)
            for n, now in enumerate((0, 1, 3, 7, 15, 31, 63, 123), 1):
                child.maintain(now - 0.1)
                self.assertEqual(launch.call_count, n - 1)
                child.maintain(now)
                self.assertEqual(launch.call_count, n)
            launch.side_effect = None
            launch.return_value.poll.return_value = 1
            child.maintain(183)
            child.maintain(250)
            self.assertIsNone(child.process)
            child.maintain(251)
            self.assertIsNotNone(child.process)

    def test_shutdown_signals_everyone_then_kills_and_reaps_straggler(self):
        group, other = Mock(), Mock()
        group.wait.side_effect = [subprocess.TimeoutExpired('group-worker', 45), -9]
        bg._shutdown([bg.Child('group-worker', 1234, 2345, group), bg.Child('bird', 65534, 65534, other)])
        group.send_signal.assert_called_once_with(signal.SIGINT)
        other.send_signal.assert_called_once_with(signal.SIGTERM)
        group.kill.assert_called_once()
        self.assertEqual(group.wait.call_count, 2)
        other.kill.assert_not_called()
        other.wait.assert_called_once()
