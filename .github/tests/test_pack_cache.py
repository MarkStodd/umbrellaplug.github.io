import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

ADDON_ROOT = os.path.abspath(
	os.path.join(os.path.dirname(__file__), '..', '..', 'addons', 'plugin.video.umbrella')
)
if ADDON_ROOT not in sys.path:
	sys.path.insert(0, ADDON_ROOT)

from test_debrid_session_resilience import _ensure_requests_stubs
_ensure_requests_stubs()


class TestPackCache(unittest.TestCase):
	def setUp(self):
		self.tmpdir = tempfile.TemporaryDirectory()
		self.db_path = os.path.join(self.tmpdir.name, 'providers.db')
		self._pre_existing_mods = set(sys.modules.keys())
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
		self.tmpdir.cleanup()

	def _get_conn(self, dict_rows=False):
		conn = sqlite3.connect(self.db_path)
		if dict_rows:
			conn.row_factory = sqlite3.Row
		return conn

	def test_season_vs_show_precedence_and_single_episode_ignored(self):
		from resources.lib.database import packcache
		with patch.object(packcache.providerscache, 'get_connection', side_effect=self._get_conn), \
			patch.object(packcache.control, 'setting', return_value='true'):
			single = {'url': 'magnet:?xt=urn:btih:111', 'hash': '111', 'debrid': 'Premiumize.me'}
			self.assertFalse(packcache.set_pack('tt1234567', 1, single))

			show_item = {'url': 'magnet:?xt=urn:btih:222', 'hash': '222', 'debrid': 'Real-Debrid', 'package': 'show'}
			season_item = {'url': 'magnet:?xt=urn:btih:333', 'hash': '333', 'debrid': 'Premiumize.me', 'package': 'season'}
			self.assertTrue(packcache.set_pack('tt1234567', 1, show_item))
			self.assertTrue(packcache.set_pack('tt1234567', 1, season_item))

			hit = packcache.get_pack('tt1234567', 1)
			self.assertIsNotNone(hit)
			self.assertEqual(hit['scope'], '1')
			self.assertEqual(hit['info_hash'], '333')

			hit2 = packcache.get_pack('tt1234567', 2)
			self.assertIsNotNone(hit2)
			self.assertEqual(hit2['scope'], 'show')
			self.assertEqual(hit2['info_hash'], '222')

	def test_ttl_expiry_for_pack_and_directdl(self):
		from resources.lib.database import packcache
		with patch.object(packcache.providerscache, 'get_connection', side_effect=self._get_conn), \
			patch.object(packcache.control, 'setting', return_value='true'):
			item = {'url': 'magnet:?xt=urn:btih:444', 'hash': '444', 'debrid': 'Premiumize.me', 'package': 'season'}
			directdl = [{'path': 'Show.S01E02.mkv', 'link': 'https://cdn.example/e2.mkv', 'size': 1000}]
			packcache.set_pack('tt9999999', 1, item, directdl_content=directdl)

			hit = packcache.get_pack('tt9999999', 1)
			self.assertTrue(hit['directdl_valid'])

			conn = self._get_conn()
			conn.execute('UPDATE pack_cache SET directdl_ts = ?', (time.time() - 3 * 3600,))
			conn.commit()
			conn.close()
			hit = packcache.get_pack('tt9999999', 1)
			self.assertIsNotNone(hit)
			self.assertFalse(hit['directdl_valid'])

			conn = self._get_conn()
			conn.execute('UPDATE pack_cache SET updated_at = ?', (time.time() - 15 * 86400,))
			conn.commit()
			conn.close()
			self.assertIsNone(packcache.get_pack('tt9999999', 1))

	def test_premiumize_resolve_from_content_zero_network(self):
		from resources.lib.debrid.premiumize import Premiumize
		pm = Premiumize()
		content = [
			{'path': 'Show.S01/Show.S01E01.1080p.mkv', 'link': 'https://cdn.pm/e1.mkv', 'size': 1000},
			{'path': 'Show.S01/Show.S01E02.1080p.mkv', 'link': 'https://cdn.pm/e2.mkv', 'size': 1000},
		]
		with patch.object(pm, '_post', side_effect=AssertionError('should not call network')):
			url = pm.resolve_from_content(content, '1', '2', 'Episode Two')
			self.assertIsNotNone(url)
			self.assertIn('https://cdn.pm/e2.mkv', url)

	def test_try_resolve_cached_pack_premiumize_hit_and_fallback_clear(self):
		from resources.lib.database import packcache
		from resources.lib.modules import sources as sources_mod
		src = sources_mod.Sources()
		meta = {'imdb': 'tt5555555', 'season': 1, 'episode': 2, 'title': 'Ep 2'}
		entry = {
			'scope': '1',
			'debrid': 'Premiumize.me',
			'directdl_valid': True,
			'directdl': [{'path': 'Show.S01E02.mkv', 'link': 'https://cdn.pm/e2.mkv', 'size': 1000}],
			'item': {'url': 'magnet:?xt=urn:btih:555', 'hash': '555', 'debrid': 'Premiumize.me', 'package': 'season'},
		}
		pm_resolver = MagicMock()
		pm_resolver.name = 'Premiumize.me'
		with patch.object(packcache, 'is_enabled', return_value=True), \
			patch.object(packcache, 'get_pack', return_value=entry), \
			patch('resources.lib.modules.debrid.debrid_resolvers', return_value=[pm_resolver]), \
			patch.object(sources_mod.source_preferences, 'get', return_value=None), \
			patch('resources.lib.modules.episode_mapping.source_coordinates', return_value=(1, 2)), \
			patch('resources.lib.debrid.premiumize.Premiumize.resolve_from_content', return_value='https://cdn.pm/e2.mkv'), \
			patch.object(sources_mod, 'playable_url', return_value=True) as mock_playable:
			url = src.try_resolve_cached_pack(meta)
			self.assertEqual(url, 'https://cdn.pm/e2.mkv')
			mock_playable.assert_called_once_with('https://cdn.pm/e2.mkv', sources_mod.video_extensions)

		# Fallback sourcesResolve failure clears the cached pack and clears umbrella.preResolving
		entry_fallback = dict(entry, directdl_valid=False)
		with patch.object(packcache, 'is_enabled', return_value=True), \
			patch.object(packcache, 'get_pack', return_value=entry_fallback), \
			patch.object(packcache, 'clear_pack') as mock_clear, \
			patch('resources.lib.modules.debrid.debrid_resolvers', return_value=[pm_resolver]), \
			patch.object(sources_mod.source_preferences, 'get', return_value=None), \
			patch('resources.lib.modules.episode_mapping.source_coordinates', return_value=(1, 2)), \
			patch.object(sources_mod, 'homeWindow') as mock_hw, \
			patch.object(src, 'sourcesResolve', return_value=None):
			url = src.try_resolve_cached_pack(meta)
			self.assertIsNone(url)
			mock_clear.assert_called_once_with('tt5555555', scope='1')
			mock_hw.setProperty.assert_called_with('umbrella.preResolving', 'true')
			mock_hw.clearProperty.assert_called_with('umbrella.preResolving')

	def test_cache_clear_providers_drops_pack_cache(self):
		from resources.lib.database import packcache, providerscache
		with patch.object(packcache.providerscache, 'get_connection', side_effect=self._get_conn), \
			patch.object(packcache.control, 'setting', return_value='true'):
			item = {'url': 'magnet:?xt=urn:btih:666', 'hash': '666', 'debrid': 'Premiumize.me', 'package': 'season'}
			self.assertTrue(packcache.set_pack('tt6666666', 1, item))

		with patch.object(providerscache, 'get_connection', side_effect=self._get_conn):
			self.assertTrue(providerscache.cache_clear_providers())

		conn = self._get_conn()
		row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pack_cache'").fetchone()
		conn.close()
		self.assertIsNone(row)

	def test_premiumize_resolve_from_content_skips_extra_and_matches_episode(self):
		from resources.lib.debrid.premiumize import Premiumize
		pm = Premiumize()
		content = [
			{'path': 'Show.S01/Show.S01E02.sample.mkv', 'link': 'https://cdn.pm/sample.mkv', 'size': 100},
			{'path': 'Show.S01/Show.S01E02.1080p.mkv', 'link': 'https://cdn.pm/e2.mkv', 'size': 1000},
		]
		url = pm.resolve_from_content(content, '1', '2', 'Episode Two')
		self.assertIsNotNone(url)
		self.assertIn('https://cdn.pm/e2.mkv', url)

	def test_sources_resolve_stores_under_raw_season_when_remapped(self):
		from resources.lib.database import packcache
		from resources.lib.modules import sources as sources_mod
		src = sources_mod.Sources()
		item = {'url': 'magnet:?xt=urn:btih:777', 'hash': '777', 'debrid': 'Premiumize.me', 'package': 'season', 'source': 'torrent'}
		meta = {'imdb': 'tt7777777', 'season': 2, 'episode': 1, 'title': 'Ep 1'}
		with patch('resources.lib.modules.episode_mapping.source_coordinates', return_value=(1, 15)), \
			patch('resources.lib.debrid.premiumize.Premiumize.resolve_magnet', return_value='https://cdn.pm/e15.mkv'), \
			patch.object(packcache, 'is_enabled', return_value=True), \
			patch.object(packcache, 'set_pack') as mock_set:
			url = src.sourcesResolve(item, meta=meta)
			self.assertEqual(url, 'https://cdn.pm/e15.mkv')
			mock_set.assert_called_once()
			self.assertEqual(mock_set.call_args[0][0], 'tt7777777')
			self.assertEqual(mock_set.call_args[0][1], 2)

	def test_season_normalization_and_empty_season_rejected(self):
		from resources.lib.database import packcache
		with patch.object(packcache.providerscache, 'get_connection', side_effect=self._get_conn), \
			patch.object(packcache.control, 'setting', return_value='true'):
			item = {'url': 'magnet:?xt=urn:btih:888', 'hash': '888', 'debrid': 'Premiumize.me', 'package': 'season'}
			self.assertFalse(packcache.set_pack('tt8888888', '', item))
			self.assertTrue(packcache.set_pack('tt8888888', '01', item))
			hit = packcache.get_pack('tt8888888', 1)
			self.assertIsNotNone(hit)
			self.assertEqual(hit['scope'], '1')
			self.assertEqual(hit['info_hash'], '888')
			self.assertIsNone(packcache.get_pack('tt8888888', ''))
			packcache.clear_pack('tt8888888', scope='01')
			self.assertIsNone(packcache.get_pack('tt8888888', 1))

	def test_tmdb_mismatch_skips_cached_pack(self):
		from resources.lib.database import packcache
		with patch.object(packcache.providerscache, 'get_connection', side_effect=self._get_conn), \
			patch.object(packcache.control, 'setting', return_value='true'):
			item = {'url': 'magnet:?xt=urn:btih:999', 'hash': '999', 'debrid': 'Premiumize.me', 'package': 'season'}
			self.assertTrue(packcache.set_pack('tt9991111', '02', item, tmdb='100'))
			self.assertIsNotNone(packcache.get_pack('tt9991111', 2, tmdb='100'))
			self.assertIsNone(packcache.get_pack('tt9991111', 2, tmdb='200'))

	def test_try_resolve_cached_pack_valid_directdl_miss_skips_sources_resolve(self):
		from resources.lib.database import packcache
		from resources.lib.modules import sources as sources_mod
		src = sources_mod.Sources()
		meta = {'imdb': 'tt5555556', 'tmdb': '123', 'season': 1, 'episode': 2, 'title': 'Ep 2'}
		entry = {
			'scope': '1',
			'debrid': 'Premiumize.me',
			'directdl_valid': True,
			'directdl': [{'path': 'Show.S01E01.mkv', 'link': 'https://cdn.pm/e1.mkv', 'size': 1000}],
			'item': {'url': 'magnet:?xt=urn:btih:556', 'hash': '556', 'debrid': 'Premiumize.me', 'package': 'season'},
		}
		pm_resolver = MagicMock()
		pm_resolver.name = 'Premiumize.me'
		with patch.object(packcache, 'is_enabled', return_value=True), \
			patch.object(packcache, 'get_pack', return_value=entry), \
			patch('resources.lib.modules.debrid.debrid_resolvers', return_value=[pm_resolver]), \
			patch.object(sources_mod.source_preferences, 'get', return_value=None), \
			patch('resources.lib.modules.episode_mapping.source_coordinates', return_value=(1, 2)), \
			patch('resources.lib.debrid.premiumize.Premiumize.resolve_from_content', return_value=None), \
			patch.object(src, 'sourcesResolve', side_effect=AssertionError('must not fall through to sourcesResolve')):
			self.assertIsNone(src.try_resolve_cached_pack(meta))


if __name__ == '__main__':
	unittest.main()
