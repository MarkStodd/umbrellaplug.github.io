# -*- coding: utf-8 -*-
"""
	Umbrella Add-on — Lazy module proxies & fast setting checks.

	Avoids eagerly importing unused tracker services, sync databases, HTTP
	clients, and indexers on every cold Kodi plugin invocation.
"""

from importlib import import_module
from threading import Lock
from resources.lib.modules import control

_getSetting = control.setting


class LazyModule:
	"""Transparent, thread-safe lazy proxy for a Python module.

	Optional ``fast`` functions answer cheap setting-only queries (e.g.
	``get*CredentialsInfo``) without importing the underlying module at all.
	Any other attribute access loads the real module on demand.
	"""
	__slots__ = ('_name', '_mod', '_fast', '_lock')

	def __init__(self, name, fast=None):
		object.__setattr__(self, '_name', name)
		object.__setattr__(self, '_mod', None)
		object.__setattr__(self, '_fast', fast or {})
		object.__setattr__(self, '_lock', Lock())

	def _load(self):
		mod = object.__getattribute__(self, '_mod')
		if mod is None:
			with object.__getattribute__(self, '_lock'):
				mod = object.__getattribute__(self, '_mod')
				if mod is None:
					mod = import_module(object.__getattribute__(self, '_name'))
					object.__setattr__(self, '_mod', mod)
		return mod

	def __getattr__(self, attr):
		fast = object.__getattribute__(self, '_fast')
		if attr in fast:
			return fast[attr]
		return getattr(self._load(), attr)

	def __setattr__(self, attr, value):
		setattr(self._load(), attr, value)

	def __repr__(self):
		return '<LazyModule %r>' % (object.__getattribute__(self, '_name'),)


def lazy_callable(module_name, attr_name):
	"""Return a thread-safe factory that lazily imports module_name.attr_name on first call."""
	cached = [None]
	lock = Lock()

	def _factory(*args, **kwargs):
		target = cached[0]
		if target is None:
			with lock:
				target = cached[0]
				if target is None:
					mod = import_module(module_name)
					target = getattr(mod, attr_name)
					cached[0] = target
		return target(*args, **kwargs)

	_factory.__name__ = attr_name
	return _factory


# ---- Fast setting-only helpers (exact parity with each service module) ----

def _trakt_credentials():
	username = _getSetting('trakt.user.name').strip()
	token = _getSetting('trakt.user.token')
	refresh = _getSetting('trakt.refreshtoken')
	return bool(username and token and refresh)


def _trakt_indicators():
	return _getSetting('indicators.alt') == '1'


def _trakt_readonly():
	return _getSetting('trakt.readonly') == 'true'


def _simkl_credentials():
	return _getSetting('simkltoken') != ''


def _simkl_indicators():
	return _getSetting('indicators.alt') == '2'


def _mdblist_credentials():
	return bool(_getSetting('mdblist.token'))


def _mdblist_indicators():
	return _getSetting('indicators.alt') == '3'


def _custom_base_url():
	url = _getSetting('custom.baseurl').strip()
	if url and not url.startswith(('http://', 'https://')):
		url = 'https://' + url
	return url.rstrip('/')


def _custom_service_name():
	name = _getSetting('custom.servicename').strip()
	return name if name else 'Custom'


def _custom_credentials():
	if _getSetting('dev.enable.custom') != 'true':
		return False
	username = _getSetting('custom.user.name').strip()
	token = _getSetting('custom.user.token')
	return bool(_custom_base_url() and username and token)


def _custom_indicators():
	if _getSetting('dev.enable.custom') != 'true':
		return False
	return _getSetting('indicators.alt') == '4'


def _floppy_base_url():
	url = _getSetting('floppy.baseurl').strip()
	if url and not url.startswith(('http://', 'https://')):
		url = 'https://' + url
	url = url.rstrip('/')
	if url and not url.endswith('/api/v1'):
		url = url + '/api/v1'
	return url


def _floppy_credentials():
	return bool(_floppy_base_url() and _getSetting('floppy.token'))


def _floppy_indicators():
	return _getSetting('indicators.alt') == '5'


def _floppy_readonly():
	return _getSetting('floppy.readonly') == 'true'


def _scrob_base_url():
	url = _getSetting('scrob.baseurl').strip()
	if url and not url.startswith(('http://', 'https://')):
		url = 'https://' + url
	url = url.rstrip('/')
	if url and not url.endswith('/api/proxy'):
		url = url + '/api/proxy'
	return url


def _scrob_credentials():
	return bool(_scrob_base_url() and (
		_getSetting('scrob.refreshtoken') or _getSetting('scrob.accesstoken') or _getSetting('scrob.apikey')
	))


def _scrob_indicators():
	return _getSetting('indicators.alt') == '6'


def _punchplay_credentials():
	if not (_getSetting('punchplay.accesstoken') and _getSetting('punchplay.isauthed') == 'true'):
		return False
	return punchplay._load().getPunchPlayCredentialsInfo()


def _punchplay_indicators():
	if _getSetting('indicators.alt') != '7':
		return False
	return _punchplay_credentials()


def _tmdb4_credentials():
	return bool(_getSetting('tmdb.v4.accesstoken') and _getSetting('tmdb.v4.accountid'))


# ---- Shared lazy proxies ----

trakt = LazyModule('resources.lib.modules.trakt', {
	'getTraktCredentialsInfo': _trakt_credentials,
	'getTraktIndicatorsInfo': _trakt_indicators,
	'isReadOnly': _trakt_readonly,
})
simkl = LazyModule('resources.lib.modules.simkl', {
	'getSimKLCredentialsInfo': _simkl_credentials,
	'getSimKLIndicatorsInfo': _simkl_indicators,
})
mdblist = LazyModule('resources.lib.modules.mdblist', {
	'getMDBListCredentialsInfo': _mdblist_credentials,
	'getMDBListIndicatorsInfo': _mdblist_indicators,
})
customtrakt = LazyModule('resources.lib.modules.customtrakt', {
	'customBaseUrl': _custom_base_url,
	'getCustomServiceName': _custom_service_name,
	'getCustomCredentialsInfo': _custom_credentials,
	'getCustomIndicatorsInfo': _custom_indicators,
})
floppy = LazyModule('resources.lib.modules.floppy', {
	'floppyBaseUrl': _floppy_base_url,
	'getFloppyCredentialsInfo': _floppy_credentials,
	'getFloppyIndicatorsInfo': _floppy_indicators,
	'isReadOnly': _floppy_readonly,
})
scrob = LazyModule('resources.lib.modules.scrob', {
	'scrobBaseUrl': _scrob_base_url,
	'getScrobCredentialsInfo': _scrob_credentials,
	'getScrobWriteCredentialsInfo': _scrob_credentials,
	'getScrobIndicatorsInfo': _scrob_indicators,
})
punchplay = LazyModule('resources.lib.modules.punchplay', {
	'getPunchPlayCredentialsInfo': _punchplay_credentials,
	'getPunchPlayWriteCredentialsInfo': _punchplay_credentials,
	'getPunchPlayIndicatorsInfo': _punchplay_indicators,
})
tmdb4 = LazyModule('resources.lib.modules.tmdb4', {
	'getTMDbV4CredentialsInfo': _tmdb4_credentials,
})

client = LazyModule('resources.lib.modules.client')
tools = LazyModule('resources.lib.modules.tools')
metacache = LazyModule('resources.lib.database.metacache')
fanarttv_cache = LazyModule('resources.lib.database.fanarttv_cache')
traktsync = LazyModule('resources.lib.database.traktsync')
simklsync = LazyModule('resources.lib.database.simklsync')
customtraktsync = LazyModule('resources.lib.database.customtraktsync')
floppysync = LazyModule('resources.lib.database.floppysync')
scrobsync = LazyModule('resources.lib.database.scrobsync')
punchplaysync = LazyModule('resources.lib.database.punchplaysync')
mdbsync = LazyModule('resources.lib.database.mdbsync')

tmdb_tvshows = lazy_callable('resources.lib.indexers.tmdb', 'TVshows')
tmdb_movies = lazy_callable('resources.lib.indexers.tmdb', 'Movies')
FanartTv = lazy_callable('resources.lib.indexers.fanarttv', 'FanartTv')
