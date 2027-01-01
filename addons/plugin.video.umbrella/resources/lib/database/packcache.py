"""Local season/show-pack cache stored in providers.db (zero cloud writes)."""
from contextlib import contextmanager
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


@contextmanager
def _db_cursor(write=False):
	conn = providerscache.get_connection(dict_rows=False)
	cur = conn.cursor()
	try:
		cur.execute(_CREATE_SQL)
		yield cur
		if write:
			conn.commit()
	except Exception:
		if write:
			try:
				conn.rollback()
			except Exception:
				pass
		raise
	finally:
		for obj in (cur, conn):
			try:
				obj.close()
			except Exception:
				pass


def is_enabled():
	return control.setting('packcache.enabled') != 'false'


def get_pack(imdb, season):
	if not imdb or season is None:
		return None
	with _db_cursor(write=False) as cur:
		now = time.time()
		rows = cur.execute(
			'SELECT imdb, scope, debrid, magnet_url, info_hash, package, item_json, directdl_json, directdl_ts, updated_at '
			"FROM pack_cache WHERE imdb = ? AND scope IN (?, 'show') "
			"ORDER BY CASE WHEN scope = 'show' THEN 1 ELSE 0 END",
			(str(imdb), str(season)),
		).fetchall()
		for row in rows:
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
	with _db_cursor(write=True) as cur:
		cur.execute(
			'INSERT OR REPLACE INTO pack_cache '
			'(imdb, scope, debrid, magnet_url, info_hash, package, item_json, directdl_json, directdl_ts, updated_at) '
			'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
			(str(imdb), scope, debrid, magnet_url, info_hash, package, item_json, directdl_json, directdl_ts, now),
		)
	return True


def clear_pack(imdb, season=None):
	if not imdb:
		return
	with _db_cursor(write=True) as cur:
		if season is None:
			cur.execute('DELETE FROM pack_cache WHERE imdb = ?', (str(imdb),))
		else:
			cur.execute('DELETE FROM pack_cache WHERE imdb = ? AND scope IN (?, ?)', (str(imdb), str(season), 'show'))


def prune(max_age_days=14):
	cutoff = time.time() - (max_age_days * 86400)
	with _db_cursor(write=True) as cur:
		cur.execute('DELETE FROM pack_cache WHERE updated_at < ?', (cutoff,))
