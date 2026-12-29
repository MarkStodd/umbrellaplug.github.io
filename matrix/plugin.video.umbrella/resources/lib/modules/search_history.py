# -*- coding: utf-8 -*-
"""
	Umbrella Add-on — Search History helpers (schema migration, upsert, sorting, locale date headers)
"""

from datetime import datetime
import re
import time


_ARTICLE_RE = re.compile(r'(^the |^a |^an )')


def _safe_table(table):
	if table not in ('movies', 'tvshow', 'combined'):
		raise ValueError('Unsupported search history table: %r' % (table,))
	return table


def ensure_schema(dbcur, table):
	"""Ensure search history table exists and includes the searched_at Unix timestamp column."""
	tbl = _safe_table(table)
	dbcur.execute('CREATE TABLE IF NOT EXISTS %s (ID Integer PRIMARY KEY AUTOINCREMENT, term, searched_at INTEGER DEFAULT 0)' % tbl)
	cols = {row[1] for row in dbcur.execute('PRAGMA table_info(%s)' % tbl).fetchall()}
	if 'searched_at' not in cols:
		dbcur.execute('ALTER TABLE %s ADD COLUMN searched_at INTEGER DEFAULT 0' % tbl)


def upsert_term(dbcur, table, term, now_ts=None):
	"""Insert a new search term or update searched_at on re-search without leaving duplicates."""
	tbl = _safe_table(table)
	term = (term or '').strip()
	if not term:
		return
	ensure_schema(dbcur, tbl)
	ts = int(time.time() if now_ts is None else now_ts)
	# Case-insensitive match so "Batman" and "batman" collapse into one entry (latest casing wins).
	rows = dbcur.execute('SELECT ID FROM %s WHERE LOWER(term)=LOWER(?) ORDER BY ID DESC' % tbl, (term,)).fetchall()
	if rows:
		keep_id = rows[0][0]
		dbcur.execute('UPDATE %s SET term=?, searched_at=? WHERE ID=?' % tbl, (term, ts, keep_id))
		if len(rows) > 1:
			old_ids = [r[0] for r in rows[1:]]
			placeholders = ','.join('?' for _ in old_ids)
			dbcur.execute('DELETE FROM %s WHERE ID IN (%s)' % (tbl, placeholders), old_ids)
	else:
		dbcur.execute('INSERT INTO %s (term, searched_at) VALUES (?, ?)' % tbl, (term, ts))


def _format_locale_date(ts, date_fmt=None):
	if not ts or ts <= 0:
		return 'Earlier'
	if date_fmt is None:
		try:
			import xbmc
			date_fmt = xbmc.getRegion('dateshort')
		except Exception:
			date_fmt = ''
	if not date_fmt:
		date_fmt = '%Y-%m-%d'
	try:
		return datetime.fromtimestamp(int(ts)).strftime(date_fmt)
	except Exception:
		return datetime.fromtimestamp(int(ts)).strftime('%Y-%m-%d')


def fetch_display_entries(dbcur, table, sort_mode='0', date_headers=False, date_fmt=None):
	"""Return ordered list of ('header', label, '') or ('term', term, term) entries."""
	tbl = _safe_table(table)
	ensure_schema(dbcur, tbl)
	rows = dbcur.execute('SELECT ID, term, COALESCE(searched_at, 0) FROM %s ORDER BY COALESCE(searched_at, 0) DESC, ID DESC' % tbl).fetchall()
	seen = set()
	deduped = []
	for row in rows:
		row_id, term, searched_at = row[0], row[1], row[2]
		if not term:
			continue
		key = term.lower()
		if key in seen:
			continue
		seen.add(key)
		try:
			ts_val = int(searched_at or 0)
		except (TypeError, ValueError):
			ts_val = 0
		deduped.append((row_id, term, ts_val))

	if str(sort_mode) == '1':
		# Most Recent first; tie-break by ID descending for legacy rows with searched_at=0.
		deduped.sort(key=lambda r: (r[2], r[0]), reverse=True)
		out = []
		last_header = None
		for _row_id, term, ts_val in deduped:
			if date_headers:
				header = _format_locale_date(ts_val, date_fmt=date_fmt)
				if header != last_header:
					out.append(('header', header, ''))
					last_header = header
			out.append(('term', term, term))
		return out

	# Alphabetical (default), ignoring leading articles.
	deduped.sort(key=lambda r: _ARTICLE_RE.sub('', r[1].lower()))
	return [('term', term, term) for _row_id, term, _ts_val in deduped]
