import ast
import os
import sys
import types
import unittest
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


class TestResilientSession(unittest.TestCase):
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


if __name__ == '__main__':
	unittest.main()
