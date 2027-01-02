# -*- coding: utf-8 -*-
"""
	Umbrella Add-on — Adaptive Scraper Health, Scoring & Circuit Breaker

	Tracks transport reliability, EWMA latency, and yield for external scrapers,
	sin-binning slow or dead providers with exponential backoff and probing them
	quietly in the background when Kodi is idle.
"""

from contextlib import contextmanager
from datetime import datetime
import hashlib
import os as _os
import random
import re
import socket
from sqlite3 import dbapi2 as db
import threading
from time import time

# States
STATE_PREFERRED = 'PREFERRED'
STATE_ACTIVE = 'ACTIVE'
STATE_SIN_BINNED = 'SIN_BINNED'
STATE_DEAD = 'DEAD'
STATE_HALF_OPEN = 'HALF_OPEN'

# Outcome codes
OUTCOME_FAST_OK = 'FAST_OK'
OUTCOME_MODERATE_OK = 'MODERATE_OK'
OUTCOME_SLOW_OK = 'SLOW_OK'
OUTCOME_UNVERIFIED_EMPTY = 'UNVERIFIED_EMPTY'
OUTCOME_RATE_LIMITED = 'RATE_LIMITED'
OUTCOME_TIMEOUT = 'TIMEOUT'
OUTCOME_ERROR = 'ERROR'
OUTCOME_HARD_DEAD = 'HARD_DEAD'

FAILURE_OUTCOMES = frozenset((
	OUTCOME_RATE_LIMITED,
	OUTCOME_TIMEOUT,
	OUTCOME_ERROR,
	OUTCOME_HARD_DEAD,
))

CLEAN_OUTCOMES = frozenset((
	OUTCOME_FAST_OK,
	OUTCOME_MODERATE_OK,
	OUTCOME_SLOW_OK,
))

# Scoring & decay constants
BASELINE_SCORE = 70.0
DEFAULT_SCORE = 70.0
EWMA_ALPHA = 0.25
FAST_THRESHOLD_MS = 1500.0
MODERATE_THRESHOLD_MS = 4000.0
YIELD_MIN_QUERIES = 20
ZOMBIE_MIN_QUERIES = 30
OUTAGE_GUARD_RATIO = 0.60
OUTAGE_GUARD_MIN_HEALTHY = 4

# Default settings (used when Kodi settings are absent or in unit tests)
DEFAULT_HALFLIFE_HOURS = 168.0       # 7 days
DEFAULT_SINBIN_MAX_HOURS = 72.0      # 3 days
DEFAULT_DEAD_MAX_HOURS = 168.0       # 7 days
DEFAULT_STALE_CHECK_HOURS = 12.0     # 12 hours
DEFAULT_T1_GRACE_MS = 2500

# Exponential backoff ladders (in hours), clamped by user settings
SINBIN_BACKOFF_HOURS = (1.0, 4.0, 12.0, 24.0, 48.0, 72.0, 168.0, 336.0)
DEAD_BACKOFF_HOURS = (12.0, 48.0, 96.0, 168.0, 336.0, 720.0)
RATELIMIT_BACKOFF_HOURS = (0.5, 2.0, 6.0, 12.0, 24.0)

# Curated evergreen fallback canaries (universally seeded, clean titles)
EVERGREEN_MOVIE_CANARIES = (
	{'title': 'The Matrix', 'year': '1999', 'imdb': 'tt0133093', 'aliases': []},
	{'title': 'The Dark Knight', 'year': '2008', 'imdb': 'tt0468569', 'aliases': []},
	{'title': 'Inception', 'year': '2010', 'imdb': 'tt1375666', 'aliases': []},
	{'title': 'Interstellar', 'year': '2014', 'imdb': 'tt0816692', 'aliases': []},
	{'title': 'Mad Max: Fury Road', 'year': '2015', 'imdb': 'tt1392190', 'aliases': []},
	{'title': 'Arrival', 'year': '2016', 'imdb': 'tt2543164', 'aliases': []},
	{'title': 'Parasite', 'year': '2019', 'imdb': 'tt6751668', 'aliases': []},
	{'title': 'Dune', 'year': '2021', 'imdb': 'tt1160419', 'aliases': []},
	{'title': 'Top Gun: Maverick', 'year': '2022', 'imdb': 'tt1745960', 'aliases': []},
	{'title': 'Oppenheimer', 'year': '2023', 'imdb': 'tt15398776', 'aliases': []},
)

EVERGREEN_EPISODE_CANARIES = (
	{'title': 'Pilot', 'tvshowtitle': 'Breaking Bad', 'year': '2008', 'imdb': 'tt0903747', 'tvdb': '81189', 'season': '1', 'episode': '1', 'premiered': '2008-01-20', 'aliases': []},
	{'title': 'Winter Is Coming', 'tvshowtitle': 'Game of Thrones', 'year': '2011', 'imdb': 'tt0944947', 'tvdb': '121361', 'season': '1', 'episode': '1', 'premiered': '2011-04-17', 'aliases': []},
	{'title': 'The Vanishing of Will Byers', 'tvshowtitle': 'Stranger Things', 'year': '2016', 'imdb': 'tt4574334', 'tvdb': '305288', 'season': '1', 'episode': '1', 'premiered': '2016-07-15', 'aliases': []},
	{'title': 'Chapter 1: The Mandalorian', 'tvshowtitle': 'The Mandalorian', 'year': '2019', 'imdb': 'tt8111088', 'tvdb': '361753', 'season': '1', 'episode': '1', 'premiered': '2019-11-12', 'aliases': []},
	{'title': 'Good News About Hell', 'tvshowtitle': 'Severance', 'year': '2022', 'imdb': 'tt11280740', 'tvdb': '371980', 'season': '1', 'episode': '1', 'premiered': '2022-02-18', 'aliases': []},
	{'title': 'When You\'re Lost in the Darkness', 'tvshowtitle': 'The Last of Us', 'year': '2023', 'imdb': 'tt3581920', 'tvdb': '392256', 'season': '1', 'episode': '1', 'premiered': '2023-01-15', 'aliases': []},
)

# Module-level state (reuselanguageinvoker safe — no persistent DB connections)
_wal_initialized = {}
_http_hook_lock = threading.Lock()
_http_hook_installed = False
_thread_obs = threading.local()
_last_bg_probe_ts = 0.0
_bg_probe_lock = threading.Lock()

_SCHEMA_SQL = '''
CREATE TABLE IF NOT EXISTS scraper_health (
	provider_id       TEXT PRIMARY KEY,
	score             REAL NOT NULL DEFAULT 70.0,
	ewma_ms           REAL NOT NULL DEFAULT 0.0,
	state             TEXT NOT NULL DEFAULT 'ACTIVE',
	consecutive_fails INTEGER NOT NULL DEFAULT 0,
	clean_streak      INTEGER NOT NULL DEFAULT 0,
	trip_count        INTEGER NOT NULL DEFAULT 0,
	cooldown_until    REAL NOT NULL DEFAULT 0.0,
	last_updated_ts   REAL NOT NULL DEFAULT 0.0,
	last_ok_ts        REAL NOT NULL DEFAULT 0.0,
	last_probe_ts     REAL NOT NULL DEFAULT 0.0,
	queries           INTEGER NOT NULL DEFAULT 0,
	hits              INTEGER NOT NULL DEFAULT 0,
	last_error        TEXT NOT NULL DEFAULT '',
	override          TEXT NOT NULL DEFAULT ''
);
'''

_UPSERT_SQL = '''
INSERT INTO scraper_health (
	provider_id, score, ewma_ms, state, consecutive_fails, clean_streak,
	trip_count, cooldown_until, last_updated_ts, last_ok_ts, last_probe_ts,
	queries, hits, last_error, override
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(provider_id) DO UPDATE SET
	score             = excluded.score,
	ewma_ms           = excluded.ewma_ms,
	state             = excluded.state,
	consecutive_fails = excluded.consecutive_fails,
	clean_streak      = excluded.clean_streak,
	trip_count        = excluded.trip_count,
	cooldown_until    = excluded.cooldown_until,
	last_updated_ts   = excluded.last_updated_ts,
	last_ok_ts        = excluded.last_ok_ts,
	last_probe_ts     = excluded.last_probe_ts,
	queries           = excluded.queries,
	hits              = excluded.hits,
	last_error        = excluded.last_error,
	override          = excluded.override
'''

_CF_MARKERS = (
	'just a moment',
	'cf-browser-verification',
	'checking your browser',
	'attention required! | cloudflare',
	'cf-chl-bypass',
	'_cf_chl_opt',
)

_HARD_DEAD_STATUSES = frozenset((410, 520, 521, 522, 523, 524, 525, 526))


# ---------------------------------------------------------------------------
# Settings helpers
# ---------------------------------------------------------------------------

def _get_setting(key, default=''):
	try:
		from resources.lib.modules import control
		val = control.setting(key)
		return default if val in (None, '') else val
	except Exception:
		return default


def _get_float_setting(key, default):
	try:
		return float(_get_setting(key, str(default)))
	except (TypeError, ValueError):
		return float(default)


def _get_int_setting(key, default):
	try:
		return int(float(_get_setting(key, str(default))))
	except (TypeError, ValueError):
		return int(default)


def is_enabled():
	return _get_setting('scraper.health.enabled', 'false') == 'true'


def is_tiered_enabled():
	return is_enabled() and _get_setting('scraper.health.tiered', 'false') == 'true'


def is_bg_probes_enabled():
	return is_enabled() and _get_setting('scraper.health.bg_probes', 'true') == 'true'


def get_config():
	return {
		'enabled': is_enabled(),
		'tiered': is_tiered_enabled(),
		'bg_probes': is_bg_probes_enabled(),
		't1_grace_ms': max(500, _get_int_setting('scraper.health.t1_grace_ms', DEFAULT_T1_GRACE_MS)),
		'halflife_hours': max(1.0, _get_float_setting('scraper.health.halflife_hours', DEFAULT_HALFLIFE_HOURS)),
		'sinbin_max_hours': max(1.0, _get_float_setting('scraper.health.sinbin_max_hours', DEFAULT_SINBIN_MAX_HOURS)),
		'dead_max_hours': max(1.0, _get_float_setting('scraper.health.dead_max_hours', DEFAULT_DEAD_MAX_HOURS)),
		'stale_check_hours': max(0.0, _get_float_setting('scraper.health.stale_check_hours', DEFAULT_STALE_CHECK_HOURS)),
	}


# ---------------------------------------------------------------------------
# Provider ID normalization
# ---------------------------------------------------------------------------

def make_provider_id(name, origin='external'):
	clean_name = re.sub(r'\s+', '_', str(name or '').strip().lower())
	clean_origin = str(origin or 'external').strip().lower()
	if clean_origin not in ('external', 'internal', 'cloud'):
		clean_origin = 'external'
	return '%s.%s' % (clean_origin, clean_name)


def is_managed_provider(provider_id):
	"""Only external scrapers are auto-scored/sin-binned; user cloud & personal internal scrapers stay exempt."""
	return str(provider_id or '').startswith('external.')


def display_name(provider_id):
	pid = str(provider_id or '')
	if '.' in pid:
		return pid.split('.', 1)[1]
	return pid


# ---------------------------------------------------------------------------
# SQLite persistence (short-lived connections, WAL mode, reuselanguageinvoker safe)
# ---------------------------------------------------------------------------

def _default_db_path():
	from resources.lib.modules import control
	return control.scraperHealthFile


def _file_sig(path):
	try:
		st = _os.stat(path)
		return st.st_ino if st.st_ino else (0, st.st_mtime_ns)
	except OSError:
		return None


def _dict_factory(cursor, row):
	return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}


def get_connection(db_path=None):
	path = db_path or _default_db_path()
	parent = _os.path.dirname(path)
	if parent and not _os.path.exists(parent):
		try:
			_os.makedirs(parent, exist_ok=True)
		except OSError:
			pass
	sig = _file_sig(path)
	dbcon = db.connect(path, timeout=10)
	if not sig or _wal_initialized.get(path) != sig:
		try:
			row = dbcon.execute('PRAGMA journal_mode = WAL').fetchone()
			if row and str(row[0]).lower() == 'wal':
				new_sig = _file_sig(path)
				if new_sig:
					_wal_initialized[path] = new_sig
		except Exception:
			pass
	try:
		dbcon.execute('PRAGMA synchronous = NORMAL')
		dbcon.execute('PRAGMA temp_store = memory')
		dbcon.execute('PRAGMA busy_timeout = 5000')
	except Exception:
		pass
	dbcon.row_factory = _dict_factory
	return dbcon


def _ensure_schema(dbcon):
	dbcon.execute(_SCHEMA_SQL)
	# Forward-compatible column guard if upgrading from an older schema
	existing = {row['name'] for row in dbcon.execute('PRAGMA table_info(scraper_health)').fetchall()}
	if 'clean_streak' not in existing:
		dbcon.execute('ALTER TABLE scraper_health ADD COLUMN clean_streak INTEGER NOT NULL DEFAULT 0')
	if 'override' not in existing:
		dbcon.execute("ALTER TABLE scraper_health ADD COLUMN override TEXT NOT NULL DEFAULT ''")


def new_record(provider_id):
	return {
		'provider_id': provider_id,
		'score': DEFAULT_SCORE,
		'ewma_ms': 0.0,
		'state': STATE_ACTIVE,
		'consecutive_fails': 0,
		'clean_streak': 0,
		'trip_count': 0,
		'cooldown_until': 0.0,
		'last_updated_ts': 0.0,
		'last_ok_ts': 0.0,
		'last_probe_ts': 0.0,
		'queries': 0,
		'hits': 0,
		'last_error': '',
		'override': '',
	}


def load_all(db_path=None):
	dbcon = None
	try:
		dbcon = get_connection(db_path=db_path)
		_ensure_schema(dbcon)
		rows = dbcon.execute('SELECT * FROM scraper_health').fetchall()
		return {row['provider_id']: dict(row) for row in rows}
	except Exception:
		try:
			from resources.lib.modules import log_utils
			log_utils.error()
		except Exception:
			pass
		return {}
	finally:
		if dbcon is not None:
			try:
				dbcon.close()
			except Exception:
				pass


def commit_batch(records, db_path=None):
	if not records:
		return True
	dbcon = None
	try:
		dbcon = get_connection(db_path=db_path)
		_ensure_schema(dbcon)
		params = [
			(
				r['provider_id'],
				float(r.get('score', DEFAULT_SCORE)),
				float(r.get('ewma_ms', 0.0)),
				str(r.get('state', STATE_ACTIVE)),
				int(r.get('consecutive_fails', 0)),
				int(r.get('clean_streak', 0)),
				int(r.get('trip_count', 0)),
				float(r.get('cooldown_until', 0.0)),
				float(r.get('last_updated_ts', 0.0)),
				float(r.get('last_ok_ts', 0.0)),
				float(r.get('last_probe_ts', 0.0)),
				int(r.get('queries', 0)),
				int(r.get('hits', 0)),
				str(r.get('last_error', '') or '')[:160],
				str(r.get('override', '') or ''),
			)
			for r in records
		]
		with dbcon:
			dbcon.executemany(_UPSERT_SQL, params)
		return True
	except Exception:
		try:
			from resources.lib.modules import log_utils
			log_utils.error()
		except Exception:
			pass
		return False
	finally:
		if dbcon is not None:
			try:
				dbcon.close()
			except Exception:
				pass


def reset_all(db_path=None):
	dbcon = None
	try:
		dbcon = get_connection(db_path=db_path)
		_ensure_schema(dbcon)
		with dbcon:
			dbcon.execute('DELETE FROM scraper_health')
		return True
	except Exception:
		try:
			from resources.lib.modules import log_utils
			log_utils.error()
		except Exception:
			pass
		return False
	finally:
		if dbcon is not None:
			try:
				dbcon.close()
			except Exception:
				pass


def reset_provider(provider_id, db_path=None):
	dbcon = None
	try:
		dbcon = get_connection(db_path=db_path)
		_ensure_schema(dbcon)
		with dbcon:
			dbcon.execute('DELETE FROM scraper_health WHERE provider_id = ?', (provider_id,))
		return True
	except Exception:
		return False
	finally:
		if dbcon is not None:
			try:
				dbcon.close()
			except Exception:
				pass


def set_override(provider_id, override_value, db_path=None):
	override_value = override_value if override_value in ('', 'pin', 'exclude') else ''
	health_map = load_all(db_path=db_path)
	rec = dict(health_map.get(provider_id) or new_record(provider_id))
	rec['override'] = override_value
	rec['last_updated_ts'] = time()
	return commit_batch([rec], db_path=db_path)


# ---------------------------------------------------------------------------
# Thread-local HTTP outcome observer (captures swallowed errors in black-box scrapers)
# ---------------------------------------------------------------------------

class _ObservedCall:
	__slots__ = (
		'provider_id', 'statuses', 'saw_2xx', 'rate_limited',
		'hard_dead', 'timeout_error', 'conn_error', 'last_error',
	)

	def __init__(self, provider_id):
		self.provider_id = provider_id
		self.statuses = []
		self.saw_2xx = False
		self.rate_limited = False
		self.hard_dead = False
		self.timeout_error = False
		self.conn_error = False
		self.last_error = ''

	def record_response(self, status_code, headers=None, body_snippet=''):
		try:
			code = int(status_code)
		except (TypeError, ValueError):
			return
		self.statuses.append(code)
		if 200 <= code < 300:
			self.saw_2xx = True
			return
		if code == 429:
			self.rate_limited = True
			self.last_error = 'HTTP 429 (Rate limit)'
			return
		if code in _HARD_DEAD_STATUSES:
			self.hard_dead = True
			self.last_error = 'HTTP %d' % code
			return
		if code == 403:
			if _looks_like_cloudflare(headers, body_snippet):
				self.hard_dead = True
				self.last_error = 'HTTP 403 (Cloudflare)'
			else:
				self.conn_error = True
				self.last_error = 'HTTP 403 (Forbidden)'
			return
		if code == 503 and _looks_like_cloudflare(headers, body_snippet):
			self.hard_dead = True
			self.last_error = 'HTTP 503 (Cloudflare)'
			return
		if code >= 500:
			self.conn_error = True
			self.last_error = 'HTTP %d' % code

	def record_exception(self, exc):
		exc_type = type(exc).__name__
		msg = str(exc or '')
		low = msg.lower()
		if _is_dns_error(exc, low):
			self.hard_dead = True
			self.last_error = 'DNS error'
		elif _is_timeout_error(exc, exc_type, low):
			self.timeout_error = True
			self.last_error = 'Timeout'
		else:
			self.conn_error = True
			self.last_error = '%s: %s' % (exc_type, msg[:80]) if msg else exc_type


def _looks_like_cloudflare(headers, body_snippet):
	hdrs = {}
	if headers:
		try:
			hdrs = {str(k).lower(): str(v).lower() for k, v in headers.items()}
		except Exception:
			hdrs = {}
	if hdrs.get('cf-mitigated') == 'challenge':
		return True
	server = hdrs.get('server', '')
	has_cf_hdr = ('cloudflare' in server) or ('cf-ray' in hdrs)
	low_body = str(body_snippet or '')[:2048].lower()
	if any(marker in low_body for marker in _CF_MARKERS):
		return True
	return has_cf_hdr and ('challenge' in low_body or 'captcha' in low_body or 'ray id' in low_body)


def _is_dns_error(exc, low_msg):
	if isinstance(exc, socket.gaierror):
		return True
	cur = exc
	for _ in range(5):
		if cur is None:
			break
		if isinstance(cur, socket.gaierror):
			return True
		name = type(cur).__name__
		if 'NameResolutionError' in name or 'gaierror' in name:
			return True
		cur = getattr(cur, '__cause__', None) or getattr(cur, '__context__', None) or (
			cur.args[0] if getattr(cur, 'args', None) and isinstance(cur.args[0], BaseException) else None
		)
	return any(tok in low_msg for tok in (
		'getaddrinfo failed',
		'name or service not known',
		'nodename nor servname',
		'failed to resolve',
		'temporary failure in name resolution',
		'nxdomain',
	))


def _is_timeout_error(exc, exc_type, low_msg):
	if isinstance(exc, (TimeoutError, socket.timeout)):
		return True
	if 'timeout' in exc_type.lower() or 'timed out' in low_msg:
		return True
	return False


def install_http_observer():
	"""Idempotently wrap requests.Session.send and urllib OpenerDirector.open with a zero-overhead thread-local check."""
	global _http_hook_installed
	if _http_hook_installed:
		return
	with _http_hook_lock:
		if _http_hook_installed:
			return
		try:
			import requests
			orig_send = requests.Session.send
			if not getattr(orig_send, '_umbrella_health_wrapped', False):
				def _wrapped_send(session, request, **kwargs):
					obs = getattr(_thread_obs, 'current', None)
					if obs is None:
						return orig_send(session, request, **kwargs)
					try:
						resp = orig_send(session, request, **kwargs)
						snippet = ''
						if resp is not None and getattr(resp, 'status_code', 200) in (403, 503):
							try:
								if not kwargs.get('stream'):
									cl_raw = (getattr(resp, 'headers', None) or {}).get('Content-Length')
									cl_ok = cl_raw is not None and int(cl_raw) <= 65536
									if cl_ok or getattr(resp, '_content', False):
										snippet = (resp.content or b'')[:2048].decode('utf-8', 'ignore')
							except Exception:
								snippet = ''
						if resp is not None:
							obs.record_response(resp.status_code, getattr(resp, 'headers', None), snippet)
						return resp
					except Exception as exc:
						obs.record_exception(exc)
						raise
				_wrapped_send._umbrella_health_wrapped = True
				requests.Session.send = _wrapped_send
		except Exception:
			pass

		try:
			import urllib.request
			import urllib.error
			orig_open = urllib.request.OpenerDirector.open
			if not getattr(orig_open, '_umbrella_health_wrapped', False):
				def _wrapped_open(opener, fullurl, data=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT):
					obs = getattr(_thread_obs, 'current', None)
					if obs is None:
						return orig_open(opener, fullurl, data=data, timeout=timeout)
					try:
						resp = orig_open(opener, fullurl, data=data, timeout=timeout)
						code = getattr(resp, 'status', None) or getattr(resp, 'code', None)
						if code is not None:
							obs.record_response(code, getattr(resp, 'headers', None))
						return resp
					except urllib.error.HTTPError as exc:
						obs.record_response(exc.code, getattr(exc, 'headers', None))
						raise
					except BaseException as exc:
						obs.record_exception(exc)
						raise
				_wrapped_open._umbrella_health_wrapped = True
				urllib.request.OpenerDirector.open = _wrapped_open
		except Exception:
			pass

		_http_hook_installed = True


@contextmanager
def observe_provider(provider_id):
	"""Context manager capturing HTTP status codes & network exceptions on the current thread."""
	install_http_observer()
	obs = _ObservedCall(provider_id)
	prev = getattr(_thread_obs, 'current', None)
	_thread_obs.current = obs
	try:
		yield obs
	finally:
		_thread_obs.current = prev


def classify_call_outcome(elapsed_ms, result_count, obs=None, raised_exc=None):
	"""
	Determine canonical (outcome_code, error_message) from wall time, result count,
	HTTP observer telemetry, and any uncaught exception.
	"""
	if raised_exc is not None:
		low = str(raised_exc or '').lower()
		exc_type = type(raised_exc).__name__
		if _is_dns_error(raised_exc, low):
			return OUTCOME_HARD_DEAD, 'DNS error'
		if _is_timeout_error(raised_exc, exc_type, low):
			return OUTCOME_TIMEOUT, 'Timeout'
		return OUTCOME_ERROR, '%s: %s' % (exc_type, str(raised_exc)[:80])

	# If actual results were returned, the scraper succeeded (even if an earlier mirror failed)
	if result_count and result_count > 0:
		if elapsed_ms < FAST_THRESHOLD_MS:
			return OUTCOME_FAST_OK, ''
		if elapsed_ms <= MODERATE_THRESHOLD_MS:
			return OUTCOME_MODERATE_OK, ''
		return OUTCOME_SLOW_OK, ''

	# 0 results — rely on observed HTTP/network telemetry if available
	if obs is not None:
		if obs.saw_2xx:
			if elapsed_ms < FAST_THRESHOLD_MS:
				return OUTCOME_FAST_OK, ''
			if elapsed_ms <= MODERATE_THRESHOLD_MS:
				return OUTCOME_MODERATE_OK, ''
			return OUTCOME_SLOW_OK, ''
		if obs.hard_dead:
			return OUTCOME_HARD_DEAD, obs.last_error or 'Hard dead'
		if obs.rate_limited:
			return OUTCOME_RATE_LIMITED, obs.last_error or 'HTTP 429'
		if obs.timeout_error:
			return OUTCOME_TIMEOUT, obs.last_error or 'Timeout'
		if obs.conn_error:
			return OUTCOME_ERROR, obs.last_error or 'Network error'

	# No results and no HTTP telemetry captured — do not falsely reward or penalize
	if elapsed_ms > MODERATE_THRESHOLD_MS:
		return OUTCOME_SLOW_OK, ''
	return OUTCOME_UNVERIFIED_EMPTY, ''


# ---------------------------------------------------------------------------
# Scoring, Half-Life Decay, Backoff & State Machine
# ---------------------------------------------------------------------------

def effective_score(record, now=None, halflife_hours=None):
	"""
	Compute read-time decayed score toward BASELINE_SCORE (70.0).
	Decay applies ONLY to PREFERRED / ACTIVE providers so SIN_BINNED / DEAD
	providers never silently bypass background probing.
	"""
	stored = float(record.get('score', DEFAULT_SCORE))
	state = record.get('state', STATE_ACTIVE)
	if state in (STATE_SIN_BINNED, STATE_DEAD, STATE_HALF_OPEN):
		return stored
	last_ts = float(record.get('last_updated_ts', 0.0) or 0.0)
	if last_ts <= 0.0:
		return stored
	now_ts = time() if now is None else float(now)
	elapsed_hours = max(0.0, (now_ts - last_ts) / 3600.0)
	hl = float(halflife_hours if halflife_hours is not None else get_config()['halflife_hours'])
	if hl <= 0.0 or elapsed_hours <= 0.0:
		return stored
	decay_factor = 0.5 ** (elapsed_hours / hl)
	return BASELINE_SCORE + (stored - BASELINE_SCORE) * decay_factor


def _deterministic_jitter(provider_id, trip_count):
	"""Small deterministic ±5% jitter to prevent thundering-herd probe expiry."""
	digest = hashlib.md5(('%s:%d' % (provider_id, trip_count)).encode('utf-8')).digest()
	unit = (digest[0] / 255.0) * 2.0 - 1.0  # [-1.0, 1.0]
	return 1.0 + (0.05 * unit)


def compute_cooldown_seconds(state, trip_count, provider_id='', outcome=None, config=None):
	cfg = config or get_config()
	idx = max(0, int(trip_count) - 1)
	if outcome == OUTCOME_RATE_LIMITED:
		ladder = RATELIMIT_BACKOFF_HOURS
		cap_hours = float(cfg.get('sinbin_max_hours', DEFAULT_SINBIN_MAX_HOURS))
	elif state == STATE_DEAD:
		ladder = DEAD_BACKOFF_HOURS
		cap_hours = float(cfg.get('dead_max_hours', DEFAULT_DEAD_MAX_HOURS))
	else:
		ladder = SINBIN_BACKOFF_HOURS
		cap_hours = float(cfg.get('sinbin_max_hours', DEFAULT_SINBIN_MAX_HOURS))
	raw_hours = ladder[min(idx, len(ladder) - 1)]
	hours = min(raw_hours, cap_hours)
	jitter = _deterministic_jitter(provider_id, trip_count) if provider_id else 1.0
	return max(60.0, hours * 3600.0 * jitter)


def is_zombie_zero_yield(record):
	return int(record.get('queries', 0)) >= ZOMBIE_MIN_QUERIES and int(record.get('hits', 0)) == 0


def _update_ewma(prev_ewma, elapsed_ms):
	ms = max(0.0, float(elapsed_ms or 0.0))
	if ms <= 0.0:
		return float(prev_ewma or 0.0)
	prev = float(prev_ewma or 0.0)
	if prev <= 0.0:
		return ms
	return (EWMA_ALPHA * ms) + ((1.0 - EWMA_ALPHA) * prev)


def apply_outcome(record, outcome, elapsed_ms=0.0, result_count=0, error_msg='',
				  now=None, is_probe=False, is_initial_seed=False, config=None):
	"""
	Pure state-transition function returning an updated copy of `record`.
	Handles live scrapes, HALF_OPEN background probes, and initial unseen seeding.
	"""
	cfg = config or get_config()
	now_ts = time() if now is None else float(now)
	rec = dict(record or {})
	pid = rec['provider_id']
	prev_state = rec.get('state', STATE_ACTIVE)
	score = effective_score(rec, now=now_ts, halflife_hours=cfg.get('halflife_hours', DEFAULT_HALFLIFE_HOURS))
	ewma = float(rec.get('ewma_ms', 0.0) or 0.0)
	consec_fails = int(rec.get('consecutive_fails', 0) or 0)
	clean_streak = int(rec.get('clean_streak', 0) or 0)
	trip_count = int(rec.get('trip_count', 0) or 0)
	cooldown_until = float(rec.get('cooldown_until', 0.0) or 0.0)
	last_ok_ts = float(rec.get('last_ok_ts', 0.0) or 0.0)
	last_probe_ts = float(rec.get('last_probe_ts', 0.0) or 0.0)
	queries = int(rec.get('queries', 0) or 0)
	hits = int(rec.get('hits', 0) or 0)
	last_error = str(rec.get('last_error', '') or '')

	if is_probe:
		last_probe_ts = now_ts
	else:
		queries += 1
		if result_count and result_count > 0:
			hits += 1

	# Initial unseen seed fast-path so seeding immediately populates Tier 1 / Tier 2 / Binned / Dead
	if is_probe and is_initial_seed:
		if outcome == OUTCOME_FAST_OK:
			ewma = _update_ewma(ewma, elapsed_ms)
			return _build_updated(
				rec, score=85.0, ewma_ms=ewma, state=STATE_PREFERRED,
				consecutive_fails=0, clean_streak=1, trip_count=0,
				cooldown_until=0.0, last_updated_ts=now_ts, last_ok_ts=now_ts,
				last_probe_ts=now_ts, queries=max(queries, 1),
				hits=hits + (1 if result_count > 0 else 0), last_error=''
			)
		if outcome == OUTCOME_MODERATE_OK:
			ewma = _update_ewma(ewma, elapsed_ms)
			return _build_updated(
				rec, score=72.0, ewma_ms=ewma, state=STATE_ACTIVE,
				consecutive_fails=0, clean_streak=1, trip_count=0,
				cooldown_until=0.0, last_updated_ts=now_ts, last_ok_ts=now_ts,
				last_probe_ts=now_ts, queries=max(queries, 1),
				hits=hits + (1 if result_count > 0 else 0), last_error=''
			)
		if outcome == OUTCOME_SLOW_OK:
			ewma = _update_ewma(ewma, elapsed_ms)
			return _build_updated(
				rec, score=55.0, ewma_ms=ewma, state=STATE_ACTIVE,
				consecutive_fails=0, clean_streak=0, trip_count=0,
				cooldown_until=0.0, last_updated_ts=now_ts, last_ok_ts=now_ts,
				last_probe_ts=now_ts, queries=max(queries, 1),
				hits=hits + (1 if result_count > 0 else 0), last_error=''
			)
		if outcome == OUTCOME_UNVERIFIED_EMPTY:
			ewma = _update_ewma(ewma, elapsed_ms) if elapsed_ms > 0 else ewma
			return _build_updated(
				rec, score=65.0, ewma_ms=ewma, state=STATE_ACTIVE,
				consecutive_fails=0, clean_streak=0, trip_count=0,
				cooldown_until=0.0, last_updated_ts=now_ts, last_ok_ts=now_ts,
				last_probe_ts=now_ts, queries=max(queries, 1), hits=hits, last_error=''
			)
		# Failed initial seed -> immediately bin or mark dead so live scrapes skip it
		consec_fails += 1
		trip_count += 1
		if outcome == OUTCOME_HARD_DEAD:
			new_state = STATE_DEAD
			new_score = 15.0
		else:
			new_state = STATE_SIN_BINNED
			new_score = 30.0
		cd = compute_cooldown_seconds(new_state, trip_count, pid, outcome=outcome, config=cfg)
		return _build_updated(
			rec, score=new_score, ewma_ms=ewma, state=new_state,
			consecutive_fails=consec_fails, clean_streak=0, trip_count=trip_count,
			cooldown_until=now_ts + cd, last_updated_ts=now_ts, last_ok_ts=last_ok_ts,
			last_probe_ts=now_ts, queries=max(queries, 1), hits=hits,
			last_error=error_msg or outcome
		)

	# Recovery probe for SIN_BINNED / DEAD / HALF_OPEN
	if is_probe and prev_state in (STATE_SIN_BINNED, STATE_DEAD, STATE_HALF_OPEN):
		if outcome in CLEAN_OUTCOMES or outcome == OUTCOME_UNVERIFIED_EMPTY:
			ewma = _update_ewma(ewma, elapsed_ms) if elapsed_ms > 0 else ewma
			return _build_updated(
				rec,
				score=60.0,
				ewma_ms=ewma,
				state=STATE_ACTIVE,
				consecutive_fails=0,
				clean_streak=1,
				trip_count=max(0, trip_count - 1),
				cooldown_until=0.0,
				last_updated_ts=now_ts,
				last_ok_ts=now_ts,
				last_probe_ts=now_ts,
				queries=queries,
				hits=hits,
				last_error='',
			)
		# Failed recovery probe -> stay binned/dead with longer backoff
		consec_fails += 1
		trip_count += 1
		score = max(0.0, score - (50.0 if outcome == OUTCOME_HARD_DEAD else 25.0))
		if outcome == OUTCOME_RATE_LIMITED:
			new_state = STATE_SIN_BINNED
		elif outcome == OUTCOME_HARD_DEAD or prev_state == STATE_DEAD or score < 20.0 or trip_count >= 3:
			new_state = STATE_DEAD
		else:
			new_state = STATE_SIN_BINNED
		cd = compute_cooldown_seconds(new_state, trip_count, pid, outcome=outcome, config=cfg)
		return _build_updated(
			rec,
			score=score,
			ewma_ms=ewma,
			state=new_state,
			consecutive_fails=consec_fails,
			clean_streak=0,
			trip_count=trip_count,
			cooldown_until=now_ts + cd,
			last_updated_ts=now_ts,
			last_ok_ts=last_ok_ts,
			last_probe_ts=now_ts,
			queries=queries,
			hits=hits,
			last_error=error_msg or outcome,
		)

	# Live / heal-only recovery for SIN_BINNED / DEAD / HALF_OPEN
	if (not is_probe) and prev_state in (STATE_SIN_BINNED, STATE_DEAD, STATE_HALF_OPEN) and outcome in CLEAN_OUTCOMES:
		ewma = _update_ewma(ewma, elapsed_ms) if elapsed_ms > 0 else ewma
		return _build_updated(
			rec,
			score=max(60.0, score),
			ewma_ms=ewma,
			state=STATE_ACTIVE,
			consecutive_fails=0,
			clean_streak=1,
			trip_count=max(0, trip_count - 1),
			cooldown_until=0.0,
			last_updated_ts=now_ts,
			last_ok_ts=now_ts,
			last_probe_ts=last_probe_ts,
			queries=queries,
			hits=hits,
			last_error='',
		)

	# Normal live scrape (or stale-check probe on an ACTIVE/PREFERRED provider)
	if outcome == OUTCOME_FAST_OK:
		score = min(100.0, score + 10.0)
		ewma = _update_ewma(ewma, elapsed_ms)
		consec_fails = 0
		clean_streak += 1
		if clean_streak >= 3:
			trip_count = 0
		last_ok_ts = now_ts
		last_error = ''
	elif outcome == OUTCOME_MODERATE_OK:
		if score < 75.0:
			score = min(75.0, score + 2.0)
		ewma = _update_ewma(ewma, elapsed_ms)
		consec_fails = 0
		clean_streak += 1
		if clean_streak >= 3:
			trip_count = 0
		last_ok_ts = now_ts
		last_error = ''
	elif outcome == OUTCOME_UNVERIFIED_EMPTY:
		# Neutral: do not promote to Tier 1 on unverified empty return
		if elapsed_ms > 0:
			ewma = _update_ewma(ewma, elapsed_ms)
	elif outcome == OUTCOME_SLOW_OK:
		score = max(0.0, score - 10.0)
		ewma = _update_ewma(ewma, elapsed_ms)
		consec_fails = 0
		clean_streak = 0
		last_ok_ts = now_ts
		last_error = ''
	elif outcome == OUTCOME_RATE_LIMITED:
		score = max(20.0, score - 15.0)
		consec_fails += 1
		clean_streak = 0
		last_error = error_msg or 'HTTP 429'
	elif outcome == OUTCOME_TIMEOUT:
		score = max(0.0, score - 25.0)
		consec_fails += 1
		clean_streak = 0
		last_error = error_msg or 'Timeout'
	elif outcome == OUTCOME_ERROR:
		score = max(0.0, score - 35.0)
		consec_fails += 1
		clean_streak = 0
		last_error = error_msg or 'Network error'
	elif outcome == OUTCOME_HARD_DEAD:
		score = max(0.0, score - 50.0)
		consec_fails += 1
		clean_streak = 0
		last_error = error_msg or 'Hard dead'

	# Map updated metrics onto state machine
	if outcome == OUTCOME_HARD_DEAD and consec_fails >= 2:
		new_state = STATE_DEAD
	elif outcome != OUTCOME_RATE_LIMITED and score < 20.0:
		new_state = STATE_DEAD
	elif score < 40.0 or consec_fails >= 3 or (outcome == OUTCOME_HARD_DEAD and consec_fails >= 1):
		new_state = STATE_SIN_BINNED
	elif score >= 80.0 and consec_fails == 0 and queries >= 1 and not (queries >= ZOMBIE_MIN_QUERIES and hits == 0):
		new_state = STATE_PREFERRED
	else:
		new_state = STATE_ACTIVE

	if new_state in (STATE_SIN_BINNED, STATE_DEAD):
		trip_count += 1
		cd = compute_cooldown_seconds(new_state, trip_count, pid, outcome=outcome, config=cfg)
		cooldown_until = now_ts + cd
	else:
		cooldown_until = 0.0

	return _build_updated(
		rec,
		score=score,
		ewma_ms=ewma,
		state=new_state,
		consecutive_fails=consec_fails,
		clean_streak=clean_streak,
		trip_count=trip_count,
		cooldown_until=cooldown_until,
		last_updated_ts=now_ts,
		last_ok_ts=last_ok_ts,
		last_probe_ts=last_probe_ts,
		queries=queries,
		hits=hits,
		last_error=last_error,
	)


def _build_updated(base, **updates):
	out = dict(base)
	out.update(updates)
	return out


# ---------------------------------------------------------------------------
# Aggregation, Outage Guard & Batch Recording
# ---------------------------------------------------------------------------

_OUTCOME_PRIORITY_CLEAN = {
	OUTCOME_FAST_OK: 3,
	OUTCOME_MODERATE_OK: 2,
	OUTCOME_SLOW_OK: 1,
	OUTCOME_UNVERIFIED_EMPTY: 0,
}

_OUTCOME_SEVERITY_FAIL = {
	OUTCOME_HARD_DEAD: 4,
	OUTCOME_ERROR: 3,
	OUTCOME_TIMEOUT: 2,
	OUTCOME_RATE_LIMITED: 1,
}


def aggregate_provider_outcomes(raw_records):
	"""
	Collapse multiple thread runs for the same provider_id (e.g. single + season + show pack
	or anthology variants) into a single outcome per provider_id per scrape cycle.
	"""
	grouped = {}
	for rec in raw_records:
		pid = rec['provider_id']
		grouped.setdefault(pid, []).append(rec)

	aggregated = {}
	for pid, items in grouped.items():
		total_results = sum(int(i.get('result_count', 0) or 0) for i in items)
		clean_items = [i for i in items if i['outcome'] in CLEAN_OUTCOMES]
		if clean_items:
			best = max(clean_items, key=lambda i: (_OUTCOME_PRIORITY_CLEAN.get(i['outcome'], 0), -(i.get('elapsed_ms', 0.0))))
			elapsed = min(float(i.get('elapsed_ms', 0.0)) for i in clean_items if i.get('elapsed_ms', 0.0) > 0) \
				if any(i.get('elapsed_ms', 0.0) > 0 for i in clean_items) else float(best.get('elapsed_ms', 0.0))
			aggregated[pid] = {
				'provider_id': pid,
				'outcome': best['outcome'],
				'elapsed_ms': elapsed,
				'result_count': total_results,
				'error_msg': '',
			}
			continue

		unverified_items = [i for i in items if i['outcome'] == OUTCOME_UNVERIFIED_EMPTY]
		fail_items = [i for i in items if i['outcome'] in FAILURE_OUTCOMES]
		if fail_items:
			worst = max(fail_items, key=lambda i: _OUTCOME_SEVERITY_FAIL.get(i['outcome'], 0))
			aggregated[pid] = {
				'provider_id': pid,
				'outcome': worst['outcome'],
				'elapsed_ms': float(worst.get('elapsed_ms', 0.0)),
				'result_count': total_results,
				'error_msg': worst.get('error_msg', ''),
			}
		elif unverified_items:
			avg_ms = sum(float(i.get('elapsed_ms', 0.0)) for i in unverified_items) / len(unverified_items)
			aggregated[pid] = {
				'provider_id': pid,
				'outcome': OUTCOME_UNVERIFIED_EMPTY,
				'elapsed_ms': avg_ms,
				'result_count': total_results,
				'error_msg': '',
			}
	return aggregated


def check_outage_guard(aggregated, health_map):
	"""
	Return True if >= 60% of previously healthy (PREFERRED/ACTIVE) attempted providers
	failed in this scrape cycle (with at least 4 previously healthy providers attempted).
	"""
	healthy_attempted = 0
	healthy_failed = 0
	for pid, item in aggregated.items():
		if not is_managed_provider(pid):
			continue
		prev = health_map.get(pid)
		prev_state = prev.get('state', STATE_ACTIVE) if prev else STATE_ACTIVE
		if prev_state in (STATE_PREFERRED, STATE_ACTIVE):
			healthy_attempted += 1
			if item['outcome'] in FAILURE_OUTCOMES:
				healthy_failed += 1
	if healthy_attempted < OUTAGE_GUARD_MIN_HEALTHY:
		return False
	return (healthy_failed / float(healthy_attempted)) >= OUTAGE_GUARD_RATIO


def record_scrape_results(raw_records, health_map=None, now=None, db_path=None, config=None):
	"""
	Aggregate per-thread scrape telemetry, apply the global outage guard,
	compute new states in memory, and commit one batched SQLite transaction.
	Returns dict(updated_count, outage_guard).
	"""
	if not raw_records:
		return {'updated': 0, 'outage_guard': False}
	cfg = config or get_config()
	now_ts = time() if now is None else float(now)
	if health_map is None:
		health_map = load_all(db_path=db_path)

	managed_raw = [r for r in raw_records if is_managed_provider(r.get('provider_id'))]
	aggregated = aggregate_provider_outcomes(managed_raw)
	if not aggregated:
		return {'updated': 0, 'outage_guard': False}

	outage_guard = check_outage_guard(aggregated, health_map)
	to_commit = []
	for pid, item in aggregated.items():
		if outage_guard and item['outcome'] in FAILURE_OUTCOMES:
			continue
		prev = health_map.get(pid) or new_record(pid)
		updated = apply_outcome(
			prev,
			outcome=item['outcome'],
			elapsed_ms=item['elapsed_ms'],
			result_count=item['result_count'],
			error_msg=item.get('error_msg', ''),
			now=now_ts,
			is_probe=False,
			config=cfg,
		)
		to_commit.append(updated)

	if to_commit:
		commit_batch(to_commit, db_path=db_path)
	return {'updated': len(to_commit), 'outage_guard': outage_guard}


# ---------------------------------------------------------------------------
# Live Scrape Partitioning (Tier 1 / Tier 2 / Skip + Fallback Safety Valve)
# ---------------------------------------------------------------------------

def _sort_key_for_provider(rec, now_ts, halflife_hours):
	ewma = float(rec.get('ewma_ms', 0.0) or 0.0)
	latency_key = ewma if ewma > 0.0 else 9999.0
	queries = int(rec.get('queries', 0) or 0)
	hits = int(rec.get('hits', 0) or 0)
	yield_rate = (hits / float(queries)) if queries >= YIELD_MIN_QUERIES else 0.0
	eff = effective_score(rec, now=now_ts, halflife_hours=halflife_hours)
	# Lower latency first, then higher yield, then higher score
	return (round(latency_key / 100.0), -yield_rate, -eff)


def partition_providers(source_dict, provider_origin, health_map, now=None, config=None):
	"""
	Partition enabled `source_dict` items into:
	  - tier1: exempt (cloud/internal) + pinned + PREFERRED external providers
	  - tier2: ACTIVE / unseen external providers
	  - stats: counts of skipped_bin, skipped_dead, skipped_excluded, safety_valve
	"""
	cfg = config or get_config()
	now_ts = time() if now is None else float(now)
	hl = cfg.get('halflife_hours', DEFAULT_HALFLIFE_HOURS)

	exempt_items = []
	t1_managed = []
	t2_managed = []
	binned_items = []
	skipped_bin = 0
	skipped_dead = 0
	skipped_excluded = 0
	managed_total = 0

	for item in source_dict:
		name = item[0]
		origin = (provider_origin or {}).get(name, 'external')
		pid = make_provider_id(name, origin)

		if not is_managed_provider(pid):
			exempt_items.append(item)
			continue

		managed_total += 1
		rec = health_map.get(pid)
		if rec is None:
			# Cold-start: unseen providers start in Tier 2 so they don't delay Tier 1
			t2_managed.append((item, new_record(pid)))
			continue

		override = rec.get('override', '')
		if override == 'exclude':
			skipped_excluded += 1
			continue
		if override == 'pin':
			t1_managed.append((item, rec))
			continue

		state = rec.get('state', STATE_ACTIVE)
		if state == STATE_SIN_BINNED:
			skipped_bin += 1
			binned_items.append((item, rec))
			continue
		if state == STATE_DEAD:
			skipped_dead += 1
			binned_items.append((item, rec))
			continue
		if state == STATE_HALF_OPEN:
			skipped_bin += 1
			binned_items.append((item, rec))
			continue

		eff = effective_score(rec, now=now_ts, halflife_hours=hl)
		if (
			state == STATE_PREFERRED
			and eff >= 80.0
			and int(rec.get('consecutive_fails', 0)) == 0
			and int(rec.get('queries', 0)) >= 1
			and not is_zombie_zero_yield(rec)
		):
			t1_managed.append((item, rec))
		else:
			t2_managed.append((item, rec))

	t1_managed.sort(key=lambda pair: _sort_key_for_provider(pair[1], now_ts, hl))
	t2_managed.sort(key=lambda pair: _sort_key_for_provider(pair[1], now_ts, hl))

	safety_valve = False
	if managed_total > 0 and not t1_managed and not t2_managed and binned_items:
		# Fallback safety valve: never leave the user with zero external scrapers
		safety_valve = True
		binned_items.sort(key=lambda pair: _sort_key_for_provider(pair[1], now_ts, hl))
		t2_managed = binned_items
		skipped_bin = 0
		skipped_dead = 0

	tier1 = exempt_items + [pair[0] for pair in t1_managed]
	tier2 = [pair[0] for pair in t2_managed]

	return {
		'tier1': tier1,
		'tier2': tier2,
		'stats': {
			't1': len(t1_managed),
			't2': len(t2_managed),
			'exempt': len(exempt_items),
			'skipped_bin': skipped_bin,
			'skipped_dead': skipped_dead,
			'skipped_excluded': skipped_excluded,
			'safety_valve': safety_valve,
		},
	}


# ---------------------------------------------------------------------------
# Canary Picker: Dynamic Local Cache (1-10 yrs old) + Curated Evergreen Fallback
# ---------------------------------------------------------------------------

def _load_dynamic_canaries(content='movie', providercache_path=None, metacache_path=None, current_year=None, limit=25):
	"""
	Pull recently-successful items from local providers.db (`rel_src`) cross-referenced
	with metadata.db (`meta`), restricted to 1–10 years old so theatrical-only titles
	are excluded. Returns list of scraper-compatible `data` dicts.
	"""
	try:
		from resources.lib.modules import control
		p_path = providercache_path or control.providercacheFile
		m_path = metacache_path or control.metacacheFile
	except Exception:
		p_path = providercache_path
		m_path = metacache_path

	if not p_path or not m_path or not _os.path.isfile(p_path) or not _os.path.isfile(m_path):
		return []

	now_year = int(current_year or datetime.now().year)
	min_year = now_year - 10
	max_year = now_year - 1

	imdb_ids = []
	pcon = None
	try:
		pcon = db.connect(p_path, timeout=2)
		pcur = pcon.cursor()
		has_tbl = pcur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rel_src'").fetchone()
		if not has_tbl:
			return []
		if content == 'movie':
			rows = pcur.execute(
				"SELECT DISTINCT imdb_id FROM rel_src "
				"WHERE imdb_id LIKE 'tt%' AND season = '' AND episode = '' "
				"AND hosts IS NOT NULL AND hosts != '' "
				"ORDER BY added DESC LIMIT ?",
				(limit * 3,)
			).fetchall()
		else:
			rows = pcur.execute(
				"SELECT DISTINCT imdb_id FROM rel_src "
				"WHERE imdb_id LIKE 'tt%' AND season != '' "
				"AND hosts IS NOT NULL AND hosts != '' "
				"ORDER BY added DESC LIMIT ?",
				(limit * 3,)
			).fetchall()
		imdb_ids = [r[0] for r in rows if r and r[0]]
	except Exception:
		return []
	finally:
		if pcon is not None:
			try:
				pcon.close()
			except Exception:
				pass

	if not imdb_ids:
		return []

	try:
		from resources.lib.database.cache import decode_value as _decode_meta
	except Exception:
		import ast as _ast
		import json as _json
		def _decode_meta(raw):
			if raw is None:
				return None
			if isinstance(raw, str):
				if raw.startswith('__UMBRELLA_JSON__:'):
					return _json.loads(raw[len('__UMBRELLA_JSON__:'):])
				if raw.startswith('json:'):
					return _json.loads(raw[5:])
			return _ast.literal_eval(raw)

	candidates = []
	mcon = None
	try:
		mcon = db.connect(m_path, timeout=2)
		mcur = mcon.cursor()
		has_tbl = mcur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
		if not has_tbl:
			return []
		placeholders = ','.join('?' * len(imdb_ids))
		rows = mcur.execute(
			'SELECT imdb, tvdb, item FROM meta WHERE imdb IN (%s)' % placeholders,
			tuple(imdb_ids)
		).fetchall()
		seen = set()
		for r_imdb, r_tvdb, r_item in rows:
			if not r_imdb or r_imdb in seen or not r_item:
				continue
			try:
				meta = _decode_meta(r_item)
			except Exception:
				continue
			if not isinstance(meta, dict):
				continue
			year_raw = str(meta.get('year') or '')[:4]
			if not year_raw.isdigit():
				continue
			year_int = int(year_raw)
			if year_int < min_year or year_int > max_year:
				continue

			if content == 'movie':
				title = (meta.get('title') or '').strip()
				if not title or meta.get('tvshowtitle'):
					continue
				seen.add(r_imdb)
				candidates.append({
					'title': title,
					'year': year_raw,
					'imdb': r_imdb,
					'aliases': meta.get('aliases') if isinstance(meta.get('aliases'), list) else [],
				})
			else:
				showtitle = (meta.get('tvshowtitle') or meta.get('title') or '').strip()
				tvdb_val = str(r_tvdb or meta.get('tvdb') or '').strip()
				if not showtitle:
					continue
				seen.add(r_imdb)
				candidates.append({
					'title': 'Episode 1',
					'tvshowtitle': showtitle,
					'year': year_raw,
					'imdb': r_imdb,
					'tvdb': tvdb_val,
					'season': '1',
					'episode': '1',
					'premiered': str(meta.get('premiered') or ('%s-01-01' % year_raw)),
					'aliases': meta.get('aliases') if isinstance(meta.get('aliases'), list) else [],
				})
			if len(candidates) >= limit:
				break
	except Exception:
		return []
	finally:
		if mcon is not None:
			try:
				mcon.close()
			except Exception:
				pass

	return candidates


def pick_canary(content='movie', providercache_path=None, metacache_path=None, current_year=None, rng=None):
	"""
	Choose a canary query dict for probing a scraper.
	Prefers qualifying local cache hits (1–10 years old, previously yielded sources)
	blended with the curated evergreen pool so queries stay fresh and varied.
	"""
	r = rng or random
	evergreen = EVERGREEN_MOVIE_CANARIES if content == 'movie' else EVERGREEN_EPISODE_CANARIES
	dynamic = _load_dynamic_canaries(
		content=content,
		providercache_path=providercache_path,
		metacache_path=metacache_path,
		current_year=current_year,
	)
	if dynamic and r.random() < 0.75:
		return dict(r.choice(dynamic))
	return dict(r.choice(evergreen))


# ---------------------------------------------------------------------------
# External Provider Loader & Single-Provider Probe Runner
# ---------------------------------------------------------------------------

def load_external_providers():
	"""
	Load currently enabled external providers from the configured external provider addon.
	Returns list of (provider_id, raw_name, call_class) tuples.
	"""
	try:
		from resources.lib.modules import control
		if control.setting('provider.external.enabled') != 'true':
			return []
		ext_mod = control.setting('external_provider.module') or ''
		ext_name = control.setting('external_provider.name') or ''
		if not ext_mod or not ext_name:
			return []
		import sys
		from importlib import import_module
		addon_lib = control.transPath('special://home/addons/%s/lib' % ext_mod)
		if addon_lib and addon_lib not in sys.path:
			sys.path.append(addon_lib)
		fs_sources = getattr(import_module(ext_name), 'sources')
		raw_list = fs_sources() or []
		return [(make_provider_id(i[0], 'external'), i[0], i[1]) for i in raw_list]
	except Exception:
		try:
			from resources.lib.modules import log_utils
			log_utils.error()
		except Exception:
			pass
		return []


def probe_single_provider(provider_id, call_cls, timeout_sec=4.5, hostpr_dict=None,
						  canary_movie=None, canary_episode=None, monitor=None):
	"""
	Run a single lightweight canary probe against `call_cls` in a daemon thread
	with strict timeout & Kodi abort checking. Returns telemetry dict.
	"""
	has_movies = getattr(call_cls, 'hasMovies', True)
	has_episodes = getattr(call_cls, 'hasEpisodes', True)
	if has_movies:
		content = 'movie'
		data = dict(canary_movie) if canary_movie else pick_canary('movie')
	elif has_episodes:
		content = 'episode'
		data = dict(canary_episode) if canary_episode else pick_canary('episode')
	else:
		return {
			'provider_id': provider_id,
			'outcome': OUTCOME_UNVERIFIED_EMPTY,
			'elapsed_ms': 0.0,
			'result_count': 0,
			'error_msg': '',
		}

	host_dict = hostpr_dict if hostpr_dict is not None else []
	box = {'done': False, 'results': [], 'exc': None, 'obs': None, 'elapsed_ms': 0.0}

	def _worker():
		t0 = time()
		try:
			with observe_provider(provider_id) as obs:
				box['obs'] = obs
				res = call_cls().sources(data, host_dict)
				box['results'] = res if isinstance(res, list) else []
		except BaseException as exc:
			box['exc'] = exc
		finally:
			box['elapsed_ms'] = (time() - t0) * 1000.0
			box['done'] = True

	t = threading.Thread(target=_worker, name='probe-%s' % display_name(provider_id), daemon=True)
	t0_outer = time()
	t.start()
	deadline = t0_outer + float(timeout_sec)
	while t.is_alive():
		if monitor is not None and monitor.abortRequested():
			return None
		rem = deadline - time()
		if rem <= 0:
			break
		t.join(min(0.1, rem))

	if not box['done']:
		return {
			'provider_id': provider_id,
			'outcome': OUTCOME_TIMEOUT,
			'elapsed_ms': (time() - t0_outer) * 1000.0,
			'result_count': 0,
			'error_msg': 'Probe timeout (%.1fs)' % timeout_sec,
		}

	result_count = len(box['results'])
	outcome, err_msg = classify_call_outcome(
		box['elapsed_ms'], result_count, obs=box['obs'], raised_exc=box['exc']
	)
	return {
		'provider_id': provider_id,
		'outcome': outcome,
		'elapsed_ms': box['elapsed_ms'],
		'result_count': result_count,
		'error_msg': err_msg,
	}


# ---------------------------------------------------------------------------
# Background Probe Scheduler (hooked into service.py BackgroundRefreshWorker)
# ---------------------------------------------------------------------------

def select_background_probe_targets(enabled_providers, health_map, now=None, max_count=2, config=None):
	"""
	Choose up to `max_count` providers to probe in the background in priority order:
	  1. Unseen enabled external providers (auto-seed)
	  2. Expired SIN_BINNED / DEAD providers (cooldown_until <= now)
	  3. Stale healthy (PREFERRED / ACTIVE) providers exceeding `stale_check_hours`
	Returns list of (provider_id, raw_name, call_cls, mode) where mode in ('seed', 'recover', 'stale').
	"""
	cfg = config or get_config()
	now_ts = time() if now is None else float(now)
	stale_secs = float(cfg.get('stale_check_hours', DEFAULT_STALE_CHECK_HOURS)) * 3600.0

	unseen = []
	expired = []
	stale = []

	for pid, raw_name, call_cls in enabled_providers:
		if not is_managed_provider(pid):
			continue
		rec = health_map.get(pid)
		if rec is None:
			unseen.append((pid, raw_name, call_cls, 'seed'))
			continue
		if rec.get('override') == 'exclude':
			continue
		state = rec.get('state', STATE_ACTIVE)
		if state in (STATE_SIN_BINNED, STATE_DEAD):
			if float(rec.get('cooldown_until', 0.0) or 0.0) <= now_ts:
				expired.append((float(rec.get('cooldown_until', 0.0) or 0.0), pid, raw_name, call_cls, 'recover'))
		elif state == STATE_HALF_OPEN:
			# Recover stuck HALF_OPEN if Kodi crashed mid-probe > 5 min ago
			if (now_ts - float(rec.get('last_probe_ts', 0.0) or 0.0)) >= 300.0:
				expired.append((0.0, pid, raw_name, call_cls, 'recover'))
		elif state in (STATE_PREFERRED, STATE_ACTIVE) and stale_secs > 0.0:
			last_seen = max(float(rec.get('last_ok_ts', 0.0) or 0.0), float(rec.get('last_probe_ts', 0.0) or 0.0))
			if last_seen <= 0.0 or (now_ts - last_seen) >= stale_secs:
				stale.append((last_seen, pid, raw_name, call_cls, 'stale'))

	expired.sort(key=lambda x: x[0])
	stale.sort(key=lambda x: x[0])

	ordered = unseen + [x[1:] for x in expired] + [x[1:] for x in stale]
	return ordered[:max(1, int(max_count))]


def _is_kodi_busy_for_probes():
	try:
		from resources.lib.modules import control
		if control.condVisibility('Player.HasVideo') or control.condVisibility('Player.IsPlaying'):
			return True
		if control.homeWindow.getProperty('umbrella.scraping') == 'true':
			return True
		if control.homeWindow.getProperty('umbrella.preResolving') == 'true':
			return True
	except Exception:
		pass
	return False


def has_live_connectivity(timeout_sec=1.5):
	"""Verify outbound TCP reachability (fast-fail) and bounded DNS resolution without raising."""
	import socket
	import threading
	try:
		with socket.create_connection(('1.1.1.1', 443), timeout=timeout_sec):
			pass
	except Exception:
		return False
	dns_ok = [False]
	done = threading.Event()
	def _resolve():
		try:
			socket.getaddrinfo('dns.google', 443)
			dns_ok[0] = True
		except Exception:
			pass
		finally:
			done.set()
	t = threading.Thread(target=_resolve, daemon=True)
	t.start()
	if not done.wait(timeout_sec):
		return False
	return dns_ok[0]


def run_background_probe_tick(monitor=None, db_path=None, max_probes=2, timeout_sec=4.5, connectivity_check=None):
	"""
	Called periodically from BackgroundRefreshWorker.
	Strictly idle-only, rate-limited, abort-aware, and single-transaction per tick.
	"""
	global _last_bg_probe_ts
	if not is_bg_probes_enabled():
		return 0
	if monitor is not None and monitor.abortRequested():
		return 0
	if _is_kodi_busy_for_probes():
		return 0

	if not _bg_probe_lock.acquire(blocking=False):
		return 0
	try:
		from time import monotonic as _monotonic
		mono_now = _monotonic()
		now_ts = time()
		if _last_bg_probe_ts > 0 and (mono_now - _last_bg_probe_ts) < 15.0:
			return 0
		cfg = get_config()
		health_map = load_all(db_path=db_path)

		# Avoid loading external scrapers on every 30s tick unless enough time has passed
		# Use a faster cadence (15s) if DB is empty (auto-seeding), otherwise 60s
		min_interval = 15.0 if not health_map else 60.0
		if _last_bg_probe_ts > 0 and (mono_now - _last_bg_probe_ts) < min_interval:
			return 0

		conn_fn = connectivity_check if connectivity_check is not None else has_live_connectivity
		if not conn_fn():
			_last_bg_probe_ts = mono_now
			return 0

		enabled = load_external_providers()
		if not enabled:
			_last_bg_probe_ts = mono_now
			return 0

		targets = select_background_probe_targets(
			enabled, health_map, now=now_ts, max_count=max_probes, config=cfg
		)
		if not targets:
			_last_bg_probe_ts = mono_now
			return 0

		# Mark recovery targets HALF_OPEN before probing so concurrent live scrapes skip them
		half_open_rows = []
		original_recover_rows = []
		for pid, _, _, mode in targets:
			if mode == 'recover':
				orig = dict(health_map.get(pid) or new_record(pid))
				original_recover_rows.append(orig)
				rec = dict(orig)
				rec['state'] = STATE_HALF_OPEN
				rec['last_probe_ts'] = now_ts
				half_open_rows.append(rec)
		if half_open_rows:
			commit_batch(half_open_rows, db_path=db_path)

		updated_rows = []
		snapshot_ts_by_pid = {}
		probe_outcomes = []
		completed_pids = set()
		try:
			for pid, _, call_cls, mode in targets:
				if monitor is not None and monitor.abortRequested():
					break
				if _is_kodi_busy_for_probes():
					break
				res = probe_single_provider(pid, call_cls, timeout_sec=timeout_sec, monitor=monitor)
				if res is None:
					break
				completed_pids.add(pid)
				probe_outcomes.append(res['outcome'])
				prev = health_map.get(pid) or new_record(pid)
				snapshot_ts_by_pid[pid] = float(prev.get('last_updated_ts') or 0.0)
				updated = apply_outcome(
					prev,
					outcome=res['outcome'],
					elapsed_ms=res['elapsed_ms'],
					result_count=res['result_count'],
					error_msg=res['error_msg'],
					now=time(),
					is_probe=True,
					is_initial_seed=(mode == 'seed'),
					config=cfg,
				)
				updated_rows.append(updated)
		finally:
			unprobed = [r for r in original_recover_rows if r['provider_id'] not in completed_pids]
			if unprobed:
				commit_batch(unprobed, db_path=db_path)

		if monitor is not None and monitor.abortRequested():
			if original_recover_rows:
				# Restore recovery rows that were temporarily marked HALF_OPEN if aborted mid-tick.
				completed_recover = [r for r in original_recover_rows if r['provider_id'] in completed_pids]
				if completed_recover:
					commit_batch(completed_recover, db_path=db_path)
			return 0

		if probe_outcomes and all(o in FAILURE_OUTCOMES for o in probe_outcomes):
			if not conn_fn():
				if original_recover_rows:
					commit_batch(original_recover_rows, db_path=db_path)
				try:
					from resources.lib.modules import log_utils
					log_utils.log('scraper_health_bg_probe aborted: offline', __name__, log_utils.LOGINFO)
				except Exception:
					pass
				_last_bg_probe_ts = _monotonic()
				return 0

		if updated_rows:
			# Preserve concurrent user override edits and newer live-scrape counters.
			latest_map = load_all(db_path=db_path)
			merged_rows = []
			for r in updated_rows:
				pid = r['provider_id']
				latest = latest_map.get(pid)
				if latest:
					row_copy = dict(r)
					row_copy['override'] = latest.get('override', row_copy.get('override', ''))
					if float(latest.get('last_updated_ts') or 0.0) > snapshot_ts_by_pid.get(pid, 0.0):
						if latest.get('state') != STATE_HALF_OPEN:
							row_copy['queries'] = max(int(row_copy.get('queries') or 0), int(latest.get('queries') or 0))
							row_copy['hits'] = max(int(row_copy.get('hits') or 0), int(latest.get('hits') or 0))
					merged_rows.append(row_copy)
				else:
					merged_rows.append(r)
			commit_batch(merged_rows, db_path=db_path)
			try:
				from resources.lib.modules import log_utils
				summary = ', '.join(
					'%s=%s(%.0fms)' % (display_name(r['provider_id']), r['state'], r['ewma_ms'])
					for r in merged_rows
				)
				log_utils.log('PERF: scraper_health_bg_probe count=%d [%s]' % (len(merged_rows), summary), level=log_utils.LOGINFO)
			except Exception:
				pass

		_last_bg_probe_ts = _monotonic()
		return len(updated_rows)
	except Exception:
		try:
			from resources.lib.modules import log_utils
			log_utils.error()
		except Exception:
			pass
		return 0
	finally:
		_bg_probe_lock.release()


# ---------------------------------------------------------------------------
# User-facing Diagnostics, Seeding, Re-probe & Reset UI Actions
# ---------------------------------------------------------------------------

def format_duration(seconds):
	secs = max(0, int(seconds))
	if secs < 60:
		return '%ds' % secs
	mins = secs // 60
	if mins < 60:
		return '%dm' % mins
	hours = mins // 60
	if hours < 48:
		return '%dh' % hours
	days = hours // 24
	return '%dd' % days


def format_status_badge(record, now=None, halflife_hours=None):
	now_ts = time() if now is None else float(now)
	state = record.get('state', STATE_ACTIVE)
	ewma = float(record.get('ewma_ms', 0.0) or 0.0)
	override = record.get('override', '')
	latency_str = ('%.1fs' % (ewma / 1000.0)) if ewma >= 1000.0 else ('%dms' % int(ewma)) if ewma > 0 else 'new'

	if override == 'exclude':
		badge = '[COLOR gray][EXCL][/COLOR]'
	elif override == 'pin':
		badge = '[COLOR lime][PIN %s][/COLOR]' % latency_str
	elif state == STATE_PREFERRED:
		badge = '[COLOR lime][T1 %s][/COLOR]' % latency_str
	elif state == STATE_ACTIVE:
		badge = '[COLOR cyan][T2 %s][/COLOR]' % latency_str
	elif state == STATE_SIN_BINNED:
		rem = max(0.0, float(record.get('cooldown_until', 0.0)) - now_ts)
		badge = '[COLOR orange][BIN %s][/COLOR]' % (format_duration(rem) if rem > 0 else 'due')
	elif state == STATE_DEAD:
		rem = max(0.0, float(record.get('cooldown_until', 0.0)) - now_ts)
		badge = '[COLOR red][DEAD %s][/COLOR]' % (format_duration(rem) if rem > 0 else 'due')
	elif state == STATE_HALF_OPEN:
		badge = '[COLOR yellow][PROBING][/COLOR]'
	else:
		badge = '[%s]' % state

	extra = []
	queries = int(record.get('queries', 0) or 0)
	hits = int(record.get('hits', 0) or 0)
	if queries >= YIELD_MIN_QUERIES:
		pct = int(round((hits / float(queries)) * 100.0))
		extra.append('%d%% yield' % pct)
	err = (record.get('last_error') or '').strip()
	if err and state in (STATE_SIN_BINNED, STATE_DEAD):
		extra.append(err)
	elif is_zombie_zero_yield(record):
		extra.append('0% yield')

	eff = effective_score(record, now=now_ts, halflife_hours=halflife_hours)
	extra.append('score %d' % int(round(eff)))
	return '%s %s  (%s)' % (badge, display_name(record['provider_id']), ' | '.join(extra))


def run_seed_dialog(only_unhealthy=False, db_path=None):
	"""
	Interactive batch benchmark / seeder runnable from Settings -> Cache or Tools.
	Probes enabled external scrapers in small parallel batches (max 4 concurrent).
	"""
	from resources.lib.modules import control
	from concurrent.futures import ThreadPoolExecutor, as_completed

	enabled = load_external_providers()
	if not enabled:
		control.notification(message='No enabled external scrapers found.')
		return

	cfg = get_config()
	health_map = load_all(db_path=db_path)

	if only_unhealthy:
		targets = [
			t for t in enabled
			if (health_map.get(t[0]) or {}).get('state') in (STATE_SIN_BINNED, STATE_DEAD, STATE_HALF_OPEN)
		]
		if not targets:
			control.notification(message='No Sin-Binned or Dead scrapers to re-probe.')
			return
		heading = 'Re-probing Binned & Dead Scrapers'
	else:
		targets = [
			t for t in enabled
			if (health_map.get(t[0]) or {}).get('override') != 'exclude'
		]
		heading = 'Seeding / Benchmarking Scrapers'

	progress = control.progressDialog
	progress.create(heading, 'Preparing %d scrapers...' % len(targets))
	updated_rows = []
	canceled = False
	counts = {STATE_PREFERRED: 0, STATE_ACTIVE: 0, STATE_SIN_BINNED: 0, STATE_DEAD: 0}

	import threading
	cancel_evt = threading.Event()
	class _SeedMonitor:
		def abortRequested(self):
			return bool(control.monitor.abortRequested() or cancel_evt.is_set())
		def waitForAbort(self, timeout=0):
			if cancel_evt.wait(timeout):
				return True
			return bool(control.monitor.abortRequested())
	seed_monitor = _SeedMonitor()

	pool = ThreadPoolExecutor(max_workers=4)
	futures = {}
	try:
		if True:
			for pid, raw_name, call_cls in targets:
				# Pick a fresh canary per scraper to avoid hammering identical queries
				fut = pool.submit(
					probe_single_provider, pid, call_cls, 4.5, None,
					pick_canary('movie'), pick_canary('episode'), seed_monitor
				)
				futures[fut] = (pid, raw_name)

			done_count = 0
			total = len(futures)
			for fut in as_completed(futures):
				if progress.iscanceled() or control.monitor.abortRequested():
					canceled = True
					cancel_evt.set()
					break
				pid, raw_name = futures[fut]
				done_count += 1
				try:
					res = fut.result()
				except Exception:
					res = None
				if res is not None:
					prev = health_map.get(pid)
					is_seed = (not only_unhealthy) and (prev is None or int(prev.get('queries', 0)) == 0)
					rec_in = prev or new_record(pid)
					updated = apply_outcome(
						rec_in,
						outcome=res['outcome'],
						elapsed_ms=res['elapsed_ms'],
						result_count=res['result_count'],
						error_msg=res['error_msg'],
						now=time(),
						is_probe=True,
						is_initial_seed=is_seed,
						config=cfg,
					)
					updated_rows.append(updated)
					st = updated['state']
					if st in counts:
						counts[st] += 1
				pct = int((done_count / float(total)) * 100)
				progress.update(pct, 'Checked %d/%d: %s' % (done_count, total, raw_name))
	finally:
		if canceled:
			cancel_evt.set()
			for fut in futures:
				fut.cancel()
		try:
			pool.shutdown(wait=not canceled)
		except Exception:
			pass
		try:
			progress.close()
		except Exception:
			pass

	if updated_rows:
		commit_batch(updated_rows, db_path=db_path)

	prefix = 'Stopped early — scored' if canceled else 'Scored'
	summary = '%s %d scrapers: %d T1, %d T2, %d Binned, %d Dead' % (
		prefix, len(updated_rows),
		counts[STATE_PREFERRED], counts[STATE_ACTIVE],
		counts[STATE_SIN_BINNED], counts[STATE_DEAD],
	)
	control.notification(message=summary, time=5000)


def show_status_dialog(db_path=None):
	"""Interactive status & per-provider override viewer."""
	from resources.lib.modules import control

	state_order = {
		STATE_PREFERRED: 0,
		STATE_ACTIVE: 1,
		STATE_HALF_OPEN: 2,
		STATE_SIN_BINNED: 3,
		STATE_DEAD: 4,
	}

	while True:
		cfg = get_config()
		health_map = load_all(db_path=db_path)
		enabled = load_external_providers()
		enabled_by_pid = {pid: (raw_name, call_cls) for pid, raw_name, call_cls in enabled}

		# Include both tracked providers and unseen enabled providers
		all_records = []
		seen = set()
		for pid, rec in health_map.items():
			if is_managed_provider(pid):
				all_records.append(rec)
				seen.add(pid)
		for pid, _, _ in enabled:
			if pid not in seen:
				all_records.append(new_record(pid))

		if not all_records:
			control.notification(message='No external scrapers tracked yet. Run Seed Scrapers first.')
			return

		now_ts = time()
		all_records.sort(key=lambda r: (
			1 if r.get('override') == 'exclude' else 0,
			state_order.get(r.get('state', STATE_ACTIVE), 9),
			float(r.get('ewma_ms', 0.0) or 9999.0),
			display_name(r['provider_id']),
		))

		labels = [format_status_badge(r, now=now_ts, halflife_hours=cfg['halflife_hours']) for r in all_records]
		choice = control.selectDialog(labels, heading='Scraper Health Status (%d providers)' % len(all_records))
		if choice < 0:
			return

		selected = all_records[choice]
		pid = selected['provider_id']
		actions = [
			'Pin (Always Include in Tier 1)',
			'Exclude (Always Skip)',
			'Clear Override (Auto)',
			'Probe This Scraper Now',
			'Reset This Scraper',
		]
		sub = control.selectDialog(actions, heading=display_name(pid))
		if sub < 0:
			continue
		if sub == 0:
			set_override(pid, 'pin', db_path=db_path)
			control.notification(message='Pinned %s' % display_name(pid))
		elif sub == 1:
			set_override(pid, 'exclude', db_path=db_path)
			control.notification(message='Excluded %s' % display_name(pid))
		elif sub == 2:
			set_override(pid, '', db_path=db_path)
			control.notification(message='Cleared override for %s' % display_name(pid))
		elif sub == 3:
			entry = enabled_by_pid.get(pid)
			if not entry:
				control.notification(message='%s is not currently enabled in external provider.' % display_name(pid))
			else:
				control.busy()
				try:
					res = probe_single_provider(pid, entry[1], timeout_sec=5.0, monitor=control.monitor)
				finally:
					control.hide()
				if res:
					is_seed = int(selected.get('queries', 0)) == 0
					updated = apply_outcome(
						selected, outcome=res['outcome'], elapsed_ms=res['elapsed_ms'],
						result_count=res['result_count'], error_msg=res['error_msg'],
						now=time(), is_probe=True, is_initial_seed=is_seed, config=cfg
					)
					commit_batch([updated], db_path=db_path)
					control.notification(message='%s -> %s (%dms)' % (
						display_name(pid), updated['state'], int(res['elapsed_ms'])
					))
		elif sub == 4:
			reset_provider(pid, db_path=db_path)
			control.notification(message='Reset health for %s' % display_name(pid))


def run_reset_dialog(db_path=None):
	from resources.lib.modules import control
	if not control.yesnoDialog('Reset all Adaptive Scraper Health scores, cooldowns, and overrides?', '', ''):
		return
	if reset_all(db_path=db_path):
		control.notification(message='Adaptive Scraper Health reset.')
	else:
		control.notification(message='Error resetting Scraper Health.')
