# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""

from time import time
from sqlite3 import dbapi2 as db
from resources.lib.modules.control import existsPath, dataPath, makeFile, metacacheFile
from resources.lib.modules.lazy_modules import trakt, simkl, customtrakt
from resources.lib.modules.control import setting as getSetting


import os as _os

_wal_initialized = {}
_idx_initialized = {}


def _file_sig():
	try:
		st = _os.stat(metacacheFile)
		return st.st_ino if st.st_ino else (0, st.st_mtime_ns)
	except OSError:
		return None


def _ensure_meta_indexes(dbcur):
	dbcur.execute('''CREATE INDEX IF NOT EXISTS idx_meta_tmdb_lang_user ON meta (tmdb, lang, user);''')
	dbcur.execute('''CREATE INDEX IF NOT EXISTS idx_meta_tvdb_lang_user ON meta (tvdb, lang, user);''')


def _ensure_meta_table(dbcur):
	dbcur.execute('''CREATE TABLE IF NOT EXISTS meta (imdb TEXT, tmdb TEXT, tvdb TEXT, lang TEXT, user TEXT, item TEXT, time TEXT,
	UNIQUE(imdb, tmdb, tvdb, lang, user));''')
	_ensure_meta_indexes(dbcur)


def _decode_meta_item(raw_val):
	from resources.lib.database import cache as _cache
	if raw_val is None:
		return None
	return _cache.decode_value(raw_val)


def fetch(items, lang='en', user=''):
	if not items:
		return items
	dbcon = dbcur = None
	rows = []
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		ck_table = dbcur.execute('''SELECT * FROM sqlite_master WHERE type='table' AND name='meta';''').fetchone()
		if not ck_table:
			_ensure_meta_table(dbcur)
			dbcur.connection.commit()
			sig = _file_sig()
			if sig:
				_idx_initialized[metacacheFile] = sig
			return items
		sig = _file_sig()
		if not sig or _idx_initialized.get(metacacheFile) != sig:
			try:
				_ensure_meta_indexes(dbcur)
				dbcur.connection.commit()
				if sig:
					_idx_initialized[metacacheFile] = sig
			except Exception:
				pass
		imdb_ids = []
		tmdb_ids = []
		tvdb_ids = []
		seen_imdb = set()
		seen_tmdb = set()
		seen_tvdb = set()
		for it in items:
			if not isinstance(it, dict):
				continue
			v = it.get('imdb', '')
			if v and v not in seen_imdb:
				seen_imdb.add(v)
				imdb_ids.append(v)
			v = it.get('tmdb', '')
			if v and v not in seen_tmdb:
				seen_tmdb.add(v)
				tmdb_ids.append(v)
			v = it.get('tvdb', '')
			if v and v not in seen_tvdb:
				seen_tvdb.add(v)
				tvdb_ids.append(v)
		_CHUNK = 400
		for col, id_list in (('imdb', imdb_ids), ('tmdb', tmdb_ids), ('tvdb', tvdb_ids)):
			if not id_list:
				continue
			for off in range(0, len(id_list), _CHUNK):
				chunk = id_list[off:off + _CHUNK]
				placeholders = ','.join('?' * len(chunk))
				rows.extend(dbcur.execute(
					'''SELECT * FROM meta WHERE %s IN (%s) AND lang=? AND user=?''' % (col, placeholders),
					tuple(chunk) + (lang, user)
				).fetchall())
		t2 = int(time())
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return items
	finally:
		try:
			if dbcur: dbcur.close()
			if dbcon: dbcon.close()
		except: pass
	by_imdb_tvdb = {}
	by_imdb_tmdb = {}
	by_imdb = {}
	by_tmdb = {}
	by_tvdb = {}
	for row in rows:
		r_imdb, r_tmdb, r_tvdb = row[0], row[1], row[2]
		if r_imdb and r_tvdb:
			by_imdb_tvdb.setdefault((r_imdb, r_tvdb), row)
		if r_imdb and r_tmdb:
			by_imdb_tmdb.setdefault((r_imdb, r_tmdb), row)
		if r_imdb:
			by_imdb.setdefault(r_imdb, row)
		if r_tmdb:
			by_tmdb.setdefault(r_tmdb, row)
		if r_tvdb:
			by_tvdb.setdefault(r_tvdb, row)
	indicators_loaded = False
	watching_imdb_set = set()
	active_provider = None
	for i in range(0, len(items)):
		match = None
		try:
			cur_item = items[i]
			imdb_val = cur_item.get('imdb', '')
			tmdb_val = cur_item.get('tmdb', '')
			tvdb_val = cur_item.get('tvdb', '')
			# First lookup by TVDb and IMDb, since there are some incorrect shows on Trakt that have the same IMDb ID, but different TVDb IDs (eg: Gotham, Supergirl).
			if imdb_val and tvdb_val:
				match = by_imdb_tvdb.get((imdb_val, tvdb_val))
			# Lookup both IMDb and TMDb for more accurate match.
			if not match and imdb_val and tmdb_val:
				match = by_imdb_tmdb.get((imdb_val, tmdb_val))
			# Last resort single ID lookup.
			if not match:
				if imdb_val:
					match = by_imdb.get(imdb_val)
				if not match and tmdb_val:
					match = by_tmdb.get(tmdb_val)
				if not match and tvdb_val:
					match = by_tvdb.get(tvdb_val)
			if match:
				try:
					t1 = int(match[6])
				except Exception:
					match = None
			if match:
				update = (abs(t2 - t1) / 3600) >= 720 # 30 days? for airing shows this is to much.
				if update: continue
				item = _decode_meta_item(match[5])
				if not isinstance(item, dict): continue

				if item.get('mediatype') == 'tvshow':
					status = str(item.get('status') or '').lower()
					if not any(value in status for value in ('ended', 'canceled')):
						from resources.lib.modules.cleandate import timestamp_from_string
						next_episode_to_air = timestamp_from_string((item.get('next_episode_to_air') or {}).get('air_date', ''))
						if not next_episode_to_air:
							update = (abs(t2 - t1) / 3600) >= 168 # 7 days for returning shows with None for next_episode_to_air
							if update: continue
						else:
							if next_episode_to_air+(18*3600) <= t2 and (abs(t2 - t1) / 3600) >= 1: # refresh meta when next_episode_to_air is less than or equal to system date, every 1hr starting at 6pm till it flips
								if not indicators_loaded:
									indicators_loaded = True
									cached_indicators = []
									if trakt.getTraktIndicatorsInfo():
										from resources.lib.database.traktsync import cache_existing
										from resources.lib.modules.trakt import syncTVShows
										active_provider = 'trakt'
										cached_indicators = cache_existing(syncTVShows) or []
									elif simkl.getSimKLIndicatorsInfo():
										from resources.lib.database.simklsync import cache_existing
										from resources.lib.modules.simkl import syncTVShows
										active_provider = 'simkl'
										cached_indicators = cache_existing(syncTVShows) or []
									elif getSetting('indicators.alt') == '3':
										from resources.lib.database.mdbsync import cache_existing
										from resources.lib.modules.mdblist import syncTVShows
										active_provider = 'mdb'
										cached_indicators = cache_existing(syncTVShows) or []
									elif getSetting('indicators.alt') == '4':
										from resources.lib.database.customtraktsync import cache_existing
										from resources.lib.modules.customtrakt import syncTVShows
										active_provider = 'custom'
										cached_indicators = cache_existing(syncTVShows) or []
									elif getSetting('indicators.alt') == '5':
										from resources.lib.database.floppysync import cache_existing
										from resources.lib.modules.floppy import syncTVShows
										active_provider = 'floppy'
										cached_indicators = cache_existing(syncTVShows) or []
									elif getSetting('indicators.alt') == '6':
										from resources.lib.database.scrobsync import cache_existing
										from resources.lib.modules.scrob import syncTVShows
										active_provider = 'scrob'
										cached_indicators = cache_existing(syncTVShows) or []
									elif getSetting('indicators.alt') == '7':
										from resources.lib.database.punchplaysync import cache_existing
										from resources.lib.modules.punchplay import syncTVShows
										active_provider = 'punchplay'
										cached_indicators = cache_existing(syncTVShows) or []
									watching_imdb_set = {
										str(ind[0].get('imdb') if isinstance(ind[0], dict) else ind[0])
										for ind in cached_indicators if ind
									}
								if not active_provider:
									continue
								imdb = str(item.get('imdb') or '')
								if imdb and imdb in watching_imdb_set:
									if active_provider == 'trakt':
										from resources.lib.modules.trakt import cachesyncSeasons
										cachesyncSeasons(imdb, item.get('tvdb', ''), timeout=int(getSetting('background.service.syncInterval') or 15) / 60)
									elif active_provider == 'simkl':
										from resources.lib.modules.simkl import cachedSeasonIndicators
										cachedSeasonIndicators(imdb, item.get('tvdb', ''), has_next_episode=True)
									elif active_provider == 'mdb':
										from resources.lib.modules.mdblist import cachesyncSeasons
										cachesyncSeasons(imdb, timeout=int(getSetting('mdblist.service.syncInterval') or 30) / 60)
									elif active_provider == 'custom':
										from resources.lib.modules.customtrakt import cachesyncSeasons
										cachesyncSeasons(imdb, timeout=int(getSetting('custom.service.syncInterval') or 30) / 60)
									elif active_provider == 'floppy':
										from resources.lib.modules.floppy import cachesyncSeasons
										cachesyncSeasons(imdb, timeout=int(getSetting('floppy.service.syncInterval') or 30) / 60)
									elif active_provider == 'scrob':
										from resources.lib.modules.scrob import cachesyncSeasons
										cachesyncSeasons(imdb, timeout=int(getSetting('scrob.service.syncInterval') or 30) / 60)
									elif active_provider == 'punchplay':
										from resources.lib.modules.punchplay import cachesyncSeasons
										cachesyncSeasons(imdb, timeout=int(getSetting('punchplay.service.syncInterval') or 30) / 60)
								continue
				item = dict((k, v) for k, v in iter(item.items()) if v is not None and v != '')
				items[i].update(item)
				items[i].update({'metacache': True})
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
	return items

def insert(meta):
	from resources.lib.database import cache as _cache
	dbcon = dbcur = None
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		_ensure_meta_table(dbcur)
		t = int(time())
		for m in meta:
			if "user" not in m: m["user"] = ''
			if "lang" not in m: m["lang"] = 'en'
			i = _cache.encode_value(m['item'])
			try: dbcur.execute('''INSERT OR REPLACE INTO meta Values (?, ?, ?, ?, ?, ?, ?)''', (m.get('imdb', ''), m.get('tmdb', ''), m.get('tvdb', ''), m['lang'], m['user'], i, t))
			except: pass
		dbcur.connection.commit()
		sig = _file_sig()
		if sig:
			_idx_initialized[metacacheFile] = sig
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

def cache_clear_meta():
	cleared = False
	try:
		dbcon = get_connection()
		dbcur = get_connection_cursor(dbcon)
		dbcur.execute('''DROP TABLE IF EXISTS meta''')
		dbcur.execute('''VACUUM''')
		dbcur.connection.commit()
		_idx_initialized.pop(metacacheFile, None)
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

def get_connection():
	if not existsPath(dataPath): makeFile(dataPath)
	sig = _file_sig()
	dbcon = db.connect(metacacheFile, timeout=60) # added timeout 3/23/21 for concurrency with threads
	if not sig or _wal_initialized.get(metacacheFile) != sig:
		try:
			row = dbcon.execute('''PRAGMA journal_mode = WAL''').fetchone()
			if row and str(row[0]).lower() == 'wal':
				new_sig = _file_sig()
				if new_sig:
					_wal_initialized[metacacheFile] = new_sig
		except Exception:
			pass
	try:
		dbcon.execute('''PRAGMA synchronous = NORMAL''')
		dbcon.execute('''PRAGMA temp_store = memory''')
	except Exception:
		pass
	return dbcon

def get_connection_cursor(dbcon):
	dbcur = dbcon.cursor()
	return dbcur