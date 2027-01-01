# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""

from hashlib import md5
from re import sub as re_sub
from time import time
from sqlite3 import dbapi2 as db
from resources.lib.database.cache import encode_value, decode_value
from resources.lib.modules.control import existsPath, dataPath, makeFile, providercacheFile


def get(function, duration, *args):
	"""
	:param function: Function to be executed
	:param duration: Duration of validity of cache in hours
	:param args: Optional arguments for the provided function
	"""
	try:
		rev_args = args[:9] # discard extra args after "premiered" in getSources() from hash/key so preScrape cache key is the same.
		key = _hash_function(function, rev_args)
		cache_result = cache_get(key)
		result = None
		if cache_result:
			try: result = decode_value(cache_result['value'])
			except Exception: result = None
			if _is_cache_valid(cache_result['date'], duration):
				return result

		raw_fresh = function(*args) # may need a try-except block for server timeouts
		invalid = (raw_fresh is None or raw_fresh == '' or raw_fresh == [] or raw_fresh == {} or raw_fresh == 'None')

		if invalid: # If the cache is old, but we didn't get "fresh_result", return the old cache
			if cache_result: return result
			else: return None # do not cache_insert() None type, sometimes servers just down momentarily
		else:
			cache_insert(key, encode_value(raw_fresh))
			return raw_fresh
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return None

def cache_get(key):
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='cache';''').fetchone()
		if not ck_table: return None
		results = dbcur.execute('''SELECT * FROM cache WHERE key=?''', (key,)).fetchone()
		return results
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return None
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def cache_insert(key, value):
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		now = int(time())
		dbcur.execute('''CREATE TABLE IF NOT EXISTS cache (key TEXT, value TEXT, date INTEGER, UNIQUE(key));''')
		dbcur.execute('''INSERT OR REPLACE INTO cache Values (?, ?, ?)''', (key, value, now))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def remove(function, *args):
	try:
		key = _hash_function(function, args)
		key_exists = cache_get(key)
		if key_exists:
			dbcon = get_connection()
			dbcur = get_connection_cursor(dbcon)
			dbcur.execute('''DELETE FROM cache WHERE key=?''', (key,))
			dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	try: dbcur.close() ; dbcon.close()
	except: pass

def cache_clear_providers():
	cleared = False
	dbcon = dbcur = None
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		for t in ('cache', 'rel_src', 'rel_url', 'pack_cache'): # rel_url table was removed 11-8-21
			dbcur.execute('''DROP TABLE IF EXISTS {}'''.format(t))
		dbcur.execute('''VACUUM''')
		dbcur.connection.commit()
		cleared = True
	except Exception:
		from resources.lib.modules import log_utils
		log_utils.error()
		cleared = False
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return cleared

import os as _os
_wal_initialized = {}


def _file_sig(path):
	try:
		st = _os.stat(path)
		return st.st_ino if st.st_ino else (0, st.st_mtime_ns)
	except OSError:
		return None


def get_connection(dict_rows=True):
	if not existsPath(dataPath): makeFile(dataPath)
	sig = _file_sig(providercacheFile)
	dbcon = db.connect(providercacheFile, timeout=60) # added timeout 3/23/21 for concurrency with threads
	if not sig or _wal_initialized.get(providercacheFile) != sig:
		try:
			row = dbcon.execute('''PRAGMA journal_mode = WAL''').fetchone()
			if row and str(row[0]).lower() == 'wal':
				new_sig = _file_sig(providercacheFile)
				if new_sig:
					_wal_initialized[providercacheFile] = new_sig
		except Exception:
			pass
	try:
		dbcon.execute('''PRAGMA synchronous = NORMAL''')
		dbcon.execute('''PRAGMA temp_store = memory''')
	except Exception:
		pass
	if dict_rows:
		dbcon.row_factory = _dict_factory
	return dbcon

def get_connection_cursor(dbcon):
	dbcur = dbcon.cursor()
	return dbcur

def _dict_factory(cursor, row):
	d = {}
	for idx, col in enumerate(cursor.description): d[col[0]] = row[idx]
	return d

def _hash_function(function_instance, *args):
	from resources.lib.modules.episode_mapping import supported
	if getattr(function_instance, '__name__', '') == 'getSources' and args and len(args[0]) >= 9:
		values = args[0]
		if values[7] is not None and supported(values[3]):
			args = (tuple(values[:9]) + ('anthology-v1',),)
	return _get_function_name(function_instance) + _generate_md5(args)

def _get_function_name(function_instance):
	return re_sub(r'.+\smethod\s|.+function\s|\sat\s.+|\sof\s.+', '', repr(function_instance))

def _generate_md5(*args):
	md5_hash = md5()
	try: [md5_hash.update(str(arg)) for arg in args]
	except: [md5_hash.update(str(arg).encode('utf-8')) for arg in args]
	return str(md5_hash.hexdigest())

def _is_cache_valid(cached_time, cache_timeout):
	now = int(time())
	diff = now - cached_time
	return (cache_timeout * 3600) > diff