# -*- coding: utf-8 -*-
import os
import sqlite3
import sys
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

ADDON_ROOT = os.path.abspath(
	os.path.join(os.path.dirname(__file__), '..', '..', 'addons', 'plugin.video.umbrella')
)
if ADDON_ROOT not in sys.path:
	sys.path.insert(0, ADDON_ROOT)


class _FakeWindow:
	def __init__(self):
		self.props = {}

	def getProperty(self, key):
		return self.props.get(key, '')

	def setProperty(self, key, val):
		self.props[key] = str(val)

	def clearProperty(self, key):
		self.props.pop(key, None)


class _IsolatedKodiTestCase(unittest.TestCase):
	def setUp(self):
		self._orig_modules = sys.modules.copy()
		for name in ('xbmc', 'xbmcaddon', 'xbmcgui', 'xbmcplugin', 'xbmcvfs'):
			sys.modules[name] = MagicMock()

	def tearDown(self):
		for key in list(sys.modules.keys()):
			if key not in self._orig_modules:
				del sys.modules[key]
		for key, val in self._orig_modules.items():
			if sys.modules.get(key) is not val:
				sys.modules[key] = val


class TestLibraryServiceSettleAndSleep(_IsolatedKodiTestCase):
	def test_library_service_sleeps_instead_of_busy_spinning(self):
		from resources.lib.modules import library

		fake_home = _FakeWindow()
		fake_player_win = _FakeWindow()
		fake_home.setProperty('umbrella.playback_ended_at', str(time.time() - 5))

		wait_calls = []

		class _FakeMonitor:
			def abortRequested(self):
				return len(wait_calls) >= 2

			def waitForAbort(self, sec):
				wait_calls.append(sec)
				return len(wait_calls) >= 2

		fake_player = MagicMock()
		fake_player.isPlaying.return_value = False

		with patch.object(library.database, 'connect', side_effect=lambda *a, **kw: sqlite3.connect(':memory:')), \
			patch.object(library.control, 'homeWindow', fake_home), \
			patch.object(library.control, 'playerWindow', fake_player_win), \
			patch.object(library.control, 'monitor', _FakeMonitor()), \
			patch.object(library.control, 'player', fake_player), \
			patch.object(library.control, 'condVisibility', return_value=False), \
			patch.object(library.control, 'setting', side_effect=lambda k: '0' if k == 'library.import.hours' else 'true'), \
			patch.object(library, 'libepisodes') as mock_libep:
			lt = library.lib_tools()
			lt.service()

		self.assertGreaterEqual(len(wait_calls), 2)
		self.assertTrue(all(w in (2, 10) for w in wait_calls))
		mock_libep.assert_not_called()


class TestServicesSyncsSettleWindow(_IsolatedKodiTestCase):
	def test_is_playback_or_settling_flags(self):
		from resources.lib.modules import tools

		fake_home = _FakeWindow()
		fake_player_win = _FakeWindow()

		with patch.object(tools.control, 'homeWindow', fake_home), \
			patch.object(tools.control, 'playerWindow', fake_player_win), \
			patch.object(tools.control, 'player', MagicMock(isPlaying=MagicMock(return_value=False))), \
			patch.object(tools.control, 'condVisibility', return_value=False), \
			patch.object(tools.control.xbmc, 'getGlobalIdleTime', return_value=15):
			self.assertFalse(tools._is_playback_or_settling())

			fake_home.setProperty('umbrella.playback_ended_at', str(time.time() - 5))
			self.assertTrue(tools._is_playback_or_settling())

			fake_home.setProperty('umbrella.playback_ended_at', str(time.time() - 35))
			self.assertFalse(tools._is_playback_or_settling())

			fake_home.setProperty('umbrella.playback_cleanup', 'true')
			self.assertTrue(tools._is_playback_or_settling())
			fake_home.clearProperty('umbrella.playback_cleanup')

			fake_player_win.setProperty('umbrella.playnext.transition', 'true')
			self.assertTrue(tools._is_playback_or_settling())

	def test_services_syncs_defers_without_spam_and_runs_after_settle(self):
		from resources.lib.modules import tools, log_utils

		fake_home = _FakeWindow()
		fake_player_win = _FakeWindow()
		# Tick 1 & 2: inside 30s settle window; Tick 3: expired
		fake_home.setProperty('umbrella.playback_ended_at', str(time.time() - 5))

		tick = {'n': 0}

		class _FakeMonitor:
			def abortRequested(self):
				return tick['n'] >= 4

			def waitForAbort(self, sec):
				tick['n'] += 1
				if tick['n'] == 2:
					# Expire the settle window before tick 3
					fake_home.setProperty('umbrella.playback_ended_at', str(time.time() - 35))
				return tick['n'] >= 4

		skip_logs = []
		orig_log = log_utils.log

		def _capture_log(msg, *args, **kwargs):
			if 'Trakt Sync: skipping' in str(msg):
				skip_logs.append(msg)

		fake_trakt = MagicMock()
		fake_trakt.getTraktCredentialsInfo.return_value = True
		fake_trakt.getTraktAsJson.return_value = {'all': '2026-01-01T00:00:00.000Z'}

		with patch.object(tools.control, 'homeWindow', fake_home), \
			patch.object(tools.control, 'playerWindow', fake_player_win), \
			patch.object(tools.control, 'player', MagicMock(isPlaying=MagicMock(return_value=False))), \
			patch.object(tools.control, 'monitor', _FakeMonitor()), \
			patch.object(tools.control, 'condVisibility', side_effect=lambda c: c == 'System.InternetState'), \
			patch.object(tools.control.xbmc, 'getGlobalIdleTime', return_value=15), \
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
			patch.object(log_utils, 'log', side_effect=_capture_log), \
			patch.object(tools.time, 'monotonic', side_effect=[1000.0, 1400.0, 1405.0, 1410.0, 1415.0, 1420.0, 1425.0]):
			# Ensure internet check passes
			with patch.object(tools, 'internets', return_value=True, create=True) if hasattr(tools, 'internets') else patch('urllib.request.urlopen', return_value=MagicMock()):
				tools.services_syncs()

		# Logged only once across ticks 1 & 2, then ran on tick 3
		self.assertEqual(len(skip_logs), 1)
		self.assertEqual(fake_trakt.getTraktAsJson.call_count, 1)


class TestTraktProgressConcurrencyLock(_IsolatedKodiTestCase):
	def test_non_forced_sync_skips_when_revalidate_holds_lock_and_releases_on_error(self):
		from resources.lib.menus import tvshows
		from resources.lib.modules import trakt

		fake_home = _FakeWindow()
		entered = threading.Event()
		release_ev = threading.Event()
		refresh_calls = []

		def _slow_refresh(*args, **kwargs):
			refresh_calls.append(('revalidate', kwargs))
			entered.set()
			release_ev.wait(timeout=2)

		tv = tvshows.TVshows(notifications=False)

		with patch.object(tvshows, 'homeWindow', fake_home), \
			patch.object(tv, 'refresh_trakt_progress_cache', side_effect=_slow_refresh), \
			patch.object(tvshows.trakt, 'getBrowseProgressActivities', return_value=(100, 0)), \
			patch.object(tvshows.cache, 'timeout', return_value=50):
			t = threading.Thread(target=tv._run_trakt_progress_revalidate)
			t.start()
			self.assertTrue(entered.wait(timeout=2))

			with patch.object(trakt, 'getTraktCredentialsInfo', return_value=True), \
				patch.object(trakt, 'getProgressActivity', return_value=0), \
				patch.object(trakt, 'getEpisodesWatchedActivity', return_value=200), \
				patch.object(trakt.cache, 'timeout', return_value=50), \
				patch.object(tvshows, 'TVshows', return_value=tv):
				trakt.sync_watchedProgress(activities={}, forced=False, trigger_refresh=False)

			release_ev.set()
			t.join(timeout=2)

		self.assertEqual(len(refresh_calls), 1)
		self.assertEqual(fake_home.getProperty('umbrella.trakt_progress.bg_running'), '')

		with patch.object(tvshows, 'homeWindow', fake_home), \
			patch.object(tv, 'refresh_trakt_progress_cache', side_effect=RuntimeError('boom')), \
			patch.object(tvshows.trakt, 'getBrowseProgressActivities', return_value=(100, 0)), \
			patch.object(tvshows.cache, 'timeout', return_value=50):
			tv._run_trakt_progress_revalidate()

		self.assertEqual(fake_home.getProperty('umbrella.trakt_progress.bg_running'), '')
		acquired = tvshows._trakt_progress_lock.acquire(blocking=False)
		self.assertTrue(acquired)
		if acquired:
			tvshows._trakt_progress_lock.release()

	def test_forced_sync_preserves_preexisting_bg_running_and_releases_lock_on_error(self):
		from resources.lib.menus import tvshows
		from resources.lib.modules import trakt

		fake_home = _FakeWindow()
		fake_home.setProperty('umbrella.trakt_progress.bg_running', 'true')
		tv = tvshows.TVshows(notifications=False)

		with patch.object(tvshows, 'homeWindow', fake_home), \
			patch.object(trakt, 'getTraktCredentialsInfo', return_value=True), \
			patch.object(trakt, 'getProgressActivity', return_value=0), \
			patch.object(trakt, 'getEpisodesWatchedActivity', return_value=200), \
			patch.object(trakt.cache, 'timeout', return_value=50), \
			patch.object(trakt.cache, 'get', return_value=[]), \
			patch.object(tvshows, 'TVshows', return_value=tv), \
			patch.object(tv, 'refresh_trakt_progress_cache', side_effect=RuntimeError('boom')):
			trakt.sync_watchedProgress(activities={}, forced=True, trigger_refresh=False)

		# Pre-existing bg_running from another invoker must NOT be cleared
		self.assertEqual(fake_home.getProperty('umbrella.trakt_progress.bg_running'), 'true')
		# Lock must still be released
		acquired = tvshows._trakt_progress_lock.acquire(blocking=False)
		self.assertTrue(acquired)
		if acquired:
			tvshows._trakt_progress_lock.release()


if __name__ == '__main__':
	unittest.main()
