# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""

from ast import literal_eval
from hashlib import md5
import json
from re import sub as re_sub
from sqlite3 import dbapi2 as db
from time import time
from resources.lib.modules import control
import sqlite3
import xbmc
import xbmcvfs
import os
import fnmatch
import threading


# SQLite messages that mean the cache.db file itself is damaged. "locked"/"busy"
# are transient and must never be treated as corruption.
_CORRUPT_MARKERS = ('malformed', 'not a database', 'file is encrypted')
_recovery_lock = threading.Lock()
_last_recovery = [0.0]
_RECOVERY_DEBOUNCE = 30 # seconds; many threads hit the same corrupt file at once
_MEM_CACHE_MAX = 16
_mem_lock = threading.Lock()
_mem_cache = {}
_JSON_PREFIX = '__UMBRELLA_JSON__:'
_MIGRATE_MIN_BYTES = 8192


_IMMUTABLE_SCALARS = frozenset((str, int, float, bool, bytes, type(None)))


def _is_json_safe(obj):
	"""Return True iff obj round-trips losslessly through JSON (preserves exact types)."""
	t = type(obj)
	if t is str or t is int or t is bool or obj is None:
		return True
	if t is float:
		return obj == obj and obj != float('inf') and obj != float('-inf')
	if t is list:
		return all(_is_json_safe(x) for x in obj)
	if t is dict:
		return all(type(k) is str and _is_json_safe(v) for k, v in obj.items())
	return False


def encode_value(obj):
	"""Serialize obj using C-accelerated JSON when type-exact, falling back to repr()."""
	if _is_json_safe(obj):
		return _JSON_PREFIX + json.dumps(obj, separators=(',', ':'), ensure_ascii=False)
	return repr(obj)


def decode_value(raw):
	"""Deserialize a value written by encode_value() or legacy repr()."""
	if raw is None:
		return None
	if isinstance(raw, str) and raw.startswith(_JSON_PREFIX):
		return json.loads(raw[len(_JSON_PREFIX):])
	return literal_eval(raw)


def _clone_cached(obj):
	t = type(obj)
	if t in _IMMUTABLE_SCALARS:
		return obj
	if t is dict:
		return {k: (v if type(v) in _IMMUTABLE_SCALARS else _clone_cached(v)) for k, v in obj.items()}
	if t is list:
		return [x if type(x) in _IMMUTABLE_SCALARS else _clone_cached(x) for x in obj]
	if t is tuple:
		return tuple(x if type(x) in _IMMUTABLE_SCALARS else _clone_cached(x) for x in obj)
	if t is set:
		return {x if type(x) in _IMMUTABLE_SCALARS else _clone_cached(x) for x in obj}
	return obj


def _cache_file_inode():
	try:
		st = os.stat(control.cacheFile)
		return st.st_ino if st.st_ino else (0, st.st_mtime_ns, st.st_size)
	except OSError:
		return None


def _mem_cache_clear():
	with _mem_lock:
		_mem_cache.clear()


def _mem_cache_pop(key):
	with _mem_lock:
		_mem_cache.pop((control.cacheFile, key), None)

# Cached values used to be stored as repr() text and read back with ast.literal_eval,
# which compiles the text as Python source: a large TMDb record took tens of milliseconds
# on a Shield, and one Progress Shows load read hundreds of them. Values that survive JSON
# unchanged are now stored as JSON (decoded in C). They live under a separate key prefix,
# so an older Umbrella never meets a format it cannot read; an old row is converted the
# first time it is read, keeping its date, and the old row is removed.
_JSON_PREFIX = 'json:'
_KEY_PREFIX = 'j:'


def _is_json_safe(obj):
	"""True if obj comes back from JSON with exactly the same types and values."""
	t = type(obj)
	if t is str or t is bool or t is int or obj is None: return True
	if t is float: return obj == obj and obj not in (float('inf'), float('-inf'))
	if t is list: return all(_is_json_safe(x) for x in obj)
	if t is dict: return all(type(k) is str and _is_json_safe(v) for k, v in obj.items())
	return False # tuples, sets, bytes, subclasses and anything else keep repr()


def encode_value(obj):
	if _is_json_safe(obj): return _JSON_PREFIX + json.dumps(obj, separators=(',', ':'))
	return repr(obj)


def decode_value(raw):
	if raw is None: return None
	if raw.startswith(_JSON_PREFIX): return json.loads(raw[len(_JSON_PREFIX):])
	return literal_eval(raw)


def _read_row(key):
	"""The cache row for key, converting a row written by an older version on first read."""
	row = cache_get(_KEY_PREFIX + key)
	if row: return row
	old = cache_get(key)
	if not old: return None
	value = old['value']
	if value is not None:
		try: value = encode_value(literal_eval(value))
		except Exception: return None # unreadable old row: treat as a miss
	cache_insert(_KEY_PREFIX + key, value, date=old['date'], replaces=key)
	return {'key': _KEY_PREFIX + key, 'value': value, 'date': old['date']}


def _is_corrupt_error(exc):
	if not isinstance(exc, db.DatabaseError): return False
	msg = str(exc).lower()
	return any(marker in msg for marker in _CORRUPT_MARKERS)


def _close_quietly(dbcur, dbcon):
	try:
		if dbcur: dbcur.close()
	except: pass
	try:
		if dbcon: dbcon.close()
	except: pass


def _recover_corrupt_cache(exc):
	"""Delete a corrupt cache.db so the next connection creates a fresh one.

	cache.db only holds re-fetchable data, so losing it is safe. The caller must
	close its own connection first (Windows cannot delete an open file). Returns
	True when the file was removed now or by another thread moments ago.
	"""
	from resources.lib.modules import log_utils
	_mem_cache_clear()
	with _recovery_lock:
		if time() - _last_recovery[0] < _RECOVERY_DEBOUNCE: return True
		removed = False
		for path in (control.cacheFile, control.cacheFile + '-journal', control.cacheFile + '-wal', control.cacheFile + '-shm'):
			try:
				if os.path.exists(path):
					os.remove(path)
					if path == control.cacheFile: removed = True
			except Exception as remove_exc:
				log_utils.log('CACHE: could not delete corrupt %s: %s' % (path, remove_exc), level=log_utils.LOGWARNING)
		if removed or not os.path.exists(control.cacheFile):
			_wal_initialized.pop(control.cacheFile, None)
			_last_recovery[0] = time()
			log_utils.log('CACHE: cache.db was corrupt (%s); deleted it so a fresh cache is created' % exc, level=log_utils.LOGWARNING)
			return True
		return False


_last_build_prune = [0.0]


def _prune_stale_build_files(max_age_sec=86400, exclude_path=None):
	now = time()
	if (now - _last_build_prune[0]) < 600:
		return
	_last_build_prune[0] = now
	try:
		cache_dir = os.path.dirname(control.cacheFile)
		build_prefix = os.path.basename(control.cacheFile) + '.build-'
		if not cache_dir or not os.path.isdir(cache_dir):
			return
		exclude_base = os.path.abspath(exclude_path) if exclude_path else ''
		for fname in os.listdir(cache_dir):
			if not fname.startswith(build_prefix):
				continue
			fpath = os.path.abspath(os.path.join(cache_dir, fname))
			if exclude_base and (fpath == exclude_base or fpath.startswith(exclude_base + '-')):
				continue
			try:
				if (now - os.path.getmtime(fpath)) > max_age_sec:
					os.remove(fpath)
			except OSError:
				pass
	except Exception:
		pass


def get_coalesced(function, duration, *args):
	"""Share overlapping progress rebuilds across Kodi Python invocations.

	The coordination database is separate from the metadata cache: no metadata
	write lock is held while fetching remote data. Stores only the completion
	timestamp (payload lives once in cache.db) to avoid double eMMC writes.
	"""
	started = time()
	key = _hash_function(function, args)
	if not control.existsPath(control.dataPath): control.makeFile(control.dataPath)
	path = control.cacheFile + '.build-' + _generate_md5(key)
	_prune_stale_build_files(exclude_path=path)
	con = db.connect(path, timeout=0.25)
	needs_vacuum = False
	try:
		while True:
			try:
				con.execute('BEGIN IMMEDIATE')
				break
			except db.OperationalError as exc:
				if 'locked' not in str(exc).lower() and 'busy' not in str(exc).lower(): raise
				if control.monitor.waitForAbort(0.1): return None
		cols = [r[1] for r in con.execute('PRAGMA table_info(result)').fetchall()]
		if 'value' in cols:
			con.execute('DROP TABLE result')
			needs_vacuum = True
		con.execute('CREATE TABLE IF NOT EXISTS result (id INTEGER PRIMARY KEY, completed REAL)')
		row = con.execute('SELECT completed FROM result WHERE id=1').fetchone()
		if row and row[0] >= started:
			cached_val = cache_existing(function, *args)
			if cached_val is not None:
				con.commit()
				if needs_vacuum:
					try: con.execute('VACUUM')
					except Exception: pass
				return cached_val
		result = get(function, duration, *args)
		if result is not None:
			con.execute('INSERT OR REPLACE INTO result (id, completed) VALUES (1, ?)', (time(),))
		con.commit()
		if needs_vacuum:
			try: con.execute('VACUUM')
			except Exception: pass
		return result
	finally:
		con.close()


def _try_migrate_row_to_json(key, encoded, expected_date, expected_len):
	"""Best-effort in-place upgrade of a large legacy repr() row to fast JSON (preserves date).

	Guarded by date, byte length, and non-JSON prefix so a slow reader can never
	overwrite fresher data written concurrently by another invocation or service.py.
	"""
	wcon = None
	wcur = None
	try:
		wcon = get_connection(timeout=0.1)
		wcur = get_connection_cursor(wcon)
		wcur.execute(
			'''UPDATE cache SET value=?
			   WHERE key=? AND date=? AND length(value)=? AND substr(value, 1, ?) != ?''',
			(encoded, key, expected_date, expected_len, len(_JSON_PREFIX), _JSON_PREFIX)
		)
		wcon.commit()
		return wcur.rowcount > 0
	except Exception:
		return False
	finally:
		_close_quietly(wcur, wcon)


def _cache_get_parsed(key):
	"""Return (date, cloned_value) for key using a bounded in-process cache validated against SQLite rowid/date/len."""
	dbcon = None
	dbcur = None
	try:
		mkey = (control.cacheFile, key)
		with _mem_lock:
			has_mem = mkey in _mem_cache
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		if has_mem:
			try:
				meta = dbcur.execute('''SELECT rowid, date, length(value) AS vlen FROM cache WHERE key=?''', (key,)).fetchone()
			except db.OperationalError as exc:
				if 'no such table' in str(exc).lower():
					return None
				raise
			if not meta:
				_mem_cache_pop(key)
				return None
			sig = (_cache_file_inode(), meta['rowid'], meta['date'], meta['vlen'])
			cached_val = None
			is_hit = False
			with _mem_lock:
				hit = _mem_cache.get(mkey)
				if hit is not None and hit[0] == sig:
					# Refresh LRU recency
					_mem_cache.pop(mkey, None)
					_mem_cache[mkey] = hit
					cached_val = hit[1]
					is_hit = True
			if is_hit:
				return (meta['date'], _clone_cached(cached_val))
		try:
			row = dbcur.execute('''SELECT rowid, date, value FROM cache WHERE key=?''', (key,)).fetchone()
		except db.OperationalError as exc:
			if 'no such table' in str(exc).lower():
				return None
			raise
		if not row:
			_mem_cache_pop(key)
			return None
		raw_val = row['value']
		if raw_val is None:
			parsed = None
			parse_ok = True
		else:
			try:
				parsed = decode_value(raw_val)
				parse_ok = True
			except Exception:
				parsed = None
				parse_ok = False
		if parse_ok:
			if (isinstance(raw_val, str) and not raw_val.startswith(_JSON_PREFIX)
					and len(raw_val) >= _MIGRATE_MIN_BYTES and _is_json_safe(parsed)):
				migrated = _JSON_PREFIX + json.dumps(parsed, separators=(',', ':'), ensure_ascii=False)
				_close_quietly(dbcur, dbcon)
				dbcur = dbcon = None
				if _try_migrate_row_to_json(key, migrated, row['date'], len(raw_val)):
					raw_val = migrated
			row_sig = (_cache_file_inode(), row['rowid'], row['date'], len(raw_val) if raw_val is not None else None)
			with _mem_lock:
				_mem_cache.pop(mkey, None)
				_mem_cache[mkey] = (row_sig, parsed)
				while len(_mem_cache) > _MEM_CACHE_MAX:
					_mem_cache.pop(next(iter(_mem_cache)), None)
		return (row['date'], _clone_cached(parsed))
	except Exception as exc:
		if _is_corrupt_error(exc):
			_close_quietly(dbcur, dbcon)
			dbcur = dbcon = None
			_recover_corrupt_cache(exc)
			return None
		from resources.lib.modules import log_utils
		log_utils.error()
		return None
	finally:
		_close_quietly(dbcur, dbcon)


def get(function, duration, *args):
	"""
	:param function: Function to be executed
	:param duration: Duration of validity of cache in hours
	:param args: Optional arguments for the provided function
	"""
	try:
		key = _hash_function(function, args)
		parsed_entry = _cache_get_parsed(key)
		cache_hit = parsed_entry is not None
		result = None
		if cache_hit:
			cached_date, result = parsed_entry
			if _is_cache_valid(cached_date, duration):
				return result

		raw_fresh = function(*args) # may need a try-except block for server timeouts

		if cache_hit and isinstance(result, (list, tuple)) and len(result) == 1 and raw_fresh == []: # fix for syncSeason mark unwatched season when it's the last item remaining
			if isinstance(result[0], str) and result[0].isdigit():
				remove(function, *args)
				return []

		invalid = (raw_fresh is None or raw_fresh == '' or raw_fresh == [] or raw_fresh == {} or raw_fresh == 'None')

		if invalid: # If the cache is old, but we didn't get "fresh_result", return the old cache
			if cache_hit: return result
			else: return None # do not cache_insert() None type, sometimes servers just down momentarily
		else:
			encoded = encode_value(raw_fresh)
			if '404:NOT FOUND' in encoded:
				cache_insert(key, None) # cache_insert() "404:NOT FOUND" cases only as None type
				return None
			cache_insert(key, encoded)
			return raw_fresh
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return None


def get_lazy(func_name, loader, duration, *args):
	"""Like get(), but avoids importing/resolving loader's module on a valid cache hit."""
	try:
		key = func_name + _generate_md5((args,))
		parsed_entry = _cache_get_parsed(key)
		if parsed_entry is not None and _is_cache_valid(parsed_entry[0], duration):
			return parsed_entry[1]
	except Exception:
		pass
	return get(loader(), duration, *args)


def _is_cache_valid(cached_time, cache_timeout):
	now = int(time())
	diff = now - cached_time
	return (cache_timeout * 3600) > diff

def timeout(function, *args):
	dbcon = None
	dbcur = None
	try:
		key = _hash_function(function, args)
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		try:
			row = dbcur.execute('''SELECT date FROM cache WHERE key=?''', (key,)).fetchone()
		except db.OperationalError as exc:
			if 'no such table' in str(exc).lower():
				return 0
			raise
		return int(row['date']) if row and row.get('date') is not None else 0
	except Exception as exc:
		if _is_corrupt_error(exc):
			_close_quietly(dbcur, dbcon)
			dbcur = dbcon = None
			_recover_corrupt_cache(exc)
			return 0
		from resources.lib.modules import log_utils
		log_utils.error()
		return 0
	finally:
		_close_quietly(dbcur, dbcon)

def cache_existing(function, *args):
	try:
		parsed_entry = _cache_get_parsed(_hash_function(function, args))
		if parsed_entry is not None: return parsed_entry[1]
		else: return None
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return None


def cache_existing_with_date(function, *args):
	"""Return (cached_date, value) in a single SQLite open, or (0, None) on miss."""
	try:
		parsed_entry = _cache_get_parsed(_hash_function(function, args))
		if parsed_entry is not None:
			return int(parsed_entry[0] or 0), parsed_entry[1]
		return 0, None
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return 0, None

def cache_get(key):
	dbcon = None
	dbcur = None
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='cache';''').fetchone()
		if not ck_table: return None
		results = dbcur.execute('''SELECT * FROM cache WHERE key=?''', (key,)).fetchone()
		return results
	except Exception as exc:
		if _is_corrupt_error(exc):
			_close_quietly(dbcur, dbcon)
			dbcur = dbcon = None
			_recover_corrupt_cache(exc)
			return None # treat as a cache miss; the caller fetches fresh data
		from resources.lib.modules import log_utils
		log_utils.error()
		return None
	finally:
		_close_quietly(dbcur, dbcon)

def cache_insert(key, value, _retry=True, date=None, replaces=None):
	# replaces: an older-format key for the same entry, deleted in the same transaction.
	dbcon = None
	dbcur = None
	_mem_cache_pop(key)
	try:
		# In WAL mode readers never block on writers; 2.0s ensures 20-40 concurrent
		# super_info() worker threads persist all rows without timing out on flash storage.
		dbcon = get_connection(timeout=2.0)
		dbcur = get_connection_cursor(dbcon)
		now = int(time()) if date is None else int(date)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS cache (key TEXT, value TEXT, date INTEGER, UNIQUE(key));''')
		dbcur.execute('''INSERT OR REPLACE INTO cache Values (?, ?, ?)''', (key, value, now))
		if replaces: dbcur.execute('''DELETE FROM cache WHERE key=?''', (replaces,))
		dbcur.connection.commit()
	except Exception as exc:
		if _is_corrupt_error(exc):
			_close_quietly(dbcur, dbcon)
			dbcur = dbcon = None
			# Retry once against the fresh file so this result is not lost.
			if _recover_corrupt_cache(exc) and _retry: cache_insert(key, value, _retry=False, date=date)
		elif isinstance(exc, db.OperationalError) and ('locked' in str(exc).lower() or 'busy' in str(exc).lower()):
			pass # A contended optional write must not flood the log with tracebacks.
		else:
			from resources.lib.modules import log_utils
			log_utils.error()
	finally:
		_close_quietly(dbcur, dbcon)


def cache_update_value(key, value, expected_date=None):
	"""Update an existing cache row's value while preserving its original sync date timestamp."""
	dbcon = None
	dbcur = None
	try:
		_mem_cache_pop(key)
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		if expected_date is not None:
			dbcur.execute('''UPDATE cache SET value=? WHERE key=? AND date=?''', (value, key, int(expected_date)))
		else:
			dbcur.execute('''UPDATE cache SET value=? WHERE key=?''', (value, key))
		updated = dbcur.rowcount > 0
		dbcur.connection.commit()
		return updated
	except Exception as exc:
		if _is_corrupt_error(exc):
			_close_quietly(dbcur, dbcon)
			dbcur = dbcon = None
			_recover_corrupt_cache(exc)
		else:
			from resources.lib.modules import log_utils
			log_utils.error()
		return False
	finally:
		_close_quietly(dbcur, dbcon)


def remove(function, *args):
	dbcon = None
	dbcur = None
	try:
		key = _hash_function(function, args)
		_mem_cache_pop(key)
		key_exists = cache_get(key)
		if key_exists:
			dbcon = get_connection()
			dbcur = get_connection_cursor(dbcon)
			dbcur.execute('''DELETE FROM cache WHERE key=?''', (key,))
			dbcur.connection.commit()
	except Exception as exc:
		if _is_corrupt_error(exc):
			_close_quietly(dbcur, dbcon)
			dbcur = dbcon = None
			_recover_corrupt_cache(exc) # the entry is gone with the file
		else:
			from resources.lib.modules import log_utils
			log_utils.error()
	_close_quietly(dbcur, dbcon)

def _hash_function(function_instance, *args):
	return _get_function_name(function_instance) + _generate_md5(args)

def _get_function_name(function_instance):
	return re_sub(r'.+\smethod\s|.+function\s|\sat\s.+|\sof\s.+', '', repr(function_instance))

def _generate_md5(*args):
	md5_hash = md5()
	try: [md5_hash.update(str(arg)) for arg in args]
	except: [md5_hash.update(str(arg).encode('utf-8')) for arg in args]
	return str(md5_hash.hexdigest())

def cache_clear(flush_only=False):
	_mem_cache_clear()
	try:
		from resources.lib.modules import trakt_activities
		trakt_activities.invalidate()
	except Exception: pass
	cleared = False
	dbcon = None
	dbcur = None
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		if flush_only:
			dbcur.execute('''DELETE FROM cache''')
			dbcur.connection.commit() # added this for what looks like a 19 bug not found in 18, normal commit is at end
			dbcur.execute('''VACUUM''')
			cleared = True
		else:
			dbcur.execute('''DROP TABLE IF EXISTS cache''')
			dbcur.execute('''VACUUM''')
			dbcur.connection.commit()
			cleared = True
	except Exception as exc:
		if _is_corrupt_error(exc):
			# DROP/VACUUM cannot run on a damaged file; deleting it clears the cache.
			_close_quietly(dbcur, dbcon)
			dbcur = dbcon = None
			with _recovery_lock: _last_recovery[0] = 0.0 # an explicit clear must not be debounced
			cleared = _recover_corrupt_cache(exc)
		else:
			from resources.lib.modules import log_utils
			log_utils.error()
			cleared = False
	finally:
		_close_quietly(dbcur, dbcon)
	try:
		cache_dir = os.path.dirname(control.cacheFile)
		build_prefix = os.path.basename(control.cacheFile) + '.build-'
		if cache_dir and os.path.isdir(cache_dir):
			for fname in os.listdir(cache_dir):
				if fname.startswith(build_prefix):
					try: os.remove(os.path.join(cache_dir, fname))
					except OSError: pass
	except Exception:
		pass
	return cleared

def clearMovieCache():
	cleared = False
	try:
		if not control.existsPath(control.dataPath): control.makeFile(control.dataPath)
		dbcon = db.connect(control.libCacheSimilar)
		dbcur = dbcon.cursor()
		dbcur.execute('''DROP TABLE IF EXISTS movies''')
		dbcur.connection.commit()
		cleared = True
	except: 
		from resources.lib.modules import log_utils
		log_utils.error()
		cleared = False
	return cleared

_wal_initialized = {}


def get_connection(timeout=60):
	if not control.existsPath(control.dataPath): control.makeFile(control.dataPath)
	sig = _cache_file_inode()
	dbcon = db.connect(control.cacheFile, timeout=timeout)
	try:
		if not sig or _wal_initialized.get(control.cacheFile) != sig:
			try:
				row = dbcon.execute('''PRAGMA journal_mode = WAL''').fetchone()
				if row and str(row[0]).lower() == 'wal':
					new_sig = _cache_file_inode()
					if new_sig:
						_wal_initialized[control.cacheFile] = new_sig
			except db.OperationalError:
				pass
		dbcon.execute('''PRAGMA synchronous = NORMAL''')
		dbcon.execute('''PRAGMA temp_store = memory''')
	except:
		dbcon.close()
		raise
	dbcon.row_factory = _dict_factory
	return dbcon

def get_connection_cursor(dbcon):
	dbcur = dbcon.cursor()
	return dbcur

def _dict_factory(cursor, row):
	d = {}
	for idx, col in enumerate(cursor.description): d[col[0]] = row[idx]
	return d

##################
def cache_clear_search():
	cleared = False
	try:
		dbcon = get_connection_search()
		dbcur = dbcon.cursor()
		for t in ('movies', 'tvshow', 'combined', 'collections', 'furk', 'easynews'):
			dbcur.execute('''DROP TABLE IF EXISTS {}'''.format(t))
		dbcur.execute('''VACUUM''')
		dbcur.connection.commit()
		cleared = True
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		cleared = False
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	if cleared:
		control.safe_container_refresh()
	return cleared

def cache_clear_SearchPhrase(table, key):
	cleared = False
	try:
		dbcon = get_connection_search()
		dbcur = dbcon.cursor()
		dbcur.execute('''DELETE FROM {} WHERE LOWER(term)=LOWER(?);'''.format(table), (key,)) # also removes case variants
		dbcur.connection.commit()
		control.refresh()
		cleared = True
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		cleared = False
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return cleared

def get_connection_search():
	control.makeFile(control.dataPath)
	conn = db.connect(control.searchFile)
	conn.row_factory = _dict_factory
	return conn
#added to clear old artwork
def cache_clear_thumbnails():
	cleared = False
	thumbnailsPath = xbmcvfs.translatePath('special://profile/Thumbnails/')
	databasePath  = xbmcvfs.translatePath('special://profile/Database/')
	addonPath = xbmcvfs.translatePath('special://home/addons')
	try:
		dbcon = sqlite3.connect(databasePath+'/Textures13.db')
		dbcur = dbcon.cursor()
		icon = dbcur.execute("SELECT cachedurl FROM texture WHERE url ='" + addonPath + "/plugin.video.umbrella/icon.png';").fetchone()
		fanart = dbcur.execute("SELECT cachedurl FROM texture WHERE url ='" + addonPath + "/plugin.video.umbrella/fanart.jpg';").fetchone()
		if icon is not None:
			if xbmcvfs.exists(thumbnailsPath + icon[0]):
				xbmcvfs.delete(thumbnailsPath + icon[0])
			dbcur.execute("DELETE FROM texture WHERE url ='" + addonPath + "/plugin.video.umbrella/icon.png';") #delete the icon
		if fanart is not None:
			if xbmcvfs.exists(thumbnailsPath + fanart[0]):
				xbmcvfs.delete(thumbnailsPath + fanart[0])
			dbcur.execute("DELETE FROM texture WHERE url ='" + addonPath + "/plugin.video.umbrella/fanart.jpg';") #delete the fanart
		dbcon.close()
		cleared = True
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		cleared = False
	return cleared

##################
def cache_clear_bookmarks():
	cleared = False
	try:
		dbcon = get_connection_bookmarks()
		dbcur = dbcon.cursor()
		dbcur.execute('''DROP TABLE IF EXISTS bookmark''')
		dbcur.execute('''VACUUM''')
		dbcur.connection.commit()
		cleared = True
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		cleared = False
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return cleared

def cache_clear_bookmark(name, year='0'):
	cleared = False
	try:
		dbcon = get_connection_bookmarks()
		dbcur = dbcon.cursor()
		# idFile = md5()
		# for i in name: idFile.update(str(i))
		# for i in year: idFile.update(str(i))
		# idFile = str(idFile.hexdigest())
		# dbcur.execute("DELETE FROM bookmark WHERE idFile = '%s'" % idFile)
		years = [str(year), str(int(year)+1), str(int(year)-1)]
		dbcur.execute('''DELETE FROM bookmark WHERE Name="%s" AND year IN (%s)''' % (name, ','.join(i for i in years)))
		dbcur.connection.commit()
		control.refresh()
		control.trigger_widget_refresh()
		cleared = True
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		cleared = False
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return cleared

def get_connection_bookmarks():
	control.makeFile(control.dataPath)
	conn = db.connect(control.bookmarksFile)
	conn.row_factory = _dict_factory
	return conn
##################
def clear_local_bookmarks(): # clear all umbrella bookmarks from kodi database
	dbcon = dbcur = None
	try:
		dbcon = db.connect(get_video_database_path())
		dbcur = dbcon.cursor()
		dbcur.execute('''SELECT * FROM files WHERE strFilename LIKE "%plugin.video.umbrella%"''')
		file_ids = [str(i[0]) for i in dbcur.fetchall()]
		if not file_ids: return
		for table in ('bookmark', 'streamdetails', 'files'):
			dbcur.execute('''DELETE FROM {} WHERE idFile IN ({})'''.format(table, ','.join(file_ids)))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try:
			if dbcur: dbcur.close()
			if dbcon: dbcon.close()
		except: pass

def clear_local_bookmark(url): # clear all item specific bookmarks from kodi database
	try:
		dbcon = db.connect(get_video_database_path())
		dbcur = dbcon.cursor()
		dbcur.execute('''SELECT * FROM files WHERE strFilename LIKE "%{}%"'''.format(url))
		file_ids = [str(i[0]) for i in dbcur.fetchall()]
		if not file_ids: return
		for table in ('bookmark', 'streamdetails', 'files'):
			dbcur.execute('''DELETE FROM {} WHERE idFile IN ({})'''.format(table, ','.join(file_ids)))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def get_video_database_path():
	databaseFound = False
	try:
		database_path = control.absPath(control.joinPath(control.dataPath, '..', '..', 'Database', )) # doesn't work with mysql
		# path_db = 'special://profile/Database/%s' % db_name
		def find(pattern, path):
			result = []
			for root, dirs, files in os.walk(path):
				for name in files:
					if fnmatch.fnmatch(name, pattern):
						result.append(os.path.join(root, name))
			return result
		databasefile = find('MyVideos*.db', database_path)
		databasefile.sort(reverse=True)
		database_path_final = databasefile[0]
		#from resources.lib.modules import log_utils
		#log_utils.log('Umbrella MyVideos file path: %s' % str(database_path_final), 1)
		databaseFound = True
	except:
		#from resources.lib.modules import log_utils
		#log_utils.log('Umbrella MyVideos file path exception manual selection needed', 1)
		databaseFound = False
	if databaseFound == False:
		kodi_version = control.getKodiVersion()
		if kodi_version == 17: database_path_final = control.joinPath(database_path, 'MyVideos107.db')
		elif kodi_version == 18: database_path_final = control.joinPath(database_path, 'MyVideos116.db')
		elif kodi_version == 19: database_path_final = control.joinPath(database_path, 'MyVideos119.db')
		elif kodi_version == 20: database_path_final = control.joinPath(database_path, 'MyVideos121.db')
		elif kodi_version == 21: database_path_final = control.joinPath(database_path, 'MyVideos131.db')
	return database_path_final
##################

def clrCache_version_update(clr_providers=False, clr_metacache=False, clr_cache=False, clr_search=False, clr_bookmarks=False):
	try:
		if clr_providers:
			from resources.lib.database import providerscache
			providerscache.cache_clear_providers()
		if clr_metacache:
			from resources.lib.database import metacache
			metacache.cache_clear_meta()
		if clr_cache: cache_clear(flush_only=True)
		if clr_search: cache_clear_search()
		if clr_bookmarks: cache_clear_bookmarks()
		control.notification(message='Forced cache clear for version update complete.')
		from resources.lib.modules import log_utils
		log_utils.log('Forced cache clear for version update complete.', level=log_utils.LOGDEBUG)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def update_cache_version():
	versionFile = control.joinPath(control.dataPath, 'cache.v')
	try:
		if not control.existsPath(versionFile):
			f = open(versionFile, 'w')
			f.close()
	except:
		from resources.lib.modules import log_utils
		log_utils.log('Umbrella Addon Data Path Does not Exist. Creating Folder....', __name__, level=log_utils.LOGDEBUG)
		ad_folder = control.transPath('special://profile/addon_data/plugin.video.umbrella')
		control.makeDirs(ad_folder)
	try:
		with open(versionFile, 'r') as fh: oldVersion = fh.read()
	except: oldVersion = '0'
	try:
		curVersion = control.getUmbrellaVersion()
		if oldVersion != curVersion:
			with open(versionFile, 'w') as fh: fh.write(curVersion)
			return oldVersion, True
		else: return oldVersion, False
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return oldVersion, False

def get_cache_version():
	versionFile = control.joinPath(control.dataPath, 'cache.v')
	try:
		if not control.existsPath(versionFile):
			f = open(versionFile, 'w')
			f.close()
	except:
		from resources.lib.modules import log_utils
		log_utils.log('Umbrella Addon Data Path Does not Exist. Creating Folder....', __name__, log_utils.LOGDEBUG)
		ad_folder = control.transPath('special://profile/addon_data/plugin.video.umbrella')
		control.makeDirs(ad_folder)
	try:
		with open(versionFile, 'r') as fh: oldVersion = fh.read()
	except: oldVersion = '0'
	return oldVersion
