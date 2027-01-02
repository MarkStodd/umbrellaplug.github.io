# -*- coding: utf-8 -*-
"""
	Umbrella Add-on — Persistent Trakt write queue & playback crash checkpoint.
"""

import json
import os
import threading
import time
from sqlite3 import dbapi2 as db

from resources.lib.modules import control, log_utils

_LOCK = threading.RLock()
_QUEUE_DB_NAME = 'trakt_write_queue.db'
_CHECKPOINT_NAME = 'pending_scrobble.json'
_DIRTY_PROP = 'umbrella.trakt_queue.dirty'
_REFRESH_DIRTY_PROP = 'umbrella.bg_refresh.dirty'
_MAX_ATTEMPTS = 6
_BASE_BACKOFF_SEC = 15.0
_MAX_BACKOFF_SEC = 300.0
_POST_SPACING_SEC = 1.1
_DEBOUNCE_SEC = 2.5
_MAX_DEBOUNCE_WAIT_SEC = 12.0

_SCHEMA = '''
CREATE TABLE IF NOT EXISTS pending_writes (
	id INTEGER PRIMARY KEY AUTOINCREMENT,
	action TEXT NOT NULL,
	content_type TEXT NOT NULL,
	imdb TEXT NOT NULL DEFAULT '',
	tvdb TEXT NOT NULL DEFAULT '',
	tmdb TEXT NOT NULL DEFAULT '',
	season INTEGER NOT NULL DEFAULT -1,
	episode INTEGER NOT NULL DEFAULT -1,
	progress REAL NOT NULL DEFAULT 0.0,
	name TEXT NOT NULL DEFAULT '',
	notify INTEGER NOT NULL DEFAULT 0,
	created_at REAL NOT NULL,
	updated_at REAL NOT NULL,
	attempts INTEGER NOT NULL DEFAULT 0,
	next_retry_at REAL NOT NULL DEFAULT 0
);
'''

_REFRESH_SCHEMA = '''
CREATE TABLE IF NOT EXISTS pending_refreshes (
	kind TEXT NOT NULL,
	payload TEXT NOT NULL DEFAULT '',
	created_at REAL NOT NULL,
	PRIMARY KEY (kind, payload)
);
'''


def _data_file(filename):
	data_dir = control.dataPath
	if data_dir and not control.existsPath(data_dir):
		try: control.makeDirs(data_dir)
		except Exception:
			try: os.makedirs(data_dir, exist_ok=True)
			except Exception: pass
	return control.joinPath(data_dir, filename)


def _db_path():
	return _data_file(_QUEUE_DB_NAME)


def _checkpoint_path():
	return _data_file(_CHECKPOINT_NAME)


_INITIALIZED_DBS = {}


def _file_inode(path):
	try: return os.stat(path).st_ino
	except OSError: return None


def _connect():
	path = _db_path()
	existed = os.path.exists(path)
	inode_before = _file_inode(path) if existed else None
	con = db.connect(path, timeout=15.0)
	try:
		con.row_factory = db.Row
		with _LOCK:
			ready = existed and bool(inode_before) and _INITIALIZED_DBS.get(path) == inode_before
		if not ready:
			try: con.execute('PRAGMA journal_mode=WAL')
			except db.Error: pass
			con.execute(_SCHEMA)
			con.execute(_REFRESH_SCHEMA)
			inode_after = _file_inode(path)
			if inode_after:
				with _LOCK:
					_INITIALIZED_DBS[path] = inode_after
		con.execute('PRAGMA synchronous=NORMAL')
		con.execute('PRAGMA busy_timeout=15000')
		return con
	except Exception:
		try: con.close()
		except Exception: pass
		raise


def _norm_str(val):
	if val is None: return ''
	s = str(val).strip()
	return '' if s.lower() == 'none' else s


def _norm_int(val, default=-1):
	if val is None or val == '': return default
	try: return int(val)
	except (TypeError, ValueError): return default


def _signal_dirty():
	try:
		control.homeWindow.setProperty(_DIRTY_PROP, str(time.time()))
	except Exception:
		pass


def enqueue(action, content_type, imdb='', tvdb='', tmdb='', season=None, episode=None,
			progress=0.0, name='', notify=False):
	"""Persist a Trakt write job with deduplication/conflict resolution."""
	action = _norm_str(action).lower()
	content_type = _norm_str(content_type).lower()
	if action not in ('watch', 'unwatch', 'scrobble_pause'):
		return False
	imdb = _norm_str(imdb)
	tvdb = _norm_str(tvdb)
	tmdb = _norm_str(tmdb)
	if not (imdb or tvdb):
		return False
	season_i = _norm_int(season, -1)
	episode_i = _norm_int(episode, -1)
	try: progress_f = float(progress or 0.0)
	except (TypeError, ValueError): progress_f = 0.0
	name = _norm_str(name)
	notify_i = 1 if notify else 0
	now = time.time()

	id_clause, id_params = _id_match_clause(imdb, tvdb)
	with _LOCK:
		con = None
		try:
			con = _connect()
			con.execute('BEGIN IMMEDIATE')
			if action in ('watch', 'unwatch'):
				con.execute(
					'''DELETE FROM pending_writes
					   WHERE content_type=? AND %s AND season=? AND episode=?
					     AND action IN ('watch', 'unwatch', 'scrobble_pause')''' % id_clause,
					tuple([content_type] + id_params + [season_i, episode_i])
				)
			elif action == 'scrobble_pause':
				con.execute(
					'''DELETE FROM pending_writes
					   WHERE content_type=? AND %s AND season=? AND episode=?
					     AND action='scrobble_pause' ''' % id_clause,
					tuple([content_type] + id_params + [season_i, episode_i])
				)
			con.execute(
				'''INSERT INTO pending_writes
				   (action, content_type, imdb, tvdb, tmdb, season, episode, progress, name, notify, created_at, updated_at, attempts, next_retry_at)
				   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0)''',
				(action, content_type, imdb, tvdb, tmdb, season_i, episode_i, progress_f, name, notify_i, now, now)
			)
			cnt_row = con.execute('SELECT COUNT(*) FROM pending_writes').fetchone()
			if cnt_row and cnt_row[0] > 2000:
				excess = int(cnt_row[0]) - 2000
				con.execute(
					'''DELETE FROM pending_writes WHERE id IN (
					   SELECT id FROM pending_writes
					   ORDER BY CASE WHEN action='scrobble_pause' THEN 0 ELSE 1 END, created_at ASC
					   LIMIT ?)''',
					(excess,)
				)
			con.commit()
			_signal_dirty()
			return True
		except Exception:
			if con:
				try: con.rollback()
				except Exception: pass
			log_utils.error()
			return False
		finally:
			if con:
				try: con.close()
				except Exception: pass


def pending_count():
	with _LOCK:
		con = None
		try:
			con = _connect()
			row = con.execute('SELECT COUNT(*) AS cnt FROM pending_writes').fetchone()
			return int(row['cnt']) if row else 0
		except Exception:
			return 0
		finally:
			if con:
				try: con.close()
				except Exception: pass


def clear_all():
	"""Remove all queued writes, pending refreshes, and any stale playback checkpoint (e.g. on Trakt revoke)."""
	with _LOCK:
		con = None
		try:
			con = _connect()
			con.execute('DELETE FROM pending_writes')
			con.execute('DELETE FROM pending_refreshes')
			con.commit()
		except Exception:
			log_utils.error()
		finally:
			if con:
				try: con.close()
				except Exception: pass
	clear_playback_checkpoint()


def save_playback_checkpoint(media_type, imdb='', tmdb='', tvdb='', season='', episode='',
							 title='', current_time=0.0, media_length=0.0, percent=0.0,
							 markwatched_percentage=85):
	"""Atomically persist current playback progress so Shield power-off/crash can recover."""
	try:
		if not (imdb or tvdb): return False
		payload = {
			'media_type': _norm_str(media_type),
			'imdb': _norm_str(imdb),
			'tmdb': _norm_str(tmdb),
			'tvdb': _norm_str(tvdb),
			'season': _norm_int(season, -1),
			'episode': _norm_int(episode, -1),
			'title': _norm_str(title),
			'current_time': float(current_time or 0.0),
			'media_length': float(media_length or 0.0),
			'percent': round(float(percent or 0.0), 2),
			'markwatched_percentage': int(markwatched_percentage or 85),
			'updated_at': time.time()
		}
		target = _checkpoint_path()
		tmp_path = target + '.tmp'
		with open(tmp_path, 'w', encoding='utf-8') as f:
			json.dump(payload, f)
			f.flush()
			try: os.fsync(f.fileno())
			except OSError: pass
		os.replace(tmp_path, target)
		return True
	except Exception:
		log_utils.error()
		return False


def clear_playback_checkpoint():
	try:
		target = _checkpoint_path()
		if os.path.exists(target):
			os.remove(target)
	except OSError:
		pass
	except Exception:
		log_utils.error()


def recover_playback_checkpoint(min_resume_percent=1.0, ignore_age=False):
	"""Convert a leftover playback checkpoint (from crash/power-off) into a queued Trakt write."""
	try:
		if control.homeWindow.getProperty('umbrella.player.keepalive_active') == 'true':
			return False
	except Exception:
		pass
	target = _checkpoint_path()
	if not os.path.exists(target):
		return False
	try:
		with open(target, 'r', encoding='utf-8') as f:
			data = json.load(f)
	except Exception:
		clear_playback_checkpoint()
		return False
	if not isinstance(data, dict):
		clear_playback_checkpoint()
		return False
	if not ignore_age:
		try:
			updated_at = float(data.get('updated_at') or 0.0)
			if updated_at > 0 and (time.time() - updated_at) < 20.0:
				return False
		except (TypeError, ValueError):
			pass

	media_type = _norm_str(data.get('media_type'))
	imdb = _norm_str(data.get('imdb'))
	tmdb = _norm_str(data.get('tmdb'))
	tvdb = _norm_str(data.get('tvdb'))
	season = _norm_int(data.get('season'), -1)
	episode = _norm_int(data.get('episode'), -1)
	title = _norm_str(data.get('title'))
	try: percent = float(data.get('percent') or 0.0)
	except (TypeError, ValueError): percent = 0.0
	try: threshold = int(data.get('markwatched_percentage') or 85)
	except (TypeError, ValueError): threshold = 85

	queued = False
	if media_type in ('movie', 'episode') and (imdb or tvdb):
		if percent >= threshold:
			queued = enqueue(
				'watch', media_type, imdb=imdb, tvdb=tvdb, tmdb=tmdb,
				season=season if media_type == 'episode' else None,
				episode=episode if media_type == 'episode' else None,
				progress=percent, name=title, notify=False
			)
			if queued:
				log_utils.log('Trakt queue: recovered interrupted playback as watched (%s %s S%sE%s @ %.1f%%)' % (
					media_type, imdb or tvdb, season, episode, percent), level=log_utils.LOGINFO)
		elif percent >= float(min_resume_percent):
			queued = enqueue(
				'scrobble_pause', media_type, imdb=imdb, tvdb=tvdb, tmdb=tmdb,
				season=season if media_type == 'episode' else None,
				episode=episode if media_type == 'episode' else None,
				progress=percent, name=title, notify=False
			)
			if queued:
				log_utils.log('Trakt queue: recovered interrupted playback resume point (%s %s S%sE%s @ %.1f%%)' % (
					media_type, imdb or tvdb, season, episode, percent), level=log_utils.LOGINFO)
	clear_playback_checkpoint()
	return queued


def _wait_interruptible(seconds, monitor=None):
	if seconds <= 0:
		return False
	if monitor is not None and hasattr(monitor, 'waitForAbort'):
		return bool(monitor.waitForAbort(seconds))
	time.sleep(seconds)
	return False


def _fetch_all_rows():
	with _LOCK:
		con = None
		try:
			con = _connect()
			rows = con.execute('SELECT * FROM pending_writes ORDER BY id ASC').fetchall()
			return [dict(r) for r in rows]
		except Exception:
			log_utils.error()
			return []
		finally:
			if con:
				try: con.close()
				except Exception: pass


def _fetch_ready_rows(now):
	with _LOCK:
		con = None
		try:
			con = _connect()
			rows = con.execute(
				'''SELECT * FROM pending_writes
				   WHERE next_retry_at <= ?
				   ORDER BY id ASC''',
				(now,)
			).fetchall()
			return [dict(r) for r in rows]
		except Exception:
			log_utils.error()
			return []
		finally:
			if con:
				try: con.close()
				except Exception: pass


def _latest_fresh_watch_timestamp():
	with _LOCK:
		con = None
		try:
			con = _connect()
			row = con.execute(
				'''SELECT MAX(updated_at) AS latest FROM pending_writes
				   WHERE attempts = 0 AND action IN ('watch', 'unwatch')'''
			).fetchone()
			return float(row['latest']) if row and row['latest'] is not None else 0.0
		except Exception:
			return 0.0
		finally:
			if con:
				try: con.close()
				except Exception: pass


def _delete_rows(row_ids):
	if not row_ids: return
	with _LOCK:
		con = None
		try:
			con = _connect()
			placeholders = ','.join('?' for _ in row_ids)
			con.execute('DELETE FROM pending_writes WHERE id IN (%s)' % placeholders, tuple(row_ids))
			con.commit()
		except Exception:
			log_utils.error()
		finally:
			if con:
				try: con.close()
				except Exception: pass


def _mark_failed(rows, permanent=False):
	"""Update retry backoff or permanently drop exhausted/rejected jobs. Returns list of dropped rows."""
	dropped = []
	if not rows: return dropped
	now = time.time()
	with _LOCK:
		con = None
		try:
			con = _connect()
			for row in rows:
				attempts = int(row.get('attempts') or 0) + 1
				if permanent or attempts >= _MAX_ATTEMPTS:
					con.execute('DELETE FROM pending_writes WHERE id=?', (row['id'],))
					dropped.append(row)
					log_utils.log('Trakt queue: dropping job id=%s (%s, attempts=%d: %s %s)' % (
						row['id'], 'rejected' if permanent else 'max_retries', attempts,
						row.get('action'), row.get('name') or row.get('imdb') or row.get('tvdb')),
						level=log_utils.LOGWARNING)
				else:
					delay = min(_BASE_BACKOFF_SEC * (2 ** (attempts - 1)), _MAX_BACKOFF_SEC)
					con.execute(
						'UPDATE pending_writes SET attempts=?, next_retry_at=? WHERE id=?',
						(attempts, now + delay, row['id'])
					)
			con.commit()
		except Exception:
			log_utils.error()
		finally:
			if con:
				try: con.close()
				except Exception: pass
	return dropped


def _id_match_clause(imdb, tvdb):
	imdb = _norm_str(imdb)
	tvdb = _norm_str(tvdb)
	clauses, params = [], []
	if imdb:
		clauses.append('imdb=?')
		params.append(imdb)
	if tvdb:
		clauses.append('tvdb=?')
		params.append(tvdb)
	if not clauses:
		return '(imdb=? AND tvdb=?)', [imdb, tvdb]
	return '(' + ' OR '.join(clauses) + ')', params


def _has_pending_for_item(content_type, imdb, tvdb, season, episode):
	id_clause, id_params = _id_match_clause(imdb, tvdb)
	with _LOCK:
		con = None
		try:
			con = _connect()
			row = con.execute(
				'''SELECT 1 FROM pending_writes
				   WHERE content_type=? AND %s AND season=? AND episode=?
				     AND action IN ('watch', 'unwatch') LIMIT 1''' % id_clause,
				tuple([content_type] + id_params + [int(season), int(episode)])
			).fetchone()
			return row is not None
		except Exception:
			return False
		finally:
			if con:
				try: con.close()
				except Exception: pass


def _has_pending_for_show(imdb, tvdb):
	id_clause, id_params = _id_match_clause(imdb, tvdb)
	with _LOCK:
		con = None
		try:
			con = _connect()
			row = con.execute(
				'''SELECT 1 FROM pending_writes
				   WHERE content_type IN ('episode', 'season', 'tvshow')
				     AND %s LIMIT 1''' % id_clause,
				tuple(id_params)
			).fetchone()
			return row is not None
		except Exception:
			return False
		finally:
			if con:
				try: con.close()
				except Exception: pass


def _revert_optimistic_rows(trakt_mod, rows):
	"""Reverse optimistic local cache patches for watch/unwatch jobs that permanently failed."""
	reverted = []
	resync_shows = set()
	for row in rows:
		action = row.get('action')
		if action not in ('watch', 'unwatch'):
			continue
		ctype = row.get('content_type')
		imdb = row.get('imdb') or ''
		tvdb = row.get('tvdb') or ''
		season = row.get('season', -1)
		episode = row.get('episode', -1)
		# If the user queued a newer watch/unwatch for this same item while this POST was in flight, don't overwrite it.
		if _has_pending_for_item(ctype, imdb, tvdb, season, episode):
			continue
		revert_to_watched = (action == 'unwatch')
		try:
			if ctype == 'movie':
				trakt_mod.update_syncMovies(imdb, remove_id=(not revert_to_watched))
			elif ctype == 'episode':
				trakt_mod.optimistic_patch_tv(
					'episode', imdb, tvdb,
					season=season if season >= 0 else None,
					episode=episode if episode >= 0 else None,
					watched=revert_to_watched
				)
			elif ctype in ('season', 'tvshow'):
				# Reconcile authoritative Trakt state instead of wiping already-watched episodes in the season/show.
				resync_shows.add((imdb, tvdb))
			reverted.append(row)
		except Exception:
			log_utils.error()
	for imdb, tvdb in resync_shows:
		if not _has_pending_for_show(imdb, tvdb):
			try:
				trakt_mod.cachesyncTV(imdb, tvdb)
			except Exception:
				log_utils.error()
	if reverted and not control.condVisibility('Player.HasVideo'):
		try:
			if 'plugin.video.umbrella' in (control.infoLabel('Container.PluginName') or ''):
				control.safe_container_refresh()
			else:
				control.trigger_widget_refresh()
		except Exception:
			pass
	return reverted


def _build_episode_batch_payload(imdb, tvdb, rows, tvdb_only=False):
	by_season = {}
	for row in rows:
		snum = int(row['season'])
		enum = int(row['episode'])
		if snum < 0 or enum < 0: continue
		by_season.setdefault(snum, set()).add(enum)
	if not by_season:
		return None
	seasons_payload = []
	for snum in sorted(by_season.keys()):
		seasons_payload.append({
			'number': snum,
			'episodes': [{'number': e} for e in sorted(by_season[snum])]
		})
	ids = {}
	if not tvdb_only and imdb:
		ids['imdb'] = imdb
	if tvdb:
		try: ids['tvdb'] = int(tvdb)
		except (TypeError, ValueError): ids['tvdb'] = tvdb
	if not ids:
		return None
	return {'shows': [{'ids': ids, 'seasons': seasons_payload}]}


def _extract_not_found_episodes(result):
	missing = set()
	if not isinstance(result, dict):
		return missing
	nf = result.get('not_found') or {}
	for ep in (nf.get('episodes') or []):
		if isinstance(ep, dict):
			try:
				s = ep.get('season')
				e = ep.get('number') if 'number' in ep else ep.get('episode')
				if s is not None and e is not None:
					missing.add((int(s), int(e)))
			except (TypeError, ValueError):
				pass
	for show in (nf.get('shows') or []):
		if not isinstance(show, dict):
			continue
		for season in (show.get('seasons') or []):
			if not isinstance(season, dict):
				continue
			s = season.get('number')
			if s is None:
				continue
			for ep in (season.get('episodes') or []):
				if isinstance(ep, dict):
					e = ep.get('number') if 'number' in ep else ep.get('episode')
				else:
					e = ep
				if e is not None:
					try:
						missing.add((int(s), int(e)))
					except (TypeError, ValueError):
						pass
	return missing


def _send_episode_batch(trakt_mod, action, imdb, tvdb, rows, monitor=None):
	"""Send batched episode watch/unwatch. Returns (status, missing_pairs)."""
	endpoint = '/sync/history' if action == 'watch' else '/sync/history/remove'
	payload = _build_episode_batch_payload(imdb, tvdb, rows, tvdb_only=False)
	if not payload:
		return ('ok', set())
	result = trakt_mod.getTraktAsJson(endpoint, payload)
	if not isinstance(result, dict):
		return ('retry', set())
	if action == 'watch':
		added = int((result.get('added') or {}).get('episodes') or 0)
		existing = int((result.get('existing') or {}).get('episodes') or 0)
		if added == 0 and existing == 0 and tvdb:
			if _wait_interruptible(_POST_SPACING_SEC, monitor):
				return ('retry', set())
			fb_payload = _build_episode_batch_payload(imdb, tvdb, rows, tvdb_only=True)
			if fb_payload:
				result = trakt_mod.getTraktAsJson(endpoint, fb_payload)
				if not isinstance(result, dict): return ('retry', set())
				added = int((result.get('added') or {}).get('episodes') or 0)
				existing = int((result.get('existing') or {}).get('episodes') or 0)
		missing_pairs = _extract_not_found_episodes(result)
		if (added > 0 or existing > 0) and not missing_pairs:
			return ('ok', set())
		if (added > 0 or existing > 0) and missing_pairs:
			log_utils.log('Trakt queue: partial batch watch, not_found=%s' % sorted(missing_pairs), level=log_utils.LOGWARNING)
			return ('partial', missing_pairs)
		return ('reject', set())
	else:
		from resources.lib.modules.history_result import succeeded
		if succeeded(result, kind='episodes'):
			return ('ok', set())
		deleted = int((result.get('deleted') or {}).get('episodes') or 0)
		if deleted == 0 and tvdb:
			if _wait_interruptible(_POST_SPACING_SEC, monitor):
				return ('retry', set())
			fb_payload = _build_episode_batch_payload(imdb, tvdb, rows, tvdb_only=True)
			if fb_payload:
				result = trakt_mod.getTraktAsJson(endpoint, fb_payload)
				if not isinstance(result, dict): return ('retry', set())
				if succeeded(result, kind='episodes'): return ('ok', set())
				deleted = int((result.get('deleted') or {}).get('episodes') or 0)
		missing_pairs = _extract_not_found_episodes(result)
		if deleted > 0 and not missing_pairs:
			return ('ok', set())
		if deleted > 0 and missing_pairs:
			log_utils.log('Trakt queue: partial batch unwatch, not_found=%s' % sorted(missing_pairs), level=log_utils.LOGWARNING)
			return ('partial', missing_pairs)
		return ('reject', set())


def _format_row_label(row):
	name = row.get('name') or row.get('imdb') or row.get('tvdb') or 'Item'
	ctype = row.get('content_type')
	season = row.get('season', -1)
	episode = row.get('episode', -1)
	if ctype == 'season' and season >= 0:
		return '%s S%02d' % (name, season)
	if ctype == 'episode' and season >= 0 and episode >= 0:
		return '%s S%02dE%02d' % (name, season, episode)
	return name


def _notify_flush_result(synced_notify_rows, failed_notify_rows, reverted_notify_rows=None):
	try:
		highlight_color = control.setting('highlight.color') or 'FFFF0000'
		reverted_notify_rows = reverted_notify_rows or []
		if synced_notify_rows:
			if len(synced_notify_rows) == 1:
				label = _format_row_label(synced_notify_rows[0])
				msg = '[COLOR %s]%s[/COLOR] — Synced to Trakt' % (highlight_color, label)
			else:
				all_eps = all(r.get('content_type') == 'episode' for r in synced_notify_rows)
				noun = 'episodes' if all_eps else 'items'
				msg = 'Synced [COLOR %s]%d %s[/COLOR] to Trakt' % (highlight_color, len(synced_notify_rows), noun)
			control.notification(title=32315, message=msg, time=3000)
		elif reverted_notify_rows:
			if len(reverted_notify_rows) == 1:
				label = _format_row_label(reverted_notify_rows[0])
				msg = '[COLOR %s]%s[/COLOR] — Trakt sync failed, reverted' % (highlight_color, label)
			else:
				msg = 'Trakt sync failed — reverted %d items' % len(reverted_notify_rows)
			control.notification(title=32315, message=msg, time=4000)
		elif failed_notify_rows:
			first_wave = [r for r in failed_notify_rows if int(r.get('attempts') or 0) == 0]
			if first_wave:
				msg = 'Trakt unreachable — %d item%s queued to retry' % (
					len(first_wave), '' if len(first_wave) == 1 else 's')
				control.notification(title=32315, message=msg, time=3500)
	except Exception:
		log_utils.error()


def flush_pending(monitor=None, debounce_seconds=_DEBOUNCE_SEC):
	"""Drain ready Trakt write jobs, auto-batching episodes per show with rate-limit spacing."""
	from resources.lib.modules import trakt
	if not trakt.getTraktCredentialsInfo() or trakt.isReadOnly():
		return {'synced': 0, 'failed': 0, 'reverted': 0}
	if getattr(trakt, 'is_offline_backoff', lambda: False)():
		return {'synced': 0, 'failed': 0, 'reverted': 0}

	# Debounce freshly queued watch/unwatch actions so rapid multi-episode clicks collapse into 1 batch.
	if debounce_seconds > 0:
		wait_start = time.time()
		while True:
			latest = _latest_fresh_watch_timestamp()
			if latest <= 0:
				break
			elapsed = time.time() - latest
			if elapsed >= debounce_seconds:
				break
			if (time.time() - wait_start) >= _MAX_DEBOUNCE_WAIT_SEC:
				break
			sleep_for = min(debounce_seconds - elapsed, 0.25)
			if _wait_interruptible(sleep_for, monitor):
				return {'synced': 0, 'failed': 0, 'reverted': 0}

	all_rows = _fetch_all_rows()
	if not all_rows:
		return {'synced': 0, 'failed': 0, 'reverted': 0}

	now = time.time()

	def _is_blocked(ctype, imdb, tvdb, b_imdb, b_tvdb):
		if ctype == 'movie':
			return bool(imdb and imdb in b_imdb)
		return bool((imdb and imdb in b_imdb) or (tvdb and tvdb in b_tvdb))

	def _add_blocked(ctype, imdb, tvdb, b_imdb, b_tvdb):
		if imdb:
			b_imdb.add(imdb)
		if ctype != 'movie' and tvdb:
			b_tvdb.add(tvdb)

	def _close_matching_ep_batches(batches, imdb, tvdb, only_action=None):
		to_drop = [
			k for k in batches
			if (only_action is None or k[0] == only_action)
			and ((imdb and k[1] == imdb) or (tvdb and k[2] == tvdb))
		]
		for k in to_drop:
			batches.pop(k, None)

	# Preserve strict per-show/movie causal ordering across both batching and retry backoffs.
	ops = []
	active_ep_batches = {}
	backoff_imdb, backoff_tvdb = set(), set()
	for row in all_rows:
		ctype = row['content_type']
		action = row['action']
		imdb, tvdb = row['imdb'], row['tvdb']
		if _is_blocked(ctype, imdb, tvdb, backoff_imdb, backoff_tvdb):
			continue
		if float(row.get('next_retry_at') or 0.0) > now:
			if action in ('watch', 'unwatch'):
				_add_blocked(ctype, imdb, tvdb, backoff_imdb, backoff_tvdb)
				if ctype != 'movie':
					_close_matching_ep_batches(active_ep_batches, imdb, tvdb)
			continue
		if ctype == 'episode' and action in ('watch', 'unwatch') and row['season'] >= 0 and row['episode'] >= 0:
			other_action = 'unwatch' if action == 'watch' else 'watch'
			_close_matching_ep_batches(active_ep_batches, imdb, tvdb, only_action=other_action)
			batch_key = (action, imdb, tvdb)
			op = active_ep_batches.get(batch_key)
			if op is not None:
				op[4].append(row)
			else:
				op = ('batch', action, imdb, tvdb, [row])
				active_ep_batches[batch_key] = op
				ops.append(op)
		else:
			if ctype != 'movie':
				_close_matching_ep_batches(active_ep_batches, imdb, tvdb)
			ops.append(('single', row))

	if not ops:
		return {'synced': 0, 'failed': 0, 'reverted': 0}

	synced_rows = []
	failed_rows = []
	dropped_rows = []
	affected_shows = set()
	exec_blocked_imdb, exec_blocked_tvdb = set(), set()
	last_post_at = 0.0

	def _pace():
		nonlocal last_post_at
		if last_post_at > 0:
			wait = _POST_SPACING_SEC - (time.time() - last_post_at)
			if wait > 0 and _wait_interruptible(wait, monitor):
				return False
		return True

	for op in ops:
		if monitor is not None and hasattr(monitor, 'abortRequested') and monitor.abortRequested():
			break
		if op[0] == 'batch':
			_, action, imdb, tvdb, batch_rows = op
			if _is_blocked('episode', imdb, tvdb, exec_blocked_imdb, exec_blocked_tvdb):
				continue
			if not _pace():
				break
			last_post_at = time.time()
			try:
				_batch_res = _send_episode_batch(trakt, action, imdb, tvdb, batch_rows, monitor=monitor)
				status, missing_pairs = _batch_res if isinstance(_batch_res, tuple) else (_batch_res, set())
			except Exception:
				log_utils.error()
				status, missing_pairs = 'retry', set()
			if status == 'ok':
				_delete_rows([r['id'] for r in batch_rows])
				synced_rows.extend(batch_rows)
				affected_shows.add((imdb, tvdb))
			elif status == 'partial':
				ok_rows = [r for r in batch_rows if (int(r['season']), int(r['episode'])) not in missing_pairs]
				retry_rows = [r for r in batch_rows if (int(r['season']), int(r['episode'])) in missing_pairs]
				if ok_rows:
					_delete_rows([r['id'] for r in ok_rows])
					synced_rows.extend(ok_rows)
					affected_shows.add((imdb, tvdb))
				if retry_rows:
					dropped = _mark_failed(retry_rows, permanent=False)
					dropped_rows.extend(dropped)
					dropped_ids = {r['id'] for r in dropped}
					remaining = [r for r in retry_rows if r['id'] not in dropped_ids]
					if remaining:
						failed_rows.extend(remaining)
						_add_blocked('episode', imdb, tvdb, exec_blocked_imdb, exec_blocked_tvdb)
			else:
				dropped = _mark_failed(batch_rows, permanent=(status == 'reject'))
				dropped_rows.extend(dropped)
				dropped_ids = {r['id'] for r in dropped}
				remaining = [r for r in batch_rows if r['id'] not in dropped_ids]
				if remaining:
					failed_rows.extend(remaining)
					_add_blocked('episode', imdb, tvdb, exec_blocked_imdb, exec_blocked_tvdb)
		else:
			row = op[1]
			action = row['action']
			ctype = row['content_type']
			imdb, tvdb, tmdb = row['imdb'], row['tvdb'], row['tmdb']
			if _is_blocked(ctype, imdb, tvdb, exec_blocked_imdb, exec_blocked_tvdb):
				continue
			if not _pace():
				break
			last_post_at = time.time()
			ok = False
			season, episode = row['season'], row['episode']
			try:
				if action == 'watch':
					if ctype == 'movie':
						ok = bool(trakt.markMovieAsWatched(imdb))
					elif ctype == 'tvshow':
						ok = bool(trakt.markTVShowAsWatched(imdb, tvdb))
						if ok: affected_shows.add((imdb, tvdb))
					elif ctype == 'season':
						ok = bool(trakt.markSeasonAsWatched(imdb, tvdb, season))
						if ok: affected_shows.add((imdb, tvdb))
					elif ctype == 'episode':
						ok = bool(trakt.markEpisodeAsWatched(imdb, tvdb, season, episode))
						if ok: affected_shows.add((imdb, tvdb))
				elif action == 'unwatch':
					if ctype == 'movie':
						ok = bool(trakt.markMovieAsNotWatched(imdb))
					elif ctype == 'tvshow':
						ok = bool(trakt.markTVShowAsNotWatched(imdb, tvdb))
						if ok: affected_shows.add((imdb, tvdb))
					elif ctype == 'season':
						ok = bool(trakt.markSeasonAsNotWatched(imdb, tvdb, season))
						if ok: affected_shows.add((imdb, tvdb))
					elif ctype == 'episode':
						ok = bool(trakt.markEpisodeAsNotWatched(imdb, tvdb, season, episode))
						if ok: affected_shows.add((imdb, tvdb))
				elif action == 'scrobble_pause':
					if ctype == 'movie':
						ok = bool(trakt.scrobbleMovie(imdb, tmdb, row['progress']))
					elif ctype == 'episode':
						ok = bool(trakt.scrobbleEpisode(imdb, tmdb, tvdb, season, episode, row['progress']))
			except Exception:
				log_utils.error()
				ok = False
			if ok:
				_delete_rows([row['id']])
				if ctype == 'movie' and action in ('watch', 'unwatch'):
					if not _has_pending_for_item('movie', imdb, '', -1, -1):
						trakt.update_syncMovies(imdb, remove_id=(action == 'unwatch'))
				synced_rows.append(row)
			else:
				dropped = _mark_failed([row])
				dropped_rows.extend(dropped)
				if not dropped:
					failed_rows.append(row)
					if action in ('watch', 'unwatch'):
						_add_blocked(ctype, imdb, tvdb, exec_blocked_imdb, exec_blocked_tvdb)

	reverted_rows = _revert_optimistic_rows(trakt, dropped_rows) if dropped_rows else []

	# Reconcile authoritative single-show state from Trakt (1 lightweight GET per affected show),
	# skipping any show that already received a newer queued write while this batch was in flight.
	for imdb, tvdb in affected_shows:
		if monitor is not None and hasattr(monitor, 'abortRequested') and monitor.abortRequested():
			break
		if _has_pending_for_show(imdb, tvdb):
			continue
		try:
			trakt.cachesyncTV(imdb, tvdb)
		except Exception:
			log_utils.error()

	synced_notify = [r for r in synced_rows if int(r.get('notify') or 0) == 1]
	failed_notify = [r for r in failed_rows if int(r.get('notify') or 0) == 1]
	reverted_notify = [r for r in reverted_rows if int(r.get('notify') or 0) == 1]
	if synced_notify or failed_notify or reverted_notify:
		_notify_flush_result(synced_notify, failed_notify, reverted_notify)

	if synced_rows and not control.condVisibility('Player.HasVideo'):
		try:
			if not _in_umbrella_container():
				control.trigger_widget_refresh()
		except Exception:
			pass

	return {'synced': len(synced_rows), 'failed': len(failed_rows), 'reverted': len(reverted_rows)}


def _in_umbrella_container():
	folder_path = control.infoLabel('Container.FolderPath') or ''
	plugin_name = control.infoLabel('Container.PluginName') or ''
	return 'plugin.video.umbrella' in folder_path or 'plugin.video.umbrella' in plugin_name


def enqueue_refresh(kind, payload=None):
	"""Queue a background cache revalidation job for service.py (spawns 0 threads in plugin invoker)."""
	if not kind:
		return False
	payload_str = json.dumps(payload, sort_keys=True) if payload else ''
	now = time.time()
	with _LOCK:
		con = None
		try:
			con = _connect()
			con.execute(
				'INSERT OR IGNORE INTO pending_refreshes (kind, payload, created_at) VALUES (?, ?, ?)',
				(str(kind), payload_str, now)
			)
			con.commit()
		except Exception:
			log_utils.error()
			return False
		finally:
			if con:
				try: con.close()
				except Exception: pass
	try:
		control.homeWindow.setProperty(_REFRESH_DIRTY_PROP, str(now))
	except Exception:
		pass
	return True


def pop_next_refresh():
	"""Atomically pop one queued background refresh job across Kodi Python sub-interpreters."""
	with _LOCK:
		con = None
		try:
			con = _connect()
			if not con.execute('SELECT 1 FROM pending_refreshes LIMIT 1').fetchone():
				return None
			con.execute('BEGIN IMMEDIATE')
			row = con.execute(
				'SELECT rowid, kind, payload FROM pending_refreshes ORDER BY created_at ASC LIMIT 1'
			).fetchone()
			if not row:
				con.rollback()
				return None
			con.execute('DELETE FROM pending_refreshes WHERE rowid=?', (row['rowid'],))
			con.commit()
			raw = row['payload'] or ''
			try:
				parsed = json.loads(raw) if raw else {}
			except (TypeError, ValueError):
				parsed = {}
			return {'kind': row['kind'], 'payload': parsed}
		except Exception:
			if con:
				try: con.rollback()
				except Exception: pass
			log_utils.error()
			return None
		finally:
			if con:
				try: con.close()
				except Exception: pass


_TRENDING_RETRY_COOLDOWN_SEC = 60.0
_MAX_STALE_SEC = 7 * 86400


def _trending_prop_suffix(kind, url):
	from hashlib import md5
	return '%s.%s' % (kind, md5(str(url).encode('utf-8')).hexdigest()[:12])


def get_trakt_trending_swr(owner, kind, url, idx=True, ttl_hours=None):
	"""Shared stale-while-revalidate for Trakt catalog widgets & folders (trending, popular, boxoffice, etc.)."""
	from resources.lib.database import cache
	hours = owner.trakttrending_hours if ttl_hours is None else ttl_hours
	cached_at, existing = cache.cache_existing_with_date(owner._fetch_trakt_trending_enriched, url, owner.trakt_user, idx)
	if isinstance(existing, list) and existing:
		now = time.time()
		if cached_at <= 0 or (now - cached_at) < _MAX_STALE_SEC:
			ttl_sec = max(int(float(hours or 0) * 3600), 60)
			if (now - cached_at) >= ttl_sec:
				suffix = _trending_prop_suffix(kind, url)
				try: last_try = float(control.homeWindow.getProperty('umbrella.bg_try.' + suffix) or 0)
				except (TypeError, ValueError): last_try = 0.0
				if ((now - last_try) >= _TRENDING_RETRY_COOLDOWN_SEC
						and control.homeWindow.getProperty('umbrella.bg_run.' + suffix) != 'true'):
					control.homeWindow.setProperty('umbrella.bg_try.' + suffix, str(now))
					enqueue_refresh(kind, {'url': url, 'trakt_user': owner.trakt_user, 'idx': bool(idx)})
			return list(existing)
	return cache.get_coalesced(owner._fetch_trakt_trending_enriched, hours, url, owner.trakt_user, idx) or []


def get_trakt_user_list_swr(owner, kind, url, idx=True):
	"""Stale-while-revalidate for /users/me/ Trakt lists and history (checks getBrowseActivity in background)."""
	from resources.lib.database import cache
	cached_at, existing = cache.cache_existing_with_date(owner._fetch_trakt_trending_enriched, url, owner.trakt_user, idx)
	if isinstance(existing, list) and existing:
		now = time.time()
		if cached_at <= 0 or (now - cached_at) < _MAX_STALE_SEC:
			suffix = _trending_prop_suffix(kind, url)
			try: last_try = float(control.homeWindow.getProperty('umbrella.bg_try.' + suffix) or 0)
			except (TypeError, ValueError): last_try = 0.0
			if ((now - last_try) >= _TRENDING_RETRY_COOLDOWN_SEC
					and control.homeWindow.getProperty('umbrella.bg_run.' + suffix) != 'true'):
				control.homeWindow.setProperty('umbrella.bg_try.' + suffix, str(now))
				enqueue_refresh(kind, {'url': url, 'trakt_user': owner.trakt_user, 'idx': bool(idx)})
			return list(existing)
	return cache.get_coalesced(owner._fetch_trakt_trending_enriched, 720, url, owner.trakt_user, idx) or []


def run_trakt_trending_refresh(owner, kind, url, trakt_user='', idx=True):
	"""Execute one queued Trakt catalog refresh in service.py; only refresh widgets if cache actually updated."""
	from resources.lib.database import cache
	suffix = _trending_prop_suffix(kind, url)
	run_prop = 'umbrella.bg_run.' + suffix
	if control.homeWindow.getProperty(run_prop) == 'true':
		return False
	control.homeWindow.setProperty(run_prop, 'true')
	try:
		user = trakt_user or owner.trakt_user
		before_ts = cache.timeout(owner._fetch_trakt_trending_enriched, url, user, idx)
		cache.get_coalesced(owner._fetch_trakt_trending_enriched, 0, url, user, idx)
		after_ts = cache.timeout(owner._fetch_trakt_trending_enriched, url, user, idx)
		if after_ts > before_ts:
			if not control.condVisibility('Player.HasVideo') and not _in_umbrella_container():
				control.trigger_widget_refresh()
			return True
		# Failed fetch (e.g. Trakt outage): record cooldown so widgets never spin in a refresh loop.
		control.homeWindow.setProperty('umbrella.bg_try.' + suffix, str(time.time()))
		return False
	except Exception:
		log_utils.error()
		return False
	finally:
		try: control.homeWindow.clearProperty(run_prop)
		except Exception: pass


def run_trakt_user_list_refresh(owner, kind, url, trakt_user='', idx=True):
	"""Revalidate one /users/me/ Trakt list/history in service.py only when getBrowseActivity() advances."""
	from resources.lib.database import cache
	from resources.lib.modules import trakt
	suffix = _trending_prop_suffix(kind, url)
	run_prop = 'umbrella.bg_run.' + suffix
	if control.homeWindow.getProperty(run_prop) == 'true':
		return False
	control.homeWindow.setProperty(run_prop, 'true')
	try:
		user = trakt_user or owner.trakt_user
		before_ts = cache.timeout(owner._fetch_trakt_trending_enriched, url, user, idx)
		activity_ts = trakt.getBrowseActivity()
		if activity_ts <= before_ts and (time.time() - before_ts) < (720 * 3600):
			return False
		cache.get_coalesced(owner._fetch_trakt_trending_enriched, 0, url, user, idx)
		after_ts = cache.timeout(owner._fetch_trakt_trending_enriched, url, user, idx)
		if after_ts > before_ts:
			if not control.condVisibility('Player.HasVideo') and not _in_umbrella_container():
				control.trigger_widget_refresh()
			return True
		control.homeWindow.setProperty('umbrella.bg_try.' + suffix, str(time.time()))
		return False
	except Exception:
		log_utils.error()
		return False
	finally:
		try: control.homeWindow.clearProperty(run_prop)
		except Exception: pass


def run_pending_refreshes(monitor=None):
	"""Execute queued cache revalidation jobs inside service.py (never blocks CPythonInvoker)."""
	ran = 0
	while True:
		if monitor is not None and hasattr(monitor, 'abortRequested') and monitor.abortRequested():
			break
		if ran > 0:
			from resources.lib.modules import control as _ctrl
			if _ctrl.is_ui_busy_or_settling(settle_sec=30, idle_sec=5)[0]:
				break
		job = pop_next_refresh()
		if not job:
			break
		kind = job.get('kind')
		p = job.get('payload') or {}
		try:
			if kind == 'trakt_progress':
				from resources.lib.menus import tvshows
				tvshows.TVshows(notifications=False)._run_trakt_progress_revalidate()
				ran += 1
			elif kind == 'trakt_watched':
				from resources.lib.menus import tvshows
				tvshows.TVshows(notifications=False)._run_trakt_watched_revalidate()
				ran += 1
			elif kind == 'trakt_trending_movies':
				from resources.lib.menus import movies
				run_trakt_trending_refresh(
					movies.Movies(notifications=False), 'trakt_trending_movies',
					p.get('url', ''), p.get('trakt_user', ''), bool(p.get('idx', True)))
				ran += 1
			elif kind == 'trakt_user_list_movies':
				from resources.lib.menus import movies
				run_trakt_user_list_refresh(
					movies.Movies(notifications=False), 'trakt_user_list_movies',
					p.get('url', ''), p.get('trakt_user', ''), bool(p.get('idx', True)))
				ran += 1
			elif kind == 'trakt_progress_prefetch':
				from resources.lib.menus import tvshows
				tv = tvshows.TVshows(notifications=False)
				if p.get('trakt_user'):
					tv.trakt_user = p['trakt_user']
				if 'watched_progress' in p:
					tv.watched_progress = bool(p['watched_progress'])
				tv._run_trakt_progress_prefetch(p.get('page_index', 0), page_limit=p.get('page_limit'))
				ran += 1
			elif kind == 'trakt_watched_prefetch':
				from resources.lib.menus import tvshows
				tv = tvshows.TVshows(notifications=False)
				if p.get('trakt_user'):
					tv.trakt_user = p['trakt_user']
				tv._run_trakt_watched_prefetch(p.get('page_index', 0), page_limit=p.get('page_limit'))
				ran += 1
			elif kind in ('trakt_episodes_progress', 'trakt_episodes_list'):
				from resources.lib.menus import episodes
				episodes.Episodes(notifications=False)._run_trakt_episodes_revalidate(kind, p)
				ran += 1
			elif kind == 'trakt_trending_shows':
				from resources.lib.menus import tvshows
				run_trakt_trending_refresh(
					tvshows.TVshows(notifications=False), 'trakt_trending_shows',
					p.get('url', ''), p.get('trakt_user', ''), bool(p.get('idx', True)))
				ran += 1
			elif kind == 'trakt_user_list_shows':
				from resources.lib.menus import tvshows
				run_trakt_user_list_refresh(
					tvshows.TVshows(notifications=False), 'trakt_user_list_shows',
					p.get('url', ''), p.get('trakt_user', ''), bool(p.get('idx', True)))
				ran += 1
		except Exception:
			log_utils.error()
	return ran


