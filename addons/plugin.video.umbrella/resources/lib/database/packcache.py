"""Local season/show-pack cache stored in providers.db (zero cloud writes)."""
import json
import time

from resources.lib.database import providerscache
from resources.lib.modules import control

PACK_TTL_SECONDS = 14 * 86400
DIRECTDL_TTL_SECONDS = 2 * 3600

_CREATE_SQL = '''CREATE TABLE IF NOT EXISTS pack_cache (
	imdb TEXT NOT NULL,
	scope TEXT NOT NULL,
	debrid TEXT NOT NULL,
	magnet_url TEXT NOT NULL,
	info_hash TEXT NOT NULL,
	package TEXT NOT NULL,
	item_json TEXT NOT NULL,
	directdl_json TEXT,
	directdl_ts REAL DEFAULT 0,
	updated_at REAL NOT NULL,
	PRIMARY KEY (imdb, scope)
)'''


def _ensure_table(cur):
	cur.execute(_CREATE_SQL)


def is_enabled():
	return control.setting('packcache.enabled') != 'false'


def get_pack(imdb, season):
	if not imdb or season is None:
		return None
	conn = None
	cur = None
	try:
		conn = providerscache.get_connection(dict_rows=False)
		cur = conn.cursor()
		_ensure_table(cur)
		now = time.time()
		for scope in (str(season), 'show'):
			row = cur.execute(
				'SELECT imdb, scope, debrid, magnet_url, info_hash, package, item_json, directdl_json, directdl_ts, updated_at '
				'FROM pack_cache WHERE imdb = ? AND scope = ?',
				(str(imdb), scope),
			).fetchone()
			if not row:
				continue
			updated_at = float(row[9] or 0)
			if (now - updated_at) > PACK_TTL_SECONDS:
				continue
			try:
				item = json.loads(row[6])
			except Exception:
				continue
			directdl = None
			if row[7]:
				try:
					directdl = json.loads(row[7])
				except Exception:
					directdl = None
			directdl_ts = float(row[8] or 0)
			directdl_valid = bool(directdl) and (now - directdl_ts) < DIRECTDL_TTL_SECONDS
			return {
				'imdb': row[0],
				'scope': row[1],
				'debrid': row[2],
				'magnet_url': row[3],
				'info_hash': row[4],
				'package': row[5],
				'item': item,
				'directdl': directdl,
				'directdl_ts': directdl_ts,
				'directdl_valid': directdl_valid,
				'updated_at': updated_at,
			}
		return None
	finally:
		if cur is not None:
			try:
				cur.close()
			except Exception:
				pass
		if conn is not None:
			try:
				conn.close()
			except Exception:
				pass


def set_pack(imdb, season, item, directdl_content=None):
	if not imdb or season is None or not isinstance(item, dict):
		return False
	package = item.get('package')
	if package not in ('season', 'show'):
		return False
	magnet_url = item.get('url') or ''
	if 'magnet:' not in magnet_url:
		return False
	scope = 'show' if package == 'show' else str(season)
	debrid = item.get('debrid') or ''
	info_hash = item.get('hash') or ''
	now = time.time()
	directdl_json = json.dumps(directdl_content) if directdl_content else None
	directdl_ts = now if directdl_json else 0.0
	item_json = json.dumps(item)
	conn = None
	cur = None
	try:
		conn = providerscache.get_connection(dict_rows=False)
		cur = conn.cursor()
		_ensure_table(cur)
		cur.execute(
			'INSERT OR REPLACE INTO pack_cache '
			'(imdb, scope, debrid, magnet_url, info_hash, package, item_json, directdl_json, directdl_ts, updated_at) '
			'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
			(str(imdb), scope, debrid, magnet_url, info_hash, package, item_json, directdl_json, directdl_ts, now),
		)
		conn.commit()
		return True
	finally:
		if cur is not None:
			try:
				cur.close()
			except Exception:
				pass
		if conn is not None:
			try:
				conn.close()
			except Exception:
				pass


def update_directdl(imdb, scope, directdl_content):
	if not imdb or not scope or not directdl_content:
		return False
	now = time.time()
	directdl_json = json.dumps(directdl_content)
	conn = None
	cur = None
	try:
		conn = providerscache.get_connection(dict_rows=False)
		cur = conn.cursor()
		_ensure_table(cur)
		cur.execute(
			'UPDATE pack_cache SET directdl_json = ?, directdl_ts = ?, updated_at = ? WHERE imdb = ? AND scope = ?',
			(directdl_json, now, now, str(imdb), str(scope)),
		)
		conn.commit()
		return cur.rowcount > 0
	finally:
		if cur is not None:
			try:
				cur.close()
			except Exception:
				pass
		if conn is not None:
			try:
				conn.close()
			except Exception:
				pass


def clear_pack(imdb, season=None):
	if not imdb:
		return
	conn = None
	cur = None
	try:
		conn = providerscache.get_connection(dict_rows=False)
		cur = conn.cursor()
		_ensure_table(cur)
		if season is None:
			cur.execute('DELETE FROM pack_cache WHERE imdb = ?', (str(imdb),))
		else:
			cur.execute('DELETE FROM pack_cache WHERE imdb = ? AND scope IN (?, ?)', (str(imdb), str(season), 'show'))
		conn.commit()
	finally:
		if cur is not None:
			try:
				cur.close()
			except Exception:
				pass
		if conn is not None:
			try:
				conn.close()
			except Exception:
				pass


def prune(max_age_days=14):
	cutoff = time.time() - (max_age_days * 86400)
	conn = None
	cur = None
	try:
		conn = providerscache.get_connection(dict_rows=False)
		cur = conn.cursor()
		_ensure_table(cur)
		cur.execute('DELETE FROM pack_cache WHERE updated_at < ?', (cutoff,))
		conn.commit()
	finally:
		if cur is not None:
			try:
				cur.close()
			except Exception:
				pass
		if conn is not None:
			try:
				conn.close()
			except Exception:
				pass
