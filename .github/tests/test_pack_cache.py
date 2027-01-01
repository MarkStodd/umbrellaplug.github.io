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


class TestPackCache(unittest.TestCase):
	def setUp(self):
		self.tmpdir = tempfile.TemporaryDirectory()
		self.db_path = os.path.join(self.tmpdir.name, 'providers.db')
		self._mod_patcher = patch.dict(sys.modules, {
			'xbmc': MagicMock(),
			'xbmcgui': MagicMock(),
			'xbmcplugin': MagicMock(),
			'xbmcaddon': MagicMock(),
			'xbmcvfs': MagicMock(),
		})
		self._mod_patcher.start()

	def tearDown(self):
		self._mod_patcher.stop()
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


if __name__ == '__main__':
	unittest.main()
