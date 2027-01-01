# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""

from ast import literal_eval
from hashlib import md5
import json
import os
from re import sub as re_sub
import threading
from time import time

from datetime import datetime
from sqlite3 import dbapi2 as db
from resources.lib.modules import cleandate
from resources.lib.modules.control import existsPath, dataPath, makeFile, traktSyncFile, setting as getSetting

_JSON_PREFIX = '__UMBRELLA_JSON__:'
_SHOWS_PREFIX = '__UMBRELLA_TS_SHOWS__:'
_SEASONS_PREFIX = '__UMBRELLA_TS_SEASONS__:'
_PREFIX_MAGIC = '__UMBRELLA_'
_MIGRATE_MIN_BYTES = 8192
_MEM_CACHE_MAX = 8
_mem_lock = threading.Lock()
_mem_cache = {}
_IMMUTABLE_SCALARS = frozenset((str, int, float, bool, bytes, type(None)))


def _is_json_safe(obj):
	"""Return True iff obj round-trips losslessly through plain JSON."""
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


def _is_sync_shows_shape(obj):
	"""Return True iff obj matches syncTVShows' list of (ids_dict, aired_int, {season_int: [(a, b), ...]})."""
	if type(obj) is not list or not obj:
		return False
	for entry in obj:
		if type(entry) is not tuple or len(entry) != 3:
			return False
		ids, aired, ep_map = entry
		if type(ids) is not dict or type(aired) is not int or type(ep_map) is not dict:
			return False
		if not all(type(k) is str and _is_json_safe(v) for k, v in ids.items()):
			return False
		for snum, ranges in ep_map.items():
			if type(snum) is not int or type(ranges) is not list:
				return False
			for r in ranges:
				if type(r) is not tuple or len(r) != 2 or type(r[0]) is not int or type(r[1]) is not int:
					return False
	return True


def _is_sync_seasons_shape(obj):
	"""Return True iff obj matches syncSeasons' [watched_str_list, {season_int: counts_dict}]."""
	if type(obj) is not list or len(obj) != 2:
		return False
	watched_list, counts = obj
	if type(watched_list) is not list or type(counts) is not dict:
		return False
	if not all(type(x) is str for x in watched_list):
		return False
	for snum, cdict in counts.items():
		if type(snum) is not int or type(cdict) is not dict or not _is_json_safe(cdict):
			return False
	return True


def encode_value(obj):
	"""Serialize watched-table values using C-accelerated JSON when lossless, else repr()."""
	if _is_json_safe(obj):
		return _JSON_PREFIX + json.dumps(obj, separators=(',', ':'), ensure_ascii=False)
	if _is_sync_seasons_shape(obj):
		payload = [obj[0], [[snum, cdict] for snum, cdict in obj[1].items()]]
		return _SEASONS_PREFIX + json.dumps(payload, separators=(',', ':'), ensure_ascii=False)
	if _is_sync_shows_shape(obj):
		payload = [
			[ids, aired, [[snum, [[a, b] for a, b in ranges]] for snum, ranges in ep_map.items()]]
			for ids, aired, ep_map in obj
		]
		return _SHOWS_PREFIX + json.dumps(payload, separators=(',', ':'), ensure_ascii=False)
	return repr(obj)


def decode_value(raw):
	"""Deserialize a value written by encode_value(), upstream json:, or legacy repr()."""
	if raw is None:
		return None
	if isinstance(raw, str):
		if raw.startswith(_JSON_PREFIX):
			return json.loads(raw[len(_JSON_PREFIX):])
		if raw.startswith('json:'):
			return json.loads(raw[5:])
		if raw.startswith(_SEASONS_PREFIX):
			parsed = json.loads(raw[len(_SEASONS_PREFIX):])
			return [parsed[0], {int(snum): cdict for snum, cdict in parsed[1]}]
		if raw.startswith(_SHOWS_PREFIX):
			parsed = json.loads(raw[len(_SHOWS_PREFIX):])
			return [
				(e[0], e[1], {int(snum): [(r[0], r[1]) for r in ranges] for snum, ranges in e[2]})
				for e in parsed
			]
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
	return obj


def _db_file_sig():
	try:
		st = os.stat(traktSyncFile)
		if st.st_ino:
			return st.st_ino
		return (0, st.st_mtime_ns, st.st_size)
	except OSError:
		return None


def _mem_cache_clear():
	with _mem_lock:
		_mem_cache.clear()


def _mem_cache_pop(key):
	with _mem_lock:
		_mem_cache.pop((traktSyncFile, key), None)


def fetch_bookmarks(imdb, tmdb='', tvdb='', season=None, episode=None, ret_all=None, ret_type='movies'):
	progress = '0'
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='bookmarks';''').fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS bookmarks (tvshowtitle TEXT, title TEXT, resume_id TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, season TEXT, episode TEXT, genre TEXT, mpaa TEXT, 
									studio TEXT, duration TEXT, percent_played TEXT, paused_at TEXT, UNIQUE(resume_id, imdb, tmdb, tvdb, season, episode));''')
			dbcur.connection.commit()
			return progress
		from resources.lib.modules import episode_mapping
		if not ret_all and episode and episode_mapping.supported(tmdb):
			return episode_mapping.bookmark(dbcur, 'trakt', tmdb, season, episode, ret_type)
		if ret_all:
			if ret_type == 'movies':
				match = dbcur.execute('''SELECT * FROM bookmarks WHERE (tvshowtitle='')''').fetchall()
				progress = [{'title': i[1], 'resume_id': i[2], 'imdb': i[3], 'tmdb': i[4], 'duration': int(i[11]) if i[11] else 0, 'progress': i[12], 'paused_at': i[13]} for i in match]
			else:
				match = dbcur.execute('''SELECT * FROM bookmarks WHERE NOT (tvshowtitle='')''').fetchall()
				progress = [{'tvshowtitle': i[0], 'title': i[1], 'resume_id': i[2], 'imdb': i[3], 'tmdb': i[4], 'tvdb': i[5], 'season': int(i[6]), 'episode': int(i[7]), 'genre': i[8], 'mpaa': i[9],
									'studio': i[10], 'duration': int(i[11]) if i[11] else 0, 'progress': i[12], 'paused_at': i[13]} for i in match]
			from resources.lib.modules.playback_progress import has_resume_progress
			progress = [i for i in progress if has_resume_progress(i['progress'])]
		else:
			if not episode:
				try: # Lookup both IMDb and TMDb first for more accurate movie match.
					match = dbcur.execute('''SELECT * FROM bookmarks WHERE (imdb=? AND tmdb=? AND NOT imdb='' AND NOT tmdb='')''', (imdb, tmdb)).fetchone()
					if ret_type == 'resume_info': progress = (match[1], match[2])
					else: progress = match[12]
				except:
					try:
						match = dbcur.execute('''SELECT * FROM bookmarks WHERE (imdb=? AND NOT imdb='')''', (imdb,)).fetchone()
						if ret_type == 'resume_info': progress = (match[1], match[2])
						else: progress = match[12]
					except: pass
			else:
				try: # Lookup both IMDb and TVDb first for more accurate episode match.
					match = dbcur.execute('''SELECT * FROM bookmarks WHERE (imdb=? AND tvdb=? AND season=? AND episode=? AND NOT imdb='' AND NOT tvdb='')''', (imdb, tvdb, season, episode)).fetchone()
					if ret_type == 'resume_info': 
						progress = (match[0], match[2])
						log_utils.log('Getting resume from database imdb. Match: %s' % (str(match)),1)
					else: progress = match[12]
				except:
					try:
						match = dbcur.execute('''SELECT * FROM bookmarks WHERE (tvdb=? AND season=? AND episode=? AND NOT tvdb='')''', (tvdb, season, episode)).fetchone()
						if ret_type == 'resume_info': 
							progress = (match[0], match[2])
							log_utils.log('Getting resume from database tvdb. Match: %s' % (str(match)),1)
						else: progress = match[12]
					except: pass
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return progress

def insert_bookmarks(items, new_scrobble=False):
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS bookmarks (tvshowtitle TEXT, title TEXT, resume_id TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, season TEXT, episode TEXT, genre TEXT, mpaa TEXT, 
								studio TEXT, duration TEXT, percent_played TEXT, paused_at TEXT, UNIQUE(resume_id, imdb, tmdb, tvdb, season, episode));''')
		dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
		if not new_scrobble:
			dbcur.execute('''DELETE FROM bookmarks''') # this just wipes the data but if table is corrupt this won't allow write to work
			dbcur.connection.commit() # added this for what looks like a 19 bug not found in 18, normal commit is at end
			dbcur.execute('''VACUUM''')
		from resources.lib.modules.playback_progress import has_resume_progress
		for i in items:
			if not has_resume_progress(i.get('progress')): continue
			tvshowtitle, tvdb, season, episode = '', '', '', ''
			if i.get('type') == 'episode':
				ids = i.get('show').get('ids')
				tvshowtitle, title, imdb, tmdb, tvdb, season, episode, mpaa, studio, duration = i.get('show').get('title'), i.get('episode').get('title'), str(ids.get('imdb', '')), str(ids.get('tmdb', '')), str(ids.get('tvdb', '')), \
				str(i.get('episode').get('season')), str(i.get('episode').get('number')), i.get('show').get('certification') or 'NR', i.get('show').get('network'), i.get('show').get('runtime')
				try: genre = ' / '.join([x.title() for x in i.get('show', {}).get('genres')]) or 'NA'
				except: genre = 'NA'
			else:
				ids = i.get('movie').get('ids')
				title, imdb, tmdb, mpaa, studio, duration = i.get('movie').get('title'), str(ids.get('imdb', '')), str(ids.get('tmdb', '')), i.get('movie').get('certification') or 'NR', '', i.get('movie').get('runtime')
				try: genre = ' / '.join([x.title() for x in i.get('movie', {}).get('genres')]) or 'NA'
				except: genre = 'NA'
			dbcur.execute('''INSERT OR REPLACE INTO bookmarks Values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', (tvshowtitle, title, i.get('id', ''), imdb, tmdb, tvdb, season, episode, genre, mpaa, studio, duration, i.get('progress', ''), i.get('paused_at', '')))
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_paused_at', timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def delete_bookmark(items):
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='bookmarks';''').fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS bookmarks (tvshowtitle TEXT, title TEXT, resume_id TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, season TEXT, episode TEXT, genre TEXT, mpaa TEXT, 
									studio TEXT, duration TEXT, percent_played TEXT, paused_at TEXT, UNIQUE(resume_id, imdb, tmdb, tvdb, season, episode));''')
			dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
			dbcur.connection.commit()
			return
		for i in items:
			if i.get('type') == 'episode':
				ids = i.get('show').get('ids')
				imdb, tvdb, season, episode, = str(ids.get('imdb', '')), str(ids.get('tvdb', '')), str(i.get('episode').get('season')), str(i.get('episode').get('number'))
			else:
				tvdb, season, episode = '', '', ''
				ids = i.get('movie').get('ids')
				imdb = str(ids.get('imdb', ''))
			try:
				from resources.lib.modules.episode_mapping import supported
				if i.get('type') == 'episode' and supported(ids.get('tmdb')):
					dbcur.execute('DELETE FROM bookmarks WHERE tmdb=? AND season=? AND episode=?', (str(ids['tmdb']), season, episode))
				else:
					dbcur.execute('''DELETE FROM bookmarks WHERE (imdb=? AND tvdb=? AND season=? AND episode=?)''', (imdb, tvdb, season, episode))
				dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_paused_at', i.get('paused_at', '')))
				dbcur.connection.commit()
			except: pass
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def fetch_liked_list(trakt_id, ret_all=False):
	liked_list = ''
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='liked_lists';''').fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS liked_lists (list_owner TEXT, list_owner_slug TEXT, list_name TEXT, trakt_id TEXT, content_type TEXT, item_count INTEGER, likes INTEGER, UNIQUE(trakt_id));''')
			dbcur.connection.commit()
			return liked_list
		if ret_all:
			try:
				match = dbcur.execute('''SELECT * FROM liked_lists WHERE NOT trakt_id=""''').fetchall()
				liked_list = [{'list_owner': i[0], 'list_owner_slug': i[1], 'list_name': i[2], 'trakt_id': i[3], 'content_type': i[4], 'item_count': i[5], 'likes': i[6]} for i in match]
			except: pass
		else:
			try:
				match = dbcur.execute('''SELECT * FROM liked_lists WHERE trakt_id=?;''', (trakt_id,)).fetchone()
				liked_list = match[3]
			except: pass
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return liked_list

def insert_liked_lists(items, new_sync=True):
	if not isinstance(items, list): return
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS liked_lists (list_owner TEXT, list_owner_slug TEXT, list_name TEXT, trakt_id TEXT, content_type TEXT, item_count INTEGER, likes INTEGER, UNIQUE(trakt_id));''')
		dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
		if new_sync:
			dbcur.execute('''DELETE FROM liked_lists''')
			dbcur.connection.commit() # added this for what looks like a 19 bug not found in 18, normal commit is at end
			dbcur.execute('''VACUUM''')
		for item in items:
			try:
				list_item = item.get('list', {})
				list_owner = list_item.get('user', {}).get('username', '')
				list_owner_slug = list_item.get('user', {}).get('ids', {}).get('slug', '')

				list_name = list_item.get('name', '')
				trakt_id = list_item.get('ids', {}).get('trakt', '')
				content_type = list_item.get('content_type', '')
				item_count = list_item.get('item_count', '')
				likes = list_item.get('likes', '')
				dbcur.execute('''INSERT OR REPLACE INTO liked_lists Values (?, ?, ?, ?, ?, ?, ?)''', (list_owner, list_owner_slug, list_name, trakt_id, content_type, item_count, likes))
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_liked_at', timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def delete_liked_list(trakt_id):
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='liked_lists';''').fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS liked_lists (list_owner TEXT, list_owner_slug TEXT, list_name TEXT, trakt_id TEXT, item_count INTEGER, likes INTEGER, UNIQUE(trakt_id));''')
			dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
			dbcur.connection.commit()
			return
		dbcur.execute('''DELETE FROM liked_lists WHERE trakt_id=?;''', (trakt_id,))
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_liked_at', timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def fetch_hidden_progress():
	list = ''
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='hiddenProgress';''').fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS hiddenProgress (title TEXT, year TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, trakt TEXT, hidden_at TEXT, UNIQUE(imdb, tmdb, tvdb, trakt));''')
			dbcur.connection.commit()
			return list
		try:
			match = dbcur.execute('''SELECT * FROM hiddenProgress WHERE NOT title=""''').fetchall()
			list = [{'title': i[0], 'year': i[1], 'imdb': i[2], 'tmdb': i[3], 'tvdb': i[4], 'trakt': i[5], 'added': i[6]} for i in match]
		except: pass
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return list

def insert_hidden_progress(items, new_sync=True):
	if not isinstance(items, list):
		return  # Don't wipe existing table if API call failed
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS hiddenProgress (title TEXT, year TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, trakt TEXT, hidden_at TEXT, UNIQUE(imdb, tmdb, tvdb, trakt));''')
		dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
		if new_sync:
			dbcur.execute('''DELETE FROM hiddenProgress''')
			dbcur.connection.commit() # added this for what looks like a 19 bug not found in 18, normal commit is at end
			dbcur.execute('''VACUUM''')
		for i in items:
			try:
				item = i.get('show')
				title = item.get('title')
				year = item.get('year', '') or ''
				ids = item.get('ids')
				imdb = ids.get('imdb', '')
				tmdb = ids.get('tmdb', '')
				tvdb = ids.get('tvdb', '')
				trakt = ids.get('trakt', '')
				hidden_at = i.get('hidden_at', '')
				dbcur.execute('''INSERT OR REPLACE INTO hiddenProgress Values (?, ?, ?, ?, ?, ?, ?)''', (title, year, imdb, tmdb, tvdb, trakt, hidden_at))
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_hiddenProgress_at', timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def delete_hidden_progress(items):
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='hiddenProgress';''').fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS hiddenProgress (title TEXT, year TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, trakt TEXT, hidden_at TEXT, UNIQUE(imdb, tmdb, tvdb, trakt));''')
			dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
			dbcur.connection.commit()
			return
		for item in items: # item is tvdb_id in list
			try:
				dbcur.execute('''DELETE FROM hiddenProgress WHERE tvdb=?;''', (item,))
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_hiddenProgress_at', timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def fetch_collection(table):
	list = ''
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name=?;''', (table,)).fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS %s (title TEXT, year TEXT, premiered TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, trakt TEXT, rating FLOAT, votes INTEGER, collected_at TEXT, UNIQUE(imdb, tmdb, tvdb, trakt));''' % table)
			dbcur.connection.commit()
			return list
		try:
			match = dbcur.execute('''SELECT * FROM %s WHERE NOT title=""''' % table).fetchall()
			list = [{'title': i[0], 'year': i[1], 'premiered': i[2], 'imdb': i[3], 'tmdb': i[4], 'tvdb': i[5], 'trakt': i[6], 'rating': i[7], 'votes': i[8], 'added': i[9]} for i in match]
		except: pass
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return list

def insert_collection(items, table, new_sync=True):
	if not isinstance(items, list): return
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS %s (title TEXT, year TEXT, premiered TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, trakt TEXT, rating FLOAT, votes INTEGER, collected_at TEXT, UNIQUE(imdb, tmdb, tvdb, trakt));''' % table)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
		if new_sync:
			dbcur.execute('''DELETE FROM %s''' % table)
			dbcur.connection.commit() # added this for what looks like a 19 bug not found in 18, normal commit is at end
			dbcur.execute('''VACUUM''')
		for i in items:
			try:
				if 'show' in i:
					item = i.get('show')
					try: premiered = item.get('first_aired', '').split('T')[0]
					except: premiered = ''
					collected_at = i.get('last_collected_at', '')
				else:
					item = i.get('movie')
					premiered = item.get('released', '') or ''
					collected_at = i.get('collected_at', '')
				title = item.get('title')
				year = item.get('year', '') or ''
				ids = item.get('ids')
				imdb = ids.get('imdb', '')
				tmdb = ids.get('tmdb', '')
				tvdb = ids.get('tvdb', '')
				trakt = ids.get('trakt', '')
				rating = item.get('rating', '')
				votes = item.get('votes', '')
				dbcur.execute('''INSERT OR REPLACE INTO %s Values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''' % table, (title, year, premiered, imdb, tmdb, tvdb, trakt, rating, votes, collected_at))
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_collected_at', timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def delete_collection_items(items, table, col_name='trakt'):
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name=?;''', (table,)).fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS %s (title TEXT, year TEXT, premiered TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, trakt TEXT, rating FLOAT, votes INTEGER, collected_at TEXT, UNIQUE(imdb, tmdb, tvdb, trakt));''' % table)
			dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
			dbcur.connection.commit()
			return
		for item in items:
			try:
				dbcur.execute('''DELETE FROM %s WHERE %s=?;''' % (table, col_name), (item,))
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_collected_at', timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def fetch_watch_list(table):
	list = ''
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name=?;''', (table,)).fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS %s (title TEXT, year TEXT, premiered TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, trakt TEXT, rating FLOAT, votes INTEGER, listed_at TEXT, UNIQUE(imdb, tmdb, tvdb, trakt));''' % table)
			dbcur.connection.commit()
			return list
		try:
			match = dbcur.execute('''SELECT * FROM %s WHERE NOT title=""''' % table).fetchall()
			list = [{'title': i[0], 'year': i[1], 'premiered': i[2], 'imdb': i[3], 'tmdb': i[4], 'tvdb': i[5], 'trakt': i[6], 'rating': i[7], 'votes': i[8], 'added': i[9]} for i in match]
		except: pass
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return list

def insert_watch_list(items, table, new_sync=True):
	if not isinstance(items, list): return
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS %s (title TEXT, year TEXT, premiered TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, trakt TEXT, rating FLOAT, votes INTEGER, listed_at TEXT, UNIQUE(imdb, tmdb, tvdb, trakt));''' % table)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
		if new_sync:
			dbcur.execute('''DELETE FROM %s''' % table)
			dbcur.connection.commit() # added this for what looks like a 19 bug not found in 18, normal commit is at end
			dbcur.execute('''VACUUM''')
		for i in items:
			try:
				if 'show' in i:
					item = i.get('show')
					try: premiered = item.get('first_aired', '').split('T')[0]
					except: premiered = ''
				else:
					item = i.get('movie')
					premiered = item.get('released', '') or ''
				title = item.get('title')
				year = item.get('year', '') or ''
				ids = item.get('ids')
				imdb = ids.get('imdb', '')
				tmdb = ids.get('tmdb', '')
				tvdb = ids.get('tvdb', '')
				trakt = ids.get('trakt', '')
				rating = item.get('rating', '')
				votes = item.get('votes', '')
				listed_at = i.get('listed_at', '')
				dbcur.execute('''INSERT OR REPLACE INTO %s Values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''' % table, (title, year, premiered, imdb, tmdb, tvdb, trakt, rating, votes, listed_at))
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_watchlisted_at', timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def delete_watchList_items(items, table, col_name='trakt'):
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name=?;''', (table,)).fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS %s (title TEXT, year TEXT, premiered TEXT, imdb TEXT, tmdb TEXT, tvdb TEXT, trakt TEXT, rating FLOAT, votes INTEGER, listed_at TEXT, UNIQUE(imdb, tmdb, tvdb, trakt));''' % table)
			dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
			dbcur.connection.commit()
			return
		for item in items:
			try:
				dbcur.execute('''DELETE FROM %s WHERE %s=?;''' % (table, col_name), (item,))
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_watchlisted_at', timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def fetch_user_lists(trakt_id, ret_all=False):
	user_lists = ''
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='user_lists';''').fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS user_lists (list_owner TEXT, list_owner_slug TEXT, list_name TEXT, trakt_id TEXT, content_type TEXT, item_count INTEGER, likes INTEGER, UNIQUE(trakt_id));''')
			dbcur.connection.commit()
			return user_lists
		if ret_all:
			try:
				match = dbcur.execute('''SELECT * FROM user_lists WHERE NOT trakt_id=""''').fetchall()
				user_lists = [{'list_owner': i[0], 'list_owner_slug': i[1], 'list_name': i[2], 'trakt_id': i[3], 'content_type': i[4], 'item_count': i[5], 'likes': i[6]} for i in match]
			except: pass
		else:
			try:
				match = dbcur.execute('''SELECT * FROM user_lists WHERE trakt_id=?;''', (trakt_id,)).fetchone()
				user_lists = match[3]
			except: pass
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return user_lists

def insert_user_lists(items, new_sync=True):
	if not isinstance(items, list): return
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS user_lists (list_owner TEXT, list_owner_slug TEXT, list_name TEXT, trakt_id TEXT, content_type TEXT, item_count INTEGER, likes INTEGER, UNIQUE(trakt_id));''')
		dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
		if new_sync:
			dbcur.execute('''DELETE FROM user_lists''')
			dbcur.connection.commit() # added this for what looks like a 19 bug not found in 18, normal commit is at end
			dbcur.execute('''VACUUM''')
		for item in items:
			try:
				list_owner = item.get('user', {}).get('username', '')
				list_owner_slug = item.get('user', {}).get('ids', {}).get('slug', '')
				list_name = item.get('name', '')
				trakt_id = item.get('ids', {}).get('trakt', '')
				content_type = item.get('content_type', '')
				item_count = item.get('item_count', '')
				likes = item.get('likes', '')
				dbcur.execute('''INSERT OR REPLACE INTO user_lists Values (?, ?, ?, ?, ?, ?, ?)''', (list_owner, list_owner_slug, list_name, trakt_id, content_type, item_count, likes))
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_lists_updatedat', timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass


# def delete_user_list(trakt_id):
# def fetch_user_list_items(trakt_id, ret_all=False):
# def insert_user_list_items(items, new_sync=True):
# def delete_user_list_items(trakt_id):


def fetch_public_list(trakt_id, ret_all=False):
	public_list = ''
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='public_lists';''').fetchone()
		if not ck_table:
			dbcur.execute('''CREATE TABLE IF NOT EXISTS public_lists (list_owner TEXT, list_owner_slug TEXT, list_name TEXT, trakt_id TEXT, content_type TEXT, item_count INTEGER, likes INTEGER, updated_at TEXT, UNIQUE(trakt_id));''')
			dbcur.connection.commit()
			return public_list
		if ret_all:
			try:
				match = dbcur.execute('''SELECT * FROM public_lists WHERE NOT trakt_id=""''').fetchall()
				public_list = [{'list_owner': i[0], 'list_owner_slug': i[1], 'list_name': i[2], 'trakt_id': i[3], 'content_type': i[4], 'item_count': i[5], 'likes': i[6], 'updated_at': i[7]} for i in match]
			except: pass
		else:
			try:
				match = dbcur.execute('''SELECT * FROM public_lists WHERE trakt_id=?;''', (trakt_id,)).fetchone()
				public_list = {'list_owner': match[0], 'list_owner_slug': match[1], 'list_name': match[2], 'trakt_id': match[3], 'content_type': match[4], 'item_count': match[5], 'likes': match[6], 'updated_at': match[7]}
			except: pass
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return public_list

def insert_public_lists(items, service_type='last_popularlist_at', new_sync=True):
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS public_lists (list_owner TEXT, list_owner_slug TEXT, list_name TEXT, trakt_id TEXT, content_type TEXT, item_count INTEGER, likes INTEGER, updated_at TEXT, UNIQUE(trakt_id));''')
		dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
		if new_sync:
			dbcur.execute('''DELETE FROM public_lists''')
			dbcur.connection.commit() # added this for what looks like a 19 bug not found in 18, normal commit is at end
			dbcur.execute('''VACUUM''')
		for item in items:
			try:
				list_item = item.get('list', {})
				list_owner = list_item.get('user', {}).get('username', '')
				list_owner_slug = list_item.get('user', {}).get('ids', {}).get('slug', '')
				list_name = list_item.get('name', '')
				trakt_id = list_item.get('ids', {}).get('trakt', '')
				content_type = list_item.get('content_type', '')
				item_count = list_item.get('item_count', '')
				likes = list_item.get('likes', '')
				updated_at = list_item.get('updated_at', '')
				dbcur.execute('''INSERT OR REPLACE INTO public_lists Values (?, ?, ?, ?, ?, ?, ?, ?)''', (list_owner, list_owner_slug, list_name, trakt_id, content_type, item_count, likes, updated_at))
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', (service_type, timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def last_sync(type):
	last_sync_at = 0
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='service';''').fetchone()
		if ck_table:
			match = dbcur.execute('''SELECT * FROM service WHERE setting=?;''', (type,)).fetchone()
			if match: last_sync_at = int(cleandate.iso_2_utc(match[1]))
			else: dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', (type, '1970-01-01T20:00:00.000Z'))
		else: dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass
	return last_sync_at

def delete_tables(tables):
	cleared = False
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		service_dict = {
			'bookmarks': 'last_paused_at',
			'hiddenProgress': 'last_hiddenProgress_at',
			'liked_lists': 'last_liked_at',
			'movies_collection': 'last_collected_at',
			'movies_watchlist': 'last_watchlisted_at',
			'popular_lists': 'last_popularlist_at',
			'public_lists': 'last_popularlist_at',
			'shows_collection': 'last_collected_at',
			'shows_watchlist': 'last_watchlisted_at',
			'trending_lists': 'last_trendinglist_at',
			'user_lists': 'last_lists_updatedat',
			'watched': 'last_syncSeasons_at'}
		for table,v in iter(tables.items()):
			if v is True:
				dbcur.execute('''DROP TABLE IF EXISTS {}'''.format(table))
				dbcur.execute('''VACUUM''')
				dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', (service_dict[table], '1970-01-01T20:00:00.000Z'))
				dbcur.connection.commit()
				if table == 'watched':
					_mem_cache_clear()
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

_wal_initialized = {}


def get_connection(setRowFactory=False, timeout=60):
	if not existsPath(dataPath): makeFile(dataPath)
	sig = _db_file_sig()
	dbcon = db.connect(traktSyncFile, timeout=timeout) # added timeout 3/23/21 for concurrency with threads
	if not sig or _wal_initialized.get(traktSyncFile) != sig:
		try:
			row = dbcon.execute('''PRAGMA journal_mode = WAL''').fetchone()
			if row and str(row[0]).lower() == 'wal':
				new_sig = _db_file_sig()
				if new_sig:
					_wal_initialized[traktSyncFile] = new_sig
		except Exception:
			pass
	try:
		dbcon.execute('''PRAGMA synchronous = NORMAL''')
		dbcon.execute('''PRAGMA temp_store = memory''')
	except Exception:
		pass
	if setRowFactory: dbcon.row_factory = _dict_factory
	return dbcon

def get_connection_cursor(dbcon):
	dbcur = dbcon.cursor()
	return dbcur

def _dict_factory(cursor, row):
	d = {}
	for idx, col in enumerate(cursor.description): d[col[0]] = row[idx]
	return d


########  Here down for reading and writting watched indicators and counts  ############
def _try_migrate_row(key, migrated_value, expected_date, expected_len):
	"""Upgrade a large legacy repr() row to typed JSON only if unchanged since read."""
	dbcon = None
	dbcur = None
	try:
		dbcon = get_connection(setRowFactory=True, timeout=0.1)
		dbcur = get_connection_cursor(dbcon)
		dbcur.execute(
			'''UPDATE watched SET value=?
			   WHERE key=? AND date=? AND length(value)=? AND substr(value, 1, ?) != ?''',
			(migrated_value, key, expected_date, expected_len, len(_PREFIX_MAGIC), _PREFIX_MAGIC)
		)
		updated = dbcur.rowcount > 0
		dbcur.connection.commit()
		return updated
	except Exception:
		return False
	finally:
		try:
			if dbcur: dbcur.close()
		except Exception: pass
		try:
			if dbcon: dbcon.close()
		except Exception: pass


def _cache_get_parsed(key):
	"""Return (date, cloned_obj) for a watched-table key using row-signature validation."""
	dbcon = None
	dbcur = None
	try:
		mkey = (traktSyncFile, key)
		with _mem_lock:
			has_mem = mkey in _mem_cache
		dbcon = get_connection(setRowFactory=True)
		dbcur = get_connection_cursor(dbcon)
		if has_mem:
			try:
				meta = dbcur.execute('''SELECT rowid, date, length(value) AS vlen FROM watched WHERE key=?''', (key,)).fetchone()
			except db.OperationalError as exc:
				if 'no such table' in str(exc).lower():
					return None
				raise
			if not meta:
				_mem_cache_pop(key)
				return None
			sig = (_db_file_sig(), meta['rowid'], meta['date'], meta['vlen'])
			cached_val = None
			is_hit = False
			with _mem_lock:
				hit = _mem_cache.get(mkey)
				if hit is not None and hit[0] == sig:
					_mem_cache.pop(mkey, None)
					_mem_cache[mkey] = hit
					cached_val = hit[1]
					is_hit = True
			if is_hit:
				return (int(meta['date']), _clone_cached(cached_val))
		try:
			row = dbcur.execute('''SELECT rowid, date, value FROM watched WHERE key=?''', (key,)).fetchone()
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
			if (isinstance(raw_val, str) and not raw_val.startswith(_PREFIX_MAGIC)
					and len(raw_val) >= _MIGRATE_MIN_BYTES):
				migrated = encode_value(parsed)
				if migrated.startswith(_PREFIX_MAGIC):
					try: dbcur.close()
					except Exception: pass
					try: dbcon.close()
					except Exception: pass
					dbcur = dbcon = None
					if _try_migrate_row(key, migrated, row['date'], len(raw_val)):
						raw_val = migrated
			row_sig = (_db_file_sig(), row['rowid'], row['date'], len(raw_val) if raw_val is not None else None)
			with _mem_lock:
				_mem_cache.pop(mkey, None)
				_mem_cache[mkey] = (row_sig, parsed)
				while len(_mem_cache) > _MEM_CACHE_MAX:
					_mem_cache.pop(next(iter(_mem_cache)), None)
		return (int(row['date']), _clone_cached(parsed))
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return None
	finally:
		try:
			if dbcur: dbcur.close()
		except Exception: pass
		try:
			if dbcon: dbcon.close()
		except Exception: pass


def get(function, duration, *args, trakt=None):
	"""
	:param function: Function to be executed
	:param duration: Duration of validity of cache in hours
	:param args: Optional arguments for the provided function
	:named var: Optional, used by trakt module and is not counted in md5 hash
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
		if trakt: raw_fresh = function(*args, trakt=trakt) # may need a try-except block for server timeouts
		else: raw_fresh = function(*args)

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
	"""Return a valid cached watched-indicator row without importing loader's module."""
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

def timeout(function, *args, returnNone=False):
	dbcon = None
	dbcur = None
	try:
		key = _hash_function(function, args)
		dbcon = get_connection(setRowFactory=True)
		dbcur = get_connection_cursor(dbcon)
		try:
			row = dbcur.execute('''SELECT date FROM watched WHERE key=?''', (key,)).fetchone()
		except db.OperationalError as exc:
			if 'no such table' in str(exc).lower():
				return None if returnNone else 0
			raise
		if not row and returnNone: return None
		return int(row['date']) if row and row.get('date') is not None else 0
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return None if returnNone else 0
	finally:
		try:
			if dbcur: dbcur.close()
		except Exception: pass
		try:
			if dbcon: dbcon.close()
		except Exception: pass

def cache_existing(function, *args):
	try:
		parsed_entry = _cache_get_parsed(_hash_function(function, args))
		return parsed_entry[1] if parsed_entry is not None else None
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return None

def cache_get(key):
	dbcon = None
	dbcur = None
	try:
		dbcon = get_connection(setRowFactory=True)
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='watched';''').fetchone()
		if not ck_table: return None
		results = dbcur.execute('''SELECT * FROM watched WHERE key=?''', (key,)).fetchone()
		return results
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return None
	finally:
		try:
			if dbcur: dbcur.close()
		except: pass
		try:
			if dbcon: dbcon.close()
		except: pass

def cache_get_many(keys):
	"""Fetch multiple watched-cache rows in a single SQLite query (returns {key: row_dict})."""
	out = {}
	if not keys: return out
	unique_keys = list(dict.fromkeys(k for k in keys if k))
	if not unique_keys: return out
	dbcon = None
	dbcur = None
	try:
		dbcon = get_connection(setRowFactory=True)
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT 1 FROM sqlite_master WHERE type='table' AND name='watched';''').fetchone()
		if not ck_table: return out
		# Chunk at 500 to stay well under SQLite's max variable limit (999)
		for idx in range(0, len(unique_keys), 500):
			chunk = unique_keys[idx:idx + 500]
			placeholders = ','.join('?' for _ in chunk)
			rows = dbcur.execute('''SELECT key, value, date FROM watched WHERE key IN (%s)''' % placeholders, tuple(chunk)).fetchall()
			for r in rows:
				out[r['key']] = r
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try:
			if dbcur: dbcur.close()
		except: pass
		try:
			if dbcon: dbcon.close()
		except: pass
	return out

def cache_insert(key, value):
	dbcon = None
	dbcur = None
	try:
		_mem_cache_pop(key)
		dbcon = get_connection(setRowFactory=True)
		dbcur = get_connection_cursor(dbcon)
		now = int(time())
		dbcur.execute('''CREATE TABLE IF NOT EXISTS watched (key TEXT, value TEXT, date INTEGER, UNIQUE(key));''')
		dbcur.execute('''INSERT OR REPLACE INTO watched Values (?, ?, ?)''', (key, value, now))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try:
			if dbcur: dbcur.close()
		except: pass
		try:
			if dbcon: dbcon.close()
		except: pass

def merge_watched_shows(updated_indicators):
	"""Merge per-show delta updates into the existing syncTVShows cache blob."""
	try:
		from resources.lib.modules.trakt import syncTVShows
		key = _hash_function(syncTVShows, ())
		parsed_entry = _cache_get_parsed(key)
		if parsed_entry is None: return False
		existing = parsed_entry[1]
		if existing is None: return False
		items = [e for e in existing if isinstance(e, tuple) and len(e) == 3 and isinstance(e[0], dict)]
		by_trakt, by_imdb, by_tvdb = {}, {}, {}
		for idx, cur in enumerate(items):
			c_ids = cur[0]
			t_id = str(c_ids.get('trakt') or '')
			i_id = str(c_ids.get('imdb') or '')
			v_id = str(c_ids.get('tvdb') or '')
			if t_id: by_trakt.setdefault(t_id, []).append(idx)
			if i_id: by_imdb.setdefault(i_id, []).append(idx)
			if v_id: by_tvdb.setdefault(v_id, []).append(idx)

		removed = set()
		appended = []
		for entry in updated_indicators:
			if not (isinstance(entry, tuple) and len(entry) == 3 and isinstance(entry[0], dict)):
				continue
			e_ids = entry[0]
			e_trakt = str(e_ids.get('trakt') or '')
			e_imdb = str(e_ids.get('imdb') or '')
			e_tvdb = str(e_ids.get('tvdb') or '')
			if not (e_trakt or e_imdb or e_tvdb):
				continue
			if e_trakt: removed.update(by_trakt.get(e_trakt, ()))
			if e_imdb: removed.update(by_imdb.get(e_imdb, ()))
			if e_tvdb: removed.update(by_tvdb.get(e_tvdb, ()))
			if entry[2]:
				appended.append(entry)

		if removed:
			items = [cur for idx, cur in enumerate(items) if idx not in removed]
		seen_trakt, seen_imdb, seen_tvdb = set(), set(), set()
		deduped = []
		for entry in reversed(appended):
			e_ids = entry[0]
			e_t = str(e_ids.get('trakt') or '')
			e_i = str(e_ids.get('imdb') or '')
			e_v = str(e_ids.get('tvdb') or '')
			if (e_t and e_t in seen_trakt) or (e_i and e_i in seen_imdb) or (e_v and e_v in seen_tvdb):
				continue
			if e_t: seen_trakt.add(e_t)
			if e_i: seen_imdb.add(e_i)
			if e_v: seen_tvdb.add(e_v)
			deduped.append(entry)
		items.extend(reversed(deduped))
		cache_insert(key, encode_value(items))
		return True
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return False

def merge_watched_movies(new_imdb_ids):
	"""Add newly watched movie IMDb IDs into the existing syncMovies cache blob."""
	try:
		from resources.lib.modules.trakt import syncMovies
		key = _hash_function(syncMovies, ())
		parsed_entry = _cache_get_parsed(key)
		if parsed_entry is None: return False
		existing = parsed_entry[1]
		if not existing: return False
		updated = list(set(existing) | set(new_imdb_ids))
		cache_insert(key, encode_value(updated))
		return True
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return False

def remove(function, *args):
	dbcon = None
	dbcur = None
	try:
		key = _hash_function(function, args)
		_mem_cache_pop(key)
		key_exists = cache_get(key)
		if key_exists:
			dbcon = get_connection(setRowFactory=True)
			dbcur = get_connection_cursor(dbcon)
			dbcur.execute('''DELETE FROM watched WHERE key=?''', (key,))
			dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try:
			if dbcur: dbcur.close()
		except: pass
		try:
			if dbcon: dbcon.close()
		except: pass

def _hash_function(function_instance, *args):
	return _get_function_name(function_instance) + _generate_md5(args)

def _get_function_name(function_instance):
	return re_sub(r'.+\smethod\s|.+function\s|\sat\s.+|\sof\s.+', '', repr(function_instance))

def _generate_md5(*args):
	try:
		md5_hash = md5()
		try: [md5_hash.update(str(arg)) for arg in args]
		except: [md5_hash.update(str(arg).encode('utf-8')) for arg in args]
		hash = str(md5_hash.hexdigest())
		# from resources.lib.modules import log_utils
		# log_utils.log('args=%s: hash=%s' % (args, hash), __name__)
		return hash
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def insert_syncSeasons_at():
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
		timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.000Z")
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', ('last_syncSeasons_at', timestamp))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def insert_service(setting, value):
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		dbcur.execute('''CREATE TABLE IF NOT EXISTS service (setting TEXT, value TEXT, UNIQUE(setting));''')
		dbcur.execute('''INSERT OR REPLACE INTO service Values (?, ?)''', (setting, value))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

# future
def insert_nextEpisode(imdb, tvdb, tmdb, trakt, next_episode):
	try:
		dbcon = get_connection(setRowFactory=True)
		dbcur = get_connection_cursor(dbcon)
		now = int(time())
		dbcur.execute('''CREATE TABLE IF NOT EXISTS next_episodes (imdb TEXT, tvdb TEXT, tmdb TEXT, trakt TEXT, next_episode TEXT, date INTEGER, UNIQUE(imdb, tvdb, tmdb, trakt));''')
		dbcur.execute('''INSERT OR REPLACE INTO next_episodes Values (?, ?, ?, ?, ?, ?)''', (imdb, tvdb, tmdb, trakt, repr(next_episode), now))
		dbcur.connection.commit()
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	finally:
		try: dbcur.close()
		except: pass
		try: dbcon.close()
		except: pass

def traktClientID():
	traktId = '87e3f055fc4d8fcfd96e61a47463327ca877c51e8597b448e132611c5a677b13'
	if (getSetting('trakt.clientid') != '' and getSetting('trakt.clientid') is not None) and getSetting('traktuserkey.customenabled') == 'true':
		traktId = getSetting('trakt.clientid')
	return traktId