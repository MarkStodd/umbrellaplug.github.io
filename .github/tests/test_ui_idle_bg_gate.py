# -*- coding: utf-8 -*-
import os
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ADDON_ROOT = os.path.abspath(os.path.join(TESTS_DIR, '..', '..', 'addons', 'plugin.video.umbrella'))
for p in (TESTS_DIR, ADDON_ROOT):
	if p not in sys.path:
		sys.path.insert(0, p)

import kodi_stubs  # noqa: E402, F401


class _FakeWindow:
	def __init__(self):
		self.props = {}

	def getProperty(self, key):
		return self.props.get(key, '')

	def setProperty(self, key, val):
		self.props[key] = str(val)

	def clearProperty(self, key):
		self.props.pop(key, None)


class TestUiIdleGate(unittest.TestCase):
	def test_is_ui_busy_or_settling_checks_nav_and_idle_time(self):
		from resources.lib.modules import control

		fake_home = _FakeWindow()
		fake_player_win = _FakeWindow()
		fake_player = MagicMock()
		fake_player.isPlaying.return_value = False

		with patch.object(control, 'homeWindow', fake_home), \
			patch.object(control, 'playerWindow', fake_player_win), \
			patch.object(control, 'player', fake_player), \
			patch.object(control, 'condVisibility', return_value=False), \
			patch.object(control.xbmc, 'getGlobalIdleTime', return_value=15):
			busy, reason = control.is_ui_busy_or_settling()
			self.assertFalse(busy)
			self.assertEqual(reason, '')

			fake_home.setProperty('umbrella.ui_nav_at', str(time.time() - 2))
			busy, reason = control.is_ui_busy_or_settling()
			self.assertTrue(busy)
			self.assertEqual(reason, 'recent_nav')
			fake_home.clearProperty('umbrella.ui_nav_at')

		with patch.object(control, 'homeWindow', fake_home), \
			patch.object(control, 'playerWindow', fake_player_win), \
			patch.object(control, 'player', fake_player), \
			patch.object(control, 'condVisibility', return_value=False), \
			patch.object(control.xbmc, 'getGlobalIdleTime', return_value=3):
			busy, reason = control.is_ui_busy_or_settling()
			self.assertTrue(busy)
			self.assertIn('user_active_idle=3s', reason)

	def test_acquire_bg_gate_playback_fast_path_and_rate_limit(self):
		from resources.lib.modules import control

		fake_home = _FakeWindow()
		fake_monitor = MagicMock()
		fake_monitor.abortRequested.return_value = False
		fake_monitor.waitForAbort.return_value = False

		# playback_active fast-path: returns False immediately without polling or logging
		with patch.object(control, 'homeWindow', fake_home), \
			patch.object(control, 'monitor', fake_monitor), \
			patch.object(control, 'is_ui_busy_or_settling', return_value=(True, 'playback_active')), \
			patch.object(control, 'log') as mock_log:
			self.assertFalse(control.acquire_bg_gate('WorkerFast', max_wait=20, poll_sec=2))
			fake_monitor.waitForAbort.assert_not_called()
			mock_log.assert_not_called()

		# Rate-limited fail-gate logging (120s per (owner, reason))
		control._bg_gate_last_log.clear()
		with patch.object(control, 'homeWindow', fake_home), \
			patch.object(control, 'monitor', fake_monitor), \
			patch.object(control, 'is_ui_busy_or_settling', return_value=(True, 'recent_nav')), \
			patch.object(control, 'log') as mock_log:
			self.assertFalse(control.acquire_bg_gate('WorkerRate', max_wait=0, poll_sec=0))
			self.assertFalse(control.acquire_bg_gate('WorkerRate', max_wait=0, poll_sec=0))
			self.assertEqual(mock_log.call_count, 1)
			self.assertIn('[bg-gate] WorkerRate deferred', mock_log.call_args[0][0])

		# Normal acquire & release
		with patch.object(control, 'homeWindow', fake_home), \
			patch.object(control, 'monitor', fake_monitor), \
			patch.object(control, 'is_ui_busy_or_settling', return_value=(False, '')):
			self.assertTrue(control.acquire_bg_gate('WorkerA', max_wait=1))
			self.assertTrue(fake_home.getProperty('umbrella.bg_gate.lease').startswith('WorkerA:'))
			control.release_bg_gate('WorkerA')
			self.assertEqual(fake_home.getProperty('umbrella.bg_gate.lease'), '')

	def test_trigger_widget_refresh_force_and_arctic_zephyr_mod(self):
		from resources.lib.modules import control

		fake_home = _FakeWindow()
		# force=True still defers during playback_active
		with patch.object(control, 'homeWindow', fake_home), \
			patch.object(control, 'is_ui_busy_or_settling', return_value=(True, 'playback_active')), \
			patch.object(control, 'execute') as mock_exec:
			control.trigger_widget_refresh(update_library=True, force=True)
			mock_exec.assert_not_called()
			self.assertEqual(fake_home.getProperty('umbrella.widget_refresh_pending'), 'true')

		# force=True bypasses post_playback_settle
		fake_home.clearProperty('umbrella.widget_refresh_pending')
		fake_home.clearProperty('umbrella.widget_refresh_at')
		fake_home.clearProperty('umbrella.widget_library_refresh_at')
		with patch.object(control, 'homeWindow', fake_home), \
			patch.object(control, 'is_ui_busy_or_settling', return_value=(True, 'post_playback_settle')), \
			patch.object(control.xbmc, 'getSkinDir', return_value='skin.arctic.zephyr.mod'), \
			patch.object(control, 'execute') as mock_exec:
			control.trigger_widget_refresh(update_library=True, force=True)
			mock_exec.assert_called_once()

		# Non-forced background sync skips UpdateLibrary on skin.arctic.zephyr.mod
		fake_home.clearProperty('umbrella.widget_refresh_at')
		with patch.object(control, 'homeWindow', fake_home), \
			patch.object(control, 'is_ui_busy_or_settling', return_value=(False, '')), \
			patch.object(control.xbmc, 'getSkinDir', return_value='skin.arctic.zephyr.mod'), \
			patch.object(control, 'execute') as mock_exec:
			control.trigger_widget_refresh(update_library=True, force=False)
			mock_exec.assert_not_called()
			self.assertNotEqual(fake_home.getProperty('widgetreload'), '')

	def test_sync_services_acquires_bg_gate(self):
		from resources.lib.modules import tools

		fake_home = _FakeWindow()
		fake_player_win = _FakeWindow()
		tick = {'n': 0}

		class _FakeMonitor:
			def abortRequested(self):
				return tick['n'] >= 2

			def waitForAbort(self, sec):
				tick['n'] += 1
				return tick['n'] >= 2

		fake_trakt = MagicMock()
		fake_trakt.getTraktCredentialsInfo.return_value = True
		fake_trakt.getTraktAsJson.return_value = {'all': '2026-01-01T00:00:00.000Z'}

		with patch.object(tools.control, 'homeWindow', fake_home), \
			patch.object(tools.control, 'playerWindow', fake_player_win), \
			patch.object(tools.control, 'player', MagicMock(isPlaying=MagicMock(return_value=False))), \
			patch.object(tools.control, 'monitor', _FakeMonitor()), \
			patch.object(tools.control, 'condVisibility', side_effect=lambda c: c == 'System.InternetState'), \
			patch.object(tools.control, 'acquire_bg_gate', return_value=True) as mock_acq, \
			patch.object(tools.control, 'release_bg_gate') as mock_rel, \
			patch.object(tools, 'getSetting', return_value='5'), \
			patch.object(tools, 'trakt', fake_trakt), \
			patch.object(tools, 'simkl', MagicMock(getSimKLCredentialsInfo=MagicMock(return_value=False))), \
			patch.object(tools, 'mdblist', MagicMock(getMDBListCredentialsInfo=MagicMock(return_value=False))), \
			patch.object(tools, 'customtrakt', MagicMock(getCustomCredentialsInfo=MagicMock(return_value=False))), \
			patch.object(tools, 'floppy', MagicMock(getFloppyCredentialsInfo=MagicMock(return_value=False))), \
			patch.object(tools, 'scrob', MagicMock(getScrobCredentialsInfo=MagicMock(return_value=False))), \
			patch.object(tools, 'punchplay', MagicMock(getPunchPlayCredentialsInfo=MagicMock(return_value=False))), \
			patch.object(tools.traktsync, 'last_sync', return_value=9999999999), \
			patch.object(tools.cleandate, 'iso_2_utc', return_value=100), \
			patch.object(tools.time, 'monotonic', side_effect=[1000.0, 1400.0, 1405.0, 1410.0, 1415.0]):
			tools.services_syncs()

		mock_acq.assert_called_once_with('SyncServices', max_wait=15, settle_sec=30, idle_sec=10)
		mock_rel.assert_called_once_with('SyncServices')


if __name__ == '__main__':
	unittest.main()
