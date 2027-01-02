# -*- coding: utf-8 -*-
import os
import sys
import threading
import time
import types
import unittest
from unittest.mock import MagicMock, patch

ADDON_ROOT = os.path.abspath(
	os.path.join(os.path.dirname(__file__), '..', '..', 'addons', 'plugin.video.umbrella')
)
if ADDON_ROOT not in sys.path:
	sys.path.insert(0, ADDON_ROOT)


def _ensure_kodi_stubs():
	for name in ('xbmc', 'xbmcaddon', 'xbmcgui', 'xbmcplugin', 'xbmcvfs'):
		if name not in sys.modules:
			sys.modules[name] = MagicMock()


class _FakeWindow:
	def __init__(self):
		self.props = {}

	def getProperty(self, key):
		return self.props.get(key, '')

	def setProperty(self, key, val):
		self.props[key] = str(val)

	def clearProperty(self, key):
		self.props.pop(key, None)


class TestLibraryServiceSettleAndSleep(unittest.TestCase):
	def test_library_service_sleeps_instead_of_busy_spinning(self):
		_ensure_kodi_stubs()
		from resources.lib.modules import library, control

		fake_home = _FakeWindow()
		fake_player_win = _FakeWindow()
		# Set playback_ended_at to 5s ago (within 30s settle window)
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

		import sqlite3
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

		self.assertEqual(wait_calls, [10, 10])
		mock_libep.assert_not_called()


class TestServicesSyncsSettleWindow(unittest.TestCase):
	def test_is_playback_or_settling_and_defers_without_spam(self):
		_ensure_kodi_stubs()
		from resources.lib.modules import tools, control

		fake_home = _FakeWindow()
		fake_player_win = _FakeWindow()

		with patch.object(control, 'homeWindow', fake_home), \
			patch.object(control, 'playerWindow', fake_player_win), \
			patch.object(control, 'condVisibility', return_value=False):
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


class TestTraktProgressConcurrencyLock(unittest.TestCase):
	def test_non_forced_sync_skips_when_revalidate_holds_lock_and_releases_on_error(self):
		_ensure_kodi_stubs()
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

			# While revalidate holds the lock, non-forced sync_watchedProgress must skip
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

		# Verify lock and property are released on exception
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


if __name__ == '__main__':
	unittest.main()
