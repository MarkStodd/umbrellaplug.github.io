"""Local season/show-pack cache stored in providers.db (zero cloud writes)."""
from contextlib import contextmanager
import json
import sqlite3
import time
from typing import Any, Dict, List, Optional, Union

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
def _db_cursor(write: bool = False):
	conn = providerscache.get_connection(dict_rows=False)
	cur = conn.cursor()
	try:
		if write:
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


def is_enabled() -> bool:
	return control.setting('packcache.enabled') != 'false'


def _norm_season(season: Union[int, str, None]) -> Optional[str]:
	if season is None:
		return None
	s = str(season).strip()
	if not s:
		return None
	try:
		return str(int(s))
	except (TypeError, ValueError):
		return None


def get_pack(imdb: str, season: Union[int, str], tmdb: str = '') -> Optional[Dict[str, Any]]:
	norm_season = _norm_season(season)
	if not imdb or norm_season is None:
		return None
	try:
		with _db_cursor(write=False) as cur:
			now = time.time()
			rows = cur.execute(
				'SELECT imdb, scope, debrid, magnet_url, info_hash, package, item_json, directdl_json, directdl_ts, updated_at '
				"FROM pack_cache WHERE imdb = ? AND scope IN (?, 'show') "
				"ORDER BY CASE WHEN scope = 'show' THEN 1 ELSE 0 END",
				(str(imdb), norm_season),
			).fetchall()
	except sqlite3.OperationalError:
		return None
	tmdb_str = str(tmdb or '').strip()
	for row in rows:
		updated_at = float(row[9] or 0)
		if (now - updated_at) > PACK_TTL_SECONDS:
			continue
		try:
			item = json.loads(row[6])
		except Exception:
			continue
		cached_tmdb = str(item.get('_pack_tmdb') or '').strip() if isinstance(item, dict) else ''
		if tmdb_str and cached_tmdb and cached_tmdb != tmdb_str:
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


def set_pack(
	imdb: str,
	season: Union[int, str],
	item: Dict[str, Any],
	directdl_content: Optional[List[Dict[str, Any]]] = None,
	tmdb: str = '',
) -> bool:
	norm_season = _norm_season(season)
	if not imdb or norm_season is None or not isinstance(item, dict):
		return False
	package = item.get('package')
	if package not in ('season', 'show'):
		return False
	magnet_url = item.get('url') or ''
	if 'magnet:' not in magnet_url:
		return False
	scope = 'show' if package == 'show' else norm_season
	debrid = item.get('debrid') or ''
	info_hash = item.get('hash') or ''
	now = time.time()
	item_to_save = dict(item)
	tmdb_str = str(tmdb or '').strip()
	if tmdb_str:
		item_to_save['_pack_tmdb'] = tmdb_str
	directdl_json = json.dumps(directdl_content) if directdl_content else None
	directdl_ts = now if directdl_json else 0.0
	item_json = json.dumps(item_to_save)
	with _db_cursor(write=True) as cur:
		cur.execute(
			'INSERT OR REPLACE INTO pack_cache '
			'(imdb, scope, debrid, magnet_url, info_hash, package, item_json, directdl_json, directdl_ts, updated_at) '
			'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
			(str(imdb), scope, debrid, magnet_url, info_hash, package, item_json, directdl_json, directdl_ts, now),
		)
	return True


def clear_pack(imdb: str, season: Optional[Union[int, str]] = None, scope: Optional[str] = None) -> None:
	if not imdb:
		return
	if scope is None and season is not None:
		norm_season = _norm_season(season)
		if norm_season is None:
			return
	else:
		norm_season = None
	with _db_cursor(write=True) as cur:
		if scope is not None:
			scope_str = str(scope).strip()
			norm_scope = 'show' if scope_str == 'show' else (_norm_season(scope) or scope_str)
			cur.execute('DELETE FROM pack_cache WHERE imdb = ? AND scope = ?', (str(imdb), norm_scope))
		elif season is None:
			cur.execute('DELETE FROM pack_cache WHERE imdb = ?', (str(imdb),))
		else:
			cur.execute('DELETE FROM pack_cache WHERE imdb = ? AND scope IN (?, ?)', (str(imdb), norm_season, 'show'))
