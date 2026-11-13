import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('monitor', Path(__file__).with_name('monitor.py'))
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


class MonitorTests(unittest.TestCase):
    def test_independent_channels_retry_only_failed_delivery(self):
        state, sent = {}, []
        def fail(_):
            raise RuntimeError('secret must not be logged')
        errors = monitor.deliver(['disk'], state, 100, {'tg': sent.append, 'mail': fail})
        self.assertEqual(errors, ['mail: RuntimeError'])
        self.assertEqual(len(sent), 1)
        monitor.deliver(['disk'], state, 101, {'tg': sent.append, 'mail': sent.append})
        self.assertEqual(len(sent), 2)
        monitor.deliver(['disk'], state, 102, {'tg': sent.append, 'mail': sent.append})
        self.assertEqual(len(sent), 2)

    def test_recovery_and_repeat(self):
        state, sent = {}, []
        channel = {'tg': sent.append}
        monitor.deliver([], state, 1, channel)
        self.assertEqual(sent, [])
        monitor.deliver(['disk'], state, 2, channel)
        monitor.deliver(['disk'], state, 3, channel)
        monitor.deliver(['disk'], state, monitor.REPEAT_SECONDS + 3, channel)
        monitor.deliver([], state, monitor.REPEAT_SECONDS + 4, channel)
        monitor.deliver([], state, monitor.REPEAT_SECONDS + 5, channel)
        self.assertEqual(len(sent), 3)
        self.assertIn('восстановлена', sent[-1])

    def test_test_alert_does_not_change_incident_state(self):
        state, sent = {}, []
        monitor.deliver(['disk'], state, 1, {'tg': sent.append})
        previous = state.copy()
        monitor.deliver([], state, 2, {'tg': sent.append}, test=True)
        self.assertEqual(state, previous)
        self.assertIn('[ТЕСТ]', sent[-1])

    def test_missing_metrics_fail_closed_and_archived_push_not_alerted(self):
        problems = monitor.snapshot_problems({})
        self.assertTrue(any('SQL-бэкап' in p for p in problems))
        self.assertTrue(any('Docker' in p for p in problems))
        healthy = {'disk_used_percent': 19, 'sql_backup_age_seconds': 1,
                   'system_export_age_seconds': 1, 'offsite_backup_age_seconds': 1,
                   's3_offsite_backup_age_seconds': 1,
                   'containers': {s: {'running': True, 'health': 'healthy', 'heartbeat': True}
                                  for s in ('db', 'web', 'scheduler', 'push-worker')},
                   'queues': {'notification_push': {'failed': 0, 'stale': 0}}}
        self.assertEqual(monitor.snapshot_problems(healthy), [])
        healthy['containers']['scheduler']['heartbeat'] = False
        self.assertTrue(any('scheduler' in p for p in monitor.snapshot_problems(healthy)))


if __name__ == '__main__':
    unittest.main()
