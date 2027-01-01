import os
import sys
import unittest
from unittest.mock import MagicMock, patch

ADDON_ROOT = os.path.abspath(
	os.path.join(os.path.dirname(__file__), '..', '..', 'addons', 'plugin.video.umbrella')
)
if ADDON_ROOT not in sys.path:
	sys.path.insert(0, ADDON_ROOT)

from test_debrid_session_resilience import _ensure_requests_stubs


class TestV680612AuditFixes(unittest.TestCase):
	def setUp(self):
		self._pre_existing_mods = set(sys.modules.keys())
		_ensure_requests_stubs()
		xbmc_mock = MagicMock()
		xbmc_mock.getCondVisibility.return_value = False
		self._mod_patcher = patch.dict(sys.modules, {
			'xbmc': xbmc_mock,
			'xbmcgui': MagicMock(),
			'xbmcplugin': MagicMock(),
			'xbmcaddon': MagicMock(),
			'xbmcvfs': MagicMock(),
		})
		self._mod_patcher.start()

	def tearDown(self):
		self._mod_patcher.stop()
		for mod_name in list(sys.modules.keys()):
			if mod_name not in self._pre_existing_mods and mod_name.startswith('resources.'):
				sys.modules.pop(mod_name, None)

	def test_trakt_module_imports_cleanly_without_name_error(self):
		from resources.lib.modules import trakt
		self.assertFalse(trakt.is_offline_backoff())

	def test_send_episode_batch_partial_watch_and_unwatch(self):
		from resources.lib.database import trakt_queue
		rows = [
			{'season': 1, 'episode': 1},
			{'season': 1, 'episode': 2},
		]
		trakt_mod = MagicMock()
		trakt_mod.getTraktAsJson.return_value = {
			'added': {'episodes': 1},
			'not_found': {'shows': [{'seasons': [{'number': 1, 'episodes': [{'number': 2}]}]}]},
		}
		status, missing = trakt_queue._send_episode_batch(trakt_mod, 'watch', 'tt123', '456', rows)
		self.assertEqual(status, 'partial')
		self.assertEqual(missing, {(1, 2)})

		trakt_mod.getTraktAsJson.return_value = {
			'deleted': {'episodes': 1},
			'not_found': {'episodes': [{'season': 1, 'number': 2}]},
		}
		status_u, missing_u = trakt_queue._send_episode_batch(trakt_mod, 'unwatch', 'tt123', '456', rows)
		self.assertEqual(status_u, 'partial')
		self.assertEqual(missing_u, {(1, 2)})

	def test_merge_watched_shows_dedups_updated_indicators_last_wins(self):
		from resources.lib.database import traktsync
		existing = [({'trakt': '1', 'imdb': 'tt1', 'tvdb': '10'}, 1, [(1, 1)])]
		updated = [
			({'trakt': '1', 'imdb': 'tt1', 'tvdb': '10'}, 2, [(1, 2)]),
			({'trakt': '1', 'imdb': 'tt1', 'tvdb': '10'}, 3, [(1, 3)]),
		]
		stored = {}
		with patch.object(traktsync, '_cache_get_parsed', return_value=(0, existing)), \
			patch.object(traktsync, 'cache_insert', side_effect=lambda k, v: stored.setdefault('val', traktsync.decode_value(v))):
			ok = traktsync.merge_watched_shows(updated)
			self.assertTrue(ok)
			self.assertEqual(len(stored['val']), 1)
			self.assertEqual(stored['val'][0][1], 3)


if __name__ == '__main__':
	unittest.main()
