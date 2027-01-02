"""Defer HTTP imports and pools until a cached browse actually needs a request."""
from importlib import import_module
from threading import Lock
import time


class LazyModule:
	def __init__(self, name):
		self._name = name

	def __getattr__(self, name):
		return getattr(import_module(self._name), name)


requests = LazyModule('requests')


def HTTPAdapter(*args, **kwargs):
	return import_module('requests.adapters').HTTPAdapter(*args, **kwargs)


_resilient_session_cls = None
_resilient_cls_lock = Lock()


def _boottime():
	if hasattr(time, 'CLOCK_BOOTTIME'):
		try:
			return time.clock_gettime(time.CLOCK_BOOTTIME)
		except OSError:
			pass
	return time.monotonic()


def _get_resilient_session_cls():
	global _resilient_session_cls
	if _resilient_session_cls is None:
		with _resilient_cls_lock:
			if _resilient_session_cls is None:
				base_session = import_module('requests').Session
				req_exc = import_module('requests.exceptions')

				class _ResilientSession(base_session):
					"""requests.Session subclass that flushes idle pools and retries once on stale sockets."""

					def __init__(self, idle_reset_sec=60.0):
						super().__init__()
						self._idle_reset_sec = float(idle_reset_sec)
						self._last_activity = 0.0
						self._pool_gen = 0
						self._in_flight = 0
						self._activity_lock = Lock()

					def _flush_pool_once(self, seen_gen):
						with self._activity_lock:
							if self._pool_gen == seen_gen:
								self.close()
								self._pool_gen += 1

					def request(self, method, url, **kwargs):
						retry_stale = kwargs.pop('retry_stale', None)
						with self._activity_lock:
							now = _boottime()
							if (
								self._in_flight == 0
								and self._last_activity > 0
								and (now - self._last_activity) >= self._idle_reset_sec
							):
								self.close()
								self._pool_gen += 1
							self._last_activity = now
							self._in_flight += 1
							gen = self._pool_gen

						can_retry = (
							method.upper() in ('GET', 'HEAD', 'OPTIONS')
							if retry_stale is None
							else bool(retry_stale)
						)
						try:
							return super().request(method, url, **kwargs)
						except req_exc.ConnectionError as exc:
							if (
								isinstance(exc, req_exc.Timeout)
								or kwargs.get('files')
								or 'NameResolutionError' in repr(exc)
							):
								raise
							self._flush_pool_once(gen)
							if not can_retry:
								raise
							return super().request(method, url, **kwargs)
						finally:
							with self._activity_lock:
								self._in_flight = max(0, self._in_flight - 1)
								self._last_activity = _boottime()

				_resilient_session_cls = _ResilientSession
	return _resilient_session_cls


def ResilientSession(*args, **kwargs):
	return _get_resilient_session_cls()(*args, **kwargs)


def make_debrid_session(prefixes=('http://', 'https://'), retry_options=None, pool_maxsize=100, idle_reset_sec=60.0):
	session = ResilientSession(idle_reset_sec=idle_reset_sec)
	try:
		if retry_options is not None:
			retry = import_module('urllib3.util.retry').Retry(**retry_options)
			adapter_kwargs = {'max_retries': retry, 'pool_maxsize': pool_maxsize}
		else:
			adapter_kwargs = {'pool_maxsize': pool_maxsize}
		for prefix in prefixes:
			session.mount(prefix, HTTPAdapter(**adapter_kwargs))
	except BaseException:
		session.close()
		raise
	return session


class LazySession:
	def __init__(self, retry_options=None, prefixes=('http://', 'https://'), pool_maxsize=100, idle_reset_sec=60.0):
		self._session = None
		self._lock = Lock()
		self._headers = {}
		self._retry_options = retry_options
		self._prefixes = tuple(prefixes)
		self._pool_maxsize = pool_maxsize
		self._idle_reset_sec = idle_reset_sec

	def _ready(self):
		if self._session is None:
			with self._lock:
				if self._session is None:
					session = make_debrid_session(
						prefixes=self._prefixes,
						retry_options=self._retry_options,
						pool_maxsize=self._pool_maxsize,
						idle_reset_sec=self._idle_reset_sec,
					)
					session.headers.update(self._headers)
					self._session = session
		return self._session

	@property
	def headers(self):
		return self._headers if self._session is None else self._session.headers

	@headers.setter
	def headers(self, value):
		if self._session is None: self._headers = value
		else: self._session.headers = value

	def close(self):
		if self._session is not None: return self._session.close()

	def __getattr__(self, name):
		return getattr(self._ready(), name)

	def __enter__(self):
		self._ready().__enter__()
		return self

	def __exit__(self, *args):
		return self._ready().__exit__(*args)
