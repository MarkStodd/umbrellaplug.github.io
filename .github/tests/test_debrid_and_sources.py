import ast
import os
import sys
import types
import unittest
from kodi_stubs import IsolatedKodiTestCase
from unittest.mock import MagicMock, patch

ADDON_ROOT = os.path.abspath(
	os.path.join(os.path.dirname(__file__), '..', '..', 'addons', 'plugin.video.umbrella')
)
if ADDON_ROOT not in sys.path:
	sys.path.insert(0, ADDON_ROOT)


def _ensure_requests_stubs():
	if 'requests' in sys.modules and hasattr(sys.modules['requests'], 'Session'):
		return
	req = types.ModuleType('requests')
	req_exc = types.ModuleType('requests.exceptions')
	req_adp = types.ModuleType('requests.adapters')

	class ConnectionError(Exception):
		pass

	class Timeout(ConnectionError):
		pass

	class ConnectTimeout(Timeout):
		pass

	class ReadTimeout(Timeout):
		pass

	req_exc.ConnectionError = ConnectionError
	req_exc.Timeout = Timeout
	req_exc.ConnectTimeout = ConnectTimeout
	req_exc.ReadTimeout = ReadTimeout

	class HTTPAdapter:
		def __init__(self, max_retries=None, pool_maxsize=100):
			self.max_retries = max_retries
			self._pool_maxsize = pool_maxsize

	req_adp.HTTPAdapter = HTTPAdapter

	class Session:
		def __init__(self):
			self.headers = {}
			self.adapters = {}

		def mount(self, prefix, adapter):
			self.adapters[prefix] = adapter

		def get_adapter(self, url):
			for prefix, adapter in self.adapters.items():
				if url.startswith(prefix):
					return adapter
			return None

		def request(self, method, url, **kwargs):
			raise NotImplementedError

		def get(self, url, **kwargs):
			return self.request('GET', url, **kwargs)

		def post(self, url, **kwargs):
			return self.request('POST', url, **kwargs)

		def close(self):
			pass

	req.Session = Session
	req.exceptions = req_exc
	req.adapters = req_adp

	urllib3 = types.ModuleType('urllib3')
	urllib3_util = types.ModuleType('urllib3.util')
	urllib3_retry = types.ModuleType('urllib3.util.retry')

	class Retry:
		def __init__(self, **kwargs):
			self.total = kwargs.get('total', 0)
			for k, v in kwargs.items():
				setattr(self, k, v)

	urllib3_retry.Retry = Retry
	urllib3_util.retry = urllib3_retry
	urllib3.util = urllib3_util

	sys.modules['requests'] = req
	sys.modules['requests.exceptions'] = req_exc
	sys.modules['requests.adapters'] = req_adp
	sys.modules['urllib3'] = urllib3
	sys.modules['urllib3.util'] = urllib3_util
	sys.modules['urllib3.util.retry'] = urllib3_retry


_ensure_requests_stubs()
import requests
from resources.lib.modules.lazy_network import LazySession, ResilientSession, _boottime, make_debrid_session


class TestResilientSession(IsolatedKodiTestCase):
	def test_idle_gap_flushes_pool_while_active_requests_do_not(self):
		sess = ResilientSession(idle_reset_sec=60.0)
		fake_resp = MagicMock(status_code=200)
		with patch.object(requests.Session, 'request', return_value=fake_resp) as mock_req, \
			patch.object(sess, 'close', wraps=sess.close) as mock_close, \
			patch('resources.lib.modules.lazy_network._boottime', side_effect=[100.0, 100.1, 130.0, 130.1, 200.0, 200.1]):
			sess.post('https://example.com/a')
			self.assertEqual(mock_close.call_count, 0)
			sess.post('https://example.com/b')
			self.assertEqual(mock_close.call_count, 0)
			sess.post('https://example.com/c')
			self.assertEqual(mock_close.call_count, 1)
			self.assertEqual(mock_req.call_count, 3)

	def test_get_connection_error_closes_and_retries_once(self):
		sess = ResilientSession(idle_reset_sec=60.0)
		ok_resp = MagicMock(status_code=200)
		err = requests.exceptions.ConnectionError('RemoteDisconnected')
		with patch.object(requests.Session, 'request', side_effect=[err, ok_resp]) as mock_req, \
			patch.object(sess, 'close', wraps=sess.close) as mock_close:
			resp = sess.get('https://api.real-debrid.com/rest/1.0/torrents')
			self.assertIs(resp, ok_resp)
			self.assertEqual(mock_req.call_count, 2)
			self.assertEqual(mock_close.call_count, 1)

	def test_post_connection_error_closes_and_retries_once_when_retry_stale(self):
		sess = ResilientSession(idle_reset_sec=60.0)
		ok_resp = MagicMock(status_code=200)
		err = requests.exceptions.ConnectionError('RemoteDisconnected')
		with patch.object(requests.Session, 'request', side_effect=[err, ok_resp]) as mock_req, \
			patch.object(sess, 'close', wraps=sess.close) as mock_close:
			resp = sess.post('https://www.premiumize.me/api/transfer/directdl', data={'src': 'magnet:?xt=urn:btih:abc'}, retry_stale=True)
			self.assertIs(resp, ok_resp)
			self.assertEqual(mock_req.call_count, 2)
			self.assertEqual(mock_close.call_count, 1)

	def test_mutating_post_does_not_retry_on_connection_error(self):
		sess = ResilientSession(idle_reset_sec=60.0)
		err = requests.exceptions.ConnectionError('RemoteDisconnected')
		with patch.object(requests.Session, 'request', side_effect=err) as mock_req, \
			patch.object(sess, 'close', wraps=sess.close) as mock_close:
			with self.assertRaises(requests.exceptions.ConnectionError):
				sess.post('https://api.real-debrid.com/rest/1.0/torrents/addMagnet')
			self.assertEqual(mock_req.call_count, 1)
			self.assertEqual(mock_close.call_count, 1)

	def test_post_timeout_does_not_retry(self):
		sess = ResilientSession(idle_reset_sec=60.0)
		for exc_cls in (requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout):
			with self.subTest(exc_cls=exc_cls.__name__):
				with patch.object(requests.Session, 'request', side_effect=exc_cls('timed out')) as mock_req, \
					patch.object(sess, 'close', wraps=sess.close) as mock_close:
					with self.assertRaises(exc_cls):
						sess.post('https://api.real-debrid.com/rest/1.0/torrents/addMagnet', retry_stale=True)
					self.assertEqual(mock_req.call_count, 1)
					self.assertEqual(mock_close.call_count, 0)

	def test_post_connection_error_on_both_attempts_reraises(self):
		sess = ResilientSession(idle_reset_sec=60.0)
		err1 = requests.exceptions.ConnectionError('RemoteDisconnected 1')
		err2 = requests.exceptions.ConnectionError('RemoteDisconnected 2')
		with patch.object(requests.Session, 'request', side_effect=[err1, err2]) as mock_req, \
			patch.object(sess, 'close', wraps=sess.close) as mock_close:
			with self.assertRaises(requests.exceptions.ConnectionError):
				sess.post('https://api.alldebrid.com/v4/magnet/upload', retry_stale=True)
			self.assertEqual(mock_req.call_count, 2)
			self.assertEqual(mock_close.call_count, 1)

	def test_make_debrid_session_mounts_prefixes(self):
		sess = make_debrid_session(
			prefixes=('https://www.premiumize.me',),
			retry_options={'total': 5, 'backoff_factor': 0.1, 'status_forcelist': [500, 502, 503, 504]},
			pool_maxsize=100,
		)
		self.assertIsInstance(sess, requests.Session)
		self.assertTrue(hasattr(sess, '_idle_reset_sec'))
		adapter = sess.get_adapter('https://www.premiumize.me/api/account/info')
		self.assertEqual(adapter.max_retries.total, 5)
		self.assertEqual(adapter._pool_maxsize, 100)

	def test_boottime_and_lazy_session_default_prefixes(self):
		self.assertGreater(_boottime(), 0.0)
		lazy = LazySession()
		self.assertEqual(lazy._prefixes, ('http://', 'https://'))

	def test_importing_lazy_network_does_not_import_requests(self):
		import subprocess
		code = (
			f"import sys; sys.path.insert(0, {ADDON_ROOT!r}); "
			"import resources.lib.modules.lazy_network; "
			"assert 'requests' not in sys.modules, 'requests was eagerly imported!'"
		)
		res = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
		self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)

	def test_concurrent_connection_errors_flush_pool_once(self):
		import threading
		sess = ResilientSession(idle_reset_sec=60.0)
		ok_resp = MagicMock(status_code=200)
		barrier = threading.Barrier(4)
		calls = {'n': 0}
		lock = threading.Lock()

		def fake_request(method, url, **kwargs):
			with lock:
				calls['n'] += 1
				idx = calls['n']
			if idx <= 4:
				barrier.wait(timeout=2.0)
				raise requests.exceptions.ConnectionError('RemoteDisconnected')
			return ok_resp

		with patch.object(requests.Session, 'request', side_effect=fake_request), \
			patch.object(sess, 'close', wraps=sess.close) as mock_close:
			results = []
			threads = [threading.Thread(target=lambda: results.append(sess.post('https://example.com/api', retry_stale=True))) for _ in range(4)]
			for t in threads:
				t.start()
			for t in threads:
				t.join(timeout=5.0)
			self.assertEqual(len(results), 4)
			self.assertEqual(mock_close.call_count, 1)

	def test_ast_syntax_of_lazy_network_and_debrid_modules(self):
		files = [
			os.path.join(ADDON_ROOT, 'resources', 'lib', 'modules', 'lazy_network.py'),
			os.path.join(ADDON_ROOT, 'resources', 'lib', 'debrid', 'premiumize.py'),
			os.path.join(ADDON_ROOT, 'resources', 'lib', 'debrid', 'realdebrid.py'),
			os.path.join(ADDON_ROOT, 'resources', 'lib', 'debrid', 'alldebrid.py'),
			os.path.join(ADDON_ROOT, 'resources', 'lib', 'debrid', 'torbox.py'),
			os.path.join(ADDON_ROOT, 'resources', 'lib', 'debrid', 'offcloud.py'),
			os.path.join(ADDON_ROOT, 'resources', 'lib', 'debrid', 'easydebrid.py'),
		]
		for path in files:
			with self.subTest(path=os.path.basename(path)):
				with open(path, 'r', encoding='utf-8') as f:
					ast.parse(f.read(), filename=path)

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from kodi_stubs import IsolatedKodiTestCase
from unittest.mock import MagicMock, patch

ADDON_ROOT = os.path.abspath(
	os.path.join(os.path.dirname(__file__), '..', '..', 'addons', 'plugin.video.umbrella')
)
if ADDON_ROOT not in sys.path:
	sys.path.insert(0, ADDON_ROOT)

_ensure_requests_stubs()


class TestPackCache(IsolatedKodiTestCase):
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

# -*- coding: utf-8 -*-
import importlib.util
import os
import sys
import types
import unittest
from kodi_stubs import IsolatedKodiTestCase

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OMEGA_PLUGIN = os.path.join(REPO_ROOT, "addons", "plugin.video.umbrella")
SOURCES_PATH = os.path.join(OMEGA_PLUGIN, "resources", "lib", "modules", "sources.py")


def _load_sources_module():
    saved = {}
    mod_names = (
        "resources",
        "resources.lib",
        "resources.lib.database",
        "resources.lib.database.metacache",
        "resources.lib.database.providerscache",
        "resources.lib.database.scraper_health",
        "resources.lib.database.cache",
        "resources.lib.modules",
        "resources.lib.modules.cleandate",
        "resources.lib.modules.control",
        "resources.lib.modules.debrid",
        "resources.lib.modules.log_utils",
        "resources.lib.modules.string_tools",
        "resources.lib.modules.source_preferences",
        "resources.lib.modules.playback_metadata",
        "resources.lib.modules.source_utils",
        "resources.lib.modules.playable_url",
        "resources.lib.modules.episode_mapping",
        "resources.lib.cloud_scrapers",
        "resources.lib.internal_scrapers",
    )
    for name in mod_names:
        saved[name] = sys.modules.get(name)

    for pkg in (
        "resources",
        "resources.lib",
        "resources.lib.database",
        "resources.lib.modules",
        "resources.lib.cloud_scrapers",
        "resources.lib.internal_scrapers",
    ):
        sys.modules[pkg] = types.ModuleType(pkg)

    ctrl = types.ModuleType("resources.lib.modules.control")
    ctrl.homeWindow = types.SimpleNamespace(clearProperty=lambda *a: None, getProperty=lambda *a: "", setProperty=lambda *a: None)
    ctrl.playerWindow = types.SimpleNamespace()
    ctrl.lang = lambda *a: ""
    settings = {"hosts.quality": "0", "sources.sort.order": "0"}
    ctrl.setting = lambda k, default="": settings.get(k, default)
    ctrl.providercacheFile = ""
    ctrl.busy = lambda: None
    ctrl.hide = lambda: None
    ctrl.sleep = lambda *a: None
    ctrl.monitor = types.SimpleNamespace(abortRequested=lambda: False)
    sys.modules["resources.lib.modules.control"] = ctrl

    for name in ("metacache", "providerscache", "scraper_health"):
        sys.modules["resources.lib.database." + name] = types.ModuleType("resources.lib.database." + name)

    cache_mod = types.ModuleType("resources.lib.database.cache")
    cache_mod.encode_value = lambda x: x
    cache_mod.decode_value = lambda x: x
    sys.modules["resources.lib.database.cache"] = cache_mod

    for name in ("cleandate", "debrid", "string_tools", "source_preferences"):
        sys.modules["resources.lib.modules." + name] = types.ModuleType("resources.lib.modules." + name)

    log_mod = types.ModuleType("resources.lib.modules.log_utils")
    log_mod.LOGDEBUG = 0
    log_mod.LOGWARNING = 1
    log_mod.log = lambda *a, **kw: None
    log_mod.error = lambda *a, **kw: None
    sys.modules["resources.lib.modules.log_utils"] = log_mod

    pm_mod = types.ModuleType("resources.lib.modules.playback_metadata")
    pm_mod.normalize = lambda x: x
    pm_mod.loads_meta = lambda x: x
    sys.modules["resources.lib.modules.playback_metadata"] = pm_mod

    su_mod = types.ModuleType("resources.lib.modules.source_utils")
    su_mod.supported_video_extensions = lambda: []
    su_mod.getFileType = lambda **kw: ""
    su_mod.aliases_check = lambda *a: []
    sys.modules["resources.lib.modules.source_utils"] = su_mod

    pu_mod = types.ModuleType("resources.lib.modules.playable_url")
    pu_mod.playable_url = lambda *a: ""
    sys.modules["resources.lib.modules.playable_url"] = pu_mod

    em_mod = types.ModuleType("resources.lib.modules.episode_mapping")
    em_mod.filter_special_sources = lambda srcs, *a: srcs
    sys.modules["resources.lib.modules.episode_mapping"] = em_mod

    cs_mod = types.ModuleType("resources.lib.cloud_scrapers")
    cs_mod.cloudSources = object
    sys.modules["resources.lib.cloud_scrapers"] = cs_mod

    is_mod = types.ModuleType("resources.lib.internal_scrapers")
    is_mod.internalSources = object
    sys.modules["resources.lib.internal_scrapers"] = is_mod

    spec = importlib.util.spec_from_file_location("sources_tv_year_test_mod", SOURCES_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def _cleanup():
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    return mod, settings, _cleanup


def _make_source(name, quality="1080p", size=1.0, provider="piratebay", info=""):
    return {
        "name": name,
        "quality": quality,
        "size": size,
        "provider": provider,
        "source": "torrent",
        "url": "http://example.com/" + name,
        "direct": False,
        "local": True,
        "info": info,
    }


def _run_sources_filter(mod, srcs, tvshowtitle="Show Name", year="2026", mediatype="episode"):
    obj = mod.Sources.__new__(mod.Sources)
    obj.isPrescrape = True
    obj.mediatype = mediatype
    obj.tvshowtitle = tvshowtitle
    obj.year = year
    obj.meta = {}
    obj.scrape_tmdb = ""
    obj.debrid_resolvers = []
    obj.prem_providers = []
    obj.sources = list(srcs)
    return obj.sourcesFilter()


class TestTvYearTierHelper(IsolatedKodiTestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod, cls.settings, cls._cleanup = _load_sources_module()

    @classmethod
    def tearDownClass(cls):
        cls._cleanup()

    def test_exact_year_before_episode_marker(self):
        fn = self.mod.tv_year_tier
        self.assertEqual(fn("Show.Name.2026.S01E01.1080p.WEB-DL", "2026"), 0)
        self.assertEqual(fn("Show Name (2026) S01E01 2160p", "2026"), 0)
        self.assertEqual(fn("Show.Name.2026.Season.1.Complete", "2026"), 0)
        self.assertEqual(fn("Show.Name.2026.Complete.Series", "2026"), 0)

    def test_no_year_before_episode_marker_ignores_airdate_and_resolution(self):
        fn = self.mod.tv_year_tier
        self.assertEqual(fn("Show.Name.S01E01.2026.10.21.1080p", "2026"), 1)
        self.assertEqual(fn("Show.Name.S01E01.2160p.HEVC", "2026"), 1)
        self.assertEqual(fn("Show.Name.Complete.2016.1080p", "2026"), 1)
        self.assertEqual(fn("", "2026"), 1)
        self.assertEqual(fn("Show.Name.2026.S01E01", ""), 1)

    def test_conflicting_year_before_episode_marker(self):
        fn = self.mod.tv_year_tier
        self.assertEqual(fn("Show.Name.2016.S01E01.4K", "2026"), 2)
        self.assertEqual(fn("Show.Name.1999.Season.2.1080p", "2026"), 2)

    def test_title_year_excluded_from_conflict_check(self):
        fn = self.mod.tv_year_tier
        self.assertEqual(fn("1923.S01E01.1080p", "2022", tvshowtitle="1923"), 1)
        self.assertEqual(fn("1923.2022.S01E01.1080p", "2022", tvshowtitle="1923"), 0)


class TestSourcesFilterTvYearSorting(IsolatedKodiTestCase):
    def setUp(self):
        super().setUp()
        self.mod, self.settings, self._cleanup = _load_sources_module()

    def tearDown(self):
        super().tearDown()
        self._cleanup()

    def test_reboot_collision_orders_tier0_then_tier1_then_tier2(self):
        srcs = [
            _make_source("Show.Name.2016.S01E01.2160p", quality="4K", size=8.0),
            _make_source("Show.Name.S01E01.1080p", quality="1080p", size=3.0),
            _make_source("Show.Name.2026.S01E01.720p", quality="720p", size=1.5),
            _make_source("Show.Name.2026.S01E01.1080p", quality="1080p", size=4.0),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle="Show Name", year="2026")
        self.assertEqual(
            [s["name"] for s in result],
            [
                "Show.Name.2026.S01E01.1080p",
                "Show.Name.2026.S01E01.720p",
                "Show.Name.S01E01.1080p",
                "Show.Name.2016.S01E01.2160p",
            ],
        )

    def test_ambiguity_gate_normal_show_preserves_quality_over_imdb_provider(self):
        srcs = [
            _make_source("Normal.Show.S01E01.720p", quality="720p", size=1.0, provider="torrentio"),
            _make_source("Normal.Show.S01E01.2160p", quality="4K", size=8.0, provider="eztv"),
            _make_source("Normal.Show.S01E01.1080p", quality="1080p", size=3.0, provider="mediafusion"),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle="Normal Show", year="2020")
        self.assertEqual(
            [s["name"] for s in result],
            [
                "Normal.Show.S01E01.2160p",
                "Normal.Show.S01E01.1080p",
                "Normal.Show.S01E01.720p",
            ],
        )

    def test_imdb_provider_promoted_to_tier0_during_collision_unless_conflicting(self):
        srcs = [
            _make_source("Reboot.2026.S01E01.720p", quality="720p", size=1.5, provider="eztv"),
            _make_source("Reboot.S01E01.2160p", quality="4K", size=9.0, provider="torrentio"),
            _make_source("Reboot.S01E01.1080p", quality="1080p", size=3.0, provider="eztv"),
            _make_source("Reboot.2016.S01E01.2160p", quality="4K", size=10.0, provider="comet"),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle="Reboot", year="2026")
        self.assertEqual(
            [s["name"] for s in result],
            [
                "Reboot.S01E01.2160p",       # IMDb-matched 4K promoted to Tier 0 -> beats 720p Tier 0
                "Reboot.2026.S01E01.720p",   # Title-scraped Tier 0
                "Reboot.S01E01.1080p",       # Yearless non-IMDb Tier 1
                "Reboot.2016.S01E01.2160p",  # Conflicting year stays Tier 2 even on IMDb provider
            ],
        )

    def test_movie_scrape_does_not_apply_tv_year_sorting(self):
        srcs = [
            _make_source("Movie.2016.2160p", quality="4K", size=10.0),
            _make_source("Movie.2026.720p", quality="720p", size=2.0),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle=None, year="2026", mediatype="movie")
        self.assertEqual(
            [s["name"] for s in result],
            ["Movie.2016.2160p", "Movie.2026.720p"],
        )

    def test_dolby_audio_sort_still_respects_tv_year_tier(self):
        self.settings["source.prefer.dolby.audio"] = "true"
        srcs = [
            _make_source("Reboot.2016.S01E01.2160p", quality="4K", size=9.0, info="ATMOS"),
            _make_source("Reboot.2026.S01E01.1080p", quality="1080p", size=3.0, info="AAC"),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle="Reboot", year="2026")
        self.assertEqual(
            [s["name"] for s in result],
            ["Reboot.2026.S01E01.1080p", "Reboot.2016.S01E01.2160p"],
        )

    def test_codec_and_hdr_priority_preserves_tv_year_tier(self):
        self.settings["source.prioritize.av1"] = "true"
        self.settings["source.prioritize.hevc"] = "true"
        self.settings["source.prioritize.hdrdv"] = "true"
        srcs = [
            _make_source("Reboot.2016.S01E01.2160p", quality="4K", size=9.0, info="AV1 / HEVC / DOLBY-VISION / HDR "),
            _make_source("Reboot.2026.S01E01.1080p", quality="1080p", size=3.0, info="H264"),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle="Reboot", year="2026")
        self.assertEqual(
            [s["name"] for s in result],
            ["Reboot.2026.S01E01.1080p", "Reboot.2016.S01E01.2160p"],
        )


if __name__ == "__main__":
    unittest.main()
