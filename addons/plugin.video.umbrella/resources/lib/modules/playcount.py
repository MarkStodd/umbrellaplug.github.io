# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""

import time
from resources.lib.modules.control import setting as getSetting, refresh as containerRefresh, addonInfo, progressDialogBG, monitor, condVisibility, execute
from resources.lib.modules.lazy_modules import trakt, simkl, mdblist, customtrakt, floppy, scrob, punchplay
tmdb_api_key = 'edde6b5e41246ab79a2697cd125e1781'
omdb_api_key = 'd4daa2b'
tvdb_api_key = '06cff30690f9b9622957044f2159ffae'
def _trakt_ind(): return trakt.getTraktIndicatorsInfo()
def _simkl_ind(): return simkl.getSimKLIndicatorsInfo()
def _mdblist_ind(): return mdblist.getMDBListIndicatorsInfo()
def _custom_ind(): return customtrakt.getCustomIndicatorsInfo()
def _floppy_ind(): return floppy.getFloppyIndicatorsInfo()
def _scrob_ind(): return scrob.getScrobIndicatorsInfo()
def _punchplay_ind(): return punchplay.getPunchPlayIndicatorsInfo()
def _trakt_creds(): return trakt.getTraktCredentialsInfo()
def _simkl_creds(): return simkl.getSimKLCredentialsInfo()
def _mdblist_creds(): return mdblist.getMDBListCredentialsInfo()
def _custom_creds(): return customtrakt.getCustomCredentialsInfo()
def _floppy_creds(): return floppy.getFloppyCredentialsInfo()
def _scrob_creds(): return scrob.getScrobCredentialsInfo()
def _punchplay_creds(): return punchplay.getPunchPlayCredentialsInfo()
#if not _trakt_ind():
#	try:
#		if not condVisibility('System.HasAddon(script.module.metahandler)'): execute('InstallAddon(script.module.metahandler)', wait=True)
#	except: pass


def getMovieIndicators(refresh=False):
	try:
		if _punchplay_ind():
			return punchplay.cachesyncMovies(timeout=0 if refresh else 720)
		if _trakt_ind():
			if not refresh:
				from resources.lib.database import traktsync
				return traktsync.get_lazy('syncMovies', lambda: trakt.syncMovies, 720)
			if trakt.getMoviesWatchedActivity() < trakt.timeoutsyncMovies(): timeout = 720
			else: timeout = 0
			indicators = trakt.cachesyncMovies(timeout=timeout)
			return indicators
		elif _simkl_ind():
			return simkl.cachedMovieIndicators()
		elif _mdblist_ind():
			if not refresh: timeout = 720
			elif mdblist.getMoviesWatchedActivity() < mdblist.timeoutsyncMovies(): timeout = 720
			else: timeout = 0
			indicators = mdblist.cachesyncMovies(timeout=timeout)
			return indicators
		elif _custom_ind():
			if not refresh: timeout = 720
			elif customtrakt.getMoviesWatchedActivity() < customtrakt.timeoutsyncMovies(): timeout = 720
			else: timeout = 0
			indicators = customtrakt.cachesyncMovies(timeout=timeout)
			return indicators
		elif _floppy_ind():
			if not refresh: timeout = 720
			elif floppy.getMoviesWatchedActivity() < floppy.timeoutsyncMovies(): timeout = 720
			else: timeout = 0
			indicators = floppy.cachesyncMovies(timeout=timeout)
			return indicators
		elif _scrob_ind():
			if not refresh: timeout = 720
			elif scrob.getMoviesWatchedActivity() < scrob.timeoutsyncMovies(): timeout = 720
			else: timeout = 0
			indicators = scrob.cachesyncMovies(timeout=timeout)
			return indicators
		elif _punchplay_ind():
			if not refresh: timeout = 720
			elif punchplay.getMoviesWatchedActivity() < punchplay.timeoutsyncMovies(): timeout = 720
			else: timeout = 0
			indicators = punchplay.cachesyncMovies(timeout=timeout)
			return indicators
		else:
#			from metahandler import metahandlers
#			indicators = metahandlers.MetaData(tmdb_api_key, omdb_api_key, tvdb_api_key)
			from resources.lib.database import watchedcache
			indicators = watchedcache
			return indicators
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def getTVShowIndicators(refresh=False):
	try:
		if _punchplay_ind():
			return punchplay.syncTVShows()
		if _trakt_ind():
			if not refresh:
				from resources.lib.database import traktsync
				return traktsync.get_lazy('syncTVShows', lambda: trakt.syncTVShows, 720)
			if trakt.getEpisodesWatchedActivity() < trakt.timeoutsyncTVShows(): timeout = 720
			else: timeout = 0
			indicators = trakt.cachesyncTVShows(timeout=timeout)
			return indicators
		elif _simkl_ind():
			return simkl.cachedTVShowIndicators()
		elif _mdblist_ind():
			if not refresh: timeout = 720
			elif mdblist.getEpisodesWatchedActivity() < mdblist.timeoutsyncTVShows(): timeout = 720
			else: timeout = 0
			indicators = mdblist.cachesyncTVShows(timeout=timeout)
			return indicators
		elif _custom_ind():
			if not refresh: timeout = 720
			elif customtrakt.getEpisodesWatchedActivity() < customtrakt.timeoutsyncTVShows(): timeout = 720
			else: timeout = 0
			indicators = customtrakt.cachesyncTVShows(timeout=timeout)
			return indicators
		elif _floppy_ind():
			if not refresh: timeout = 720
			elif floppy.getEpisodesWatchedActivity() < floppy.timeoutsyncTVShows(): timeout = 720
			else: timeout = 0
			indicators = floppy.cachesyncTVShows(timeout=timeout)
			return indicators
		elif _scrob_ind():
			if not refresh: timeout = 720
			elif scrob.getEpisodesWatchedActivity() < scrob.timeoutsyncTVShows(): timeout = 720
			else: timeout = 0
			indicators = scrob.cachesyncTVShows(timeout=timeout)
			return indicators
		elif _punchplay_ind():
			if not refresh: timeout = 720
			elif punchplay.getEpisodesWatchedActivity() < punchplay.timeoutsyncTVShows(): timeout = 720
			else: timeout = 0
			indicators = punchplay.cachesyncTVShows(timeout=timeout)
			return indicators
		else:
#			from metahandler import metahandlers
#			indicators = metahandlers.MetaData(tmdb_api_key, omdb_api_key, tvdb_api_key)
			from resources.lib.database import watchedcache
			indicators = watchedcache
			return indicators
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def _season_refresh_cooldown_seconds():
	"""Return cooldown (seconds) before re-fetching stale per-show Trakt season counts."""
	try:
		raw = getSetting('cache.traktseasons.cooldown')
		hours = int(raw) if raw not in (None, '') else 12
		return max(0, hours) * 3600
	except (TypeError, ValueError):
		return 12 * 3600


def bulk_get_trakt_season_indicators(items):
	"""Load cached Trakt syncSeasons indicators for all items in a single SQLite query (zero HTTP calls)."""
	result = {}
	if not _trakt_ind() or not items:
		return result
	try:
		from resources.lib.database import traktsync
		from resources.lib.modules import episode_mapping
		key_map = {}
		for i in items:
			if not isinstance(i, dict): continue
			tmdb = i.get('tmdb', '')
			if tmdb and episode_mapping.supported(tmdb):
				continue
			imdb_id = str(i.get('imdb') or '')
			tvdb_id = str(i.get('tvdb') or '')
			pair = (imdb_id, tvdb_id)
			if pair in key_map:
				continue
			key_map[pair] = 'syncSeasons' + traktsync._generate_md5(((imdb_id, tvdb_id),))
		rows = traktsync.cache_get_many(list(key_map.values()))
		for pair, key in key_map.items():
			row = rows.get(key)
			if not row or not row.get('value'):
				result[pair] = None
				continue
			try:
				result[pair] = traktsync.decode_value(row['value'])
			except Exception:
				result[pair] = None
	except Exception:
		from resources.lib.modules import log_utils
		log_utils.error()
	return result


# MDBList, ScrobbleSync, Floppy, Scrob and PunchPlay rebuild a show's season counts on
# every call (timeout=0) so they never lag the local watch database. One menu asks for the
# same show several times (filtering, then the listing), and each rebuild re-reads large
# cached TMDb records, so a Progress Shows load spent most of its time on repeats. Results
# are kept for a short time within this Python process. Marking anything watched or
# unwatched through this module clears them.
_SEASON_MEMO = {}
_SEASON_MEMO_SECONDS = 60
_SEASON_MEMO_MAX = 256


def clear_season_indicator_memo():
	_SEASON_MEMO.clear()


def getSeasonIndicators(imdb, tvdb, refresh=False, has_next_episode=False, tmdb_total_aired=None, force_lookup=False, tmdb='', allow_live_refresh=True):
	local = not _trakt_ind() and not _simkl_ind() and (_mdblist_ind() or _custom_ind() or _floppy_ind() or _scrob_ind() or _punchplay_ind())
	if not local or refresh:
		return _season_indicators(imdb, tvdb, refresh, has_next_episode, tmdb_total_aired, force_lookup, tmdb, allow_live_refresh)
	from copy import deepcopy
	from time import monotonic
	key = (str(imdb or ''), str(tvdb or ''), str(tmdb or ''), bool(has_next_episode), str(tmdb_total_aired or ''), bool(force_lookup))
	hit = _SEASON_MEMO.get(key)
	now = monotonic()
	if hit and now - hit[0] < _SEASON_MEMO_SECONDS: return deepcopy(hit[1])
	result = _season_indicators(imdb, tvdb, refresh, has_next_episode, tmdb_total_aired, force_lookup, tmdb, allow_live_refresh)
	if result:
		try:
			now = monotonic()
			if len(_SEASON_MEMO) >= _SEASON_MEMO_MAX:
				expired = [k for k, v in _SEASON_MEMO.items() if now - v[0] >= _SEASON_MEMO_SECONDS]
				for k in expired:
					_SEASON_MEMO.pop(k, None)
				if len(_SEASON_MEMO) >= _SEASON_MEMO_MAX:
					oldest = sorted(_SEASON_MEMO.items(), key=lambda kv: kv[1][0])[:_SEASON_MEMO_MAX // 2]
					for k, _ in oldest:
						_SEASON_MEMO.pop(k, None)
			_SEASON_MEMO[key] = (now, deepcopy(result))
		except Exception: pass # not a plain value: just don't keep it
	return result


def _season_indicators(imdb, tvdb, refresh=False, has_next_episode=False, tmdb_total_aired=None, force_lookup=False, tmdb='', allow_live_refresh=True):
	if tmdb:
		from resources.lib.modules import episode_mapping, anthology_tracking
		if episode_mapping.supported(tmdb):
			return anthology_tracking.season_indicators(anthology_tracking.PROVIDERS.get(getSetting('indicators.alt'), 'local'), tmdb)
	try:
		if _trakt_ind():
			timeoutsyncSeasons = trakt.timeoutsyncSeasons(imdb, tvdb)
			if timeoutsyncSeasons is None:
				if not force_lookup: return # if no entry means no completed season watched so do not make needless requests
				return trakt.cachesyncSeasons(imdb, tvdb, timeout=0) # caller needs an authoritative answer (e.g. Collection hide-watched filter), do a one-off live lookup
			if not refresh: timeout = 720
			elif trakt.getEpisodesWatchedActivity() < timeoutsyncSeasons: timeout = 720
			else: timeout = 0
			indicators = trakt.cachesyncSeasons(imdb, tvdb, timeout=timeout)
			# Trakt live API confirmed a new episode (has_next_episode) but cache shows all watched, or
			# TMDb's aired-episode count is higher than our cached total (tmdb_total_aired) — either way
			# the cached counts are stale. Force a refresh only when live foreground refreshes are allowed
			# (throttled by cooldown so persistent TMDb/Trakt mismatches never spam Trakt).
			if allow_live_refresh and timeout != 0 and indicators:
				counts = indicators[1] if len(indicators) > 1 else {}
				if counts:
					cached_total = sum(v.get('total', 0) for v in counts.values())
					stale = (has_next_episode and cached_total == sum(v.get('watched', 0) for v in counts.values())) or \
						(tmdb_total_aired and int(tmdb_total_aired) > cached_total)
					cooldown = _season_refresh_cooldown_seconds()
					if stale and (cooldown == 0 or (time.time() - (timeoutsyncSeasons or 0)) >= cooldown):
						indicators = trakt.cachesyncSeasons(imdb, tvdb, timeout=0)
			return indicators
		elif _simkl_ind():
			# Rendering (including widget refresh and collection filters) is local-only.
			# A next-episode flag or metadata mismatch must not trigger one API call per item.
			return simkl.cachedSeasonIndicators(imdb, tvdb, has_next_episode, tmdb_total_aired, force_lookup)
		elif _mdblist_ind():
			# syncSeasons derives totals from TMDb season meta (96h cache) — always fetch fresh from local DB
			indicators = mdblist.cachesyncSeasons(imdb, tvdb, timeout=0)
			# MDBList progress confirmed a new episode (has_next_episode), or TMDb's aired-episode count is
			# higher than our cached total (tmdb_total_aired), but counts show all watched.
			# TMDb season meta may be stale — force-refresh it so syncSeasons picks up the new episode total.
			counts = indicators[1] if indicators and len(indicators) > 1 else {}
			cached_total = sum(v.get('total', 0) for v in counts.values()) if counts else 0
			stale = has_next_episode or (tmdb_total_aired and int(tmdb_total_aired) > cached_total)
			if stale and indicators:
				if counts and sum(v.get('watched', 0) for v in counts.values()) == cached_total:
					try:
						from resources.lib.database import cache as _cache
						from resources.lib.indexers import tmdb as _tmdb
						tmdb_result = _cache.get(_tmdb.TVshows().IdLookup, 96, imdb, tvdb)
						tmdb_id = str(tmdb_result.get('id', '')) if tmdb_result else ''
						if tmdb_id:
							_cache.get(_tmdb.TVshows().get_showSeasons_meta, 0, tmdb_id)  # force fresh, updates cache
							indicators = mdblist.cachesyncSeasons(imdb, tvdb, timeout=0)  # re-run with fresh totals
					except:
						from resources.lib.modules import log_utils
						log_utils.error()
			return indicators
		elif _custom_ind():
			# syncSeasons derives totals from TMDb season meta (96h cache) — always fetch fresh from local DB
			indicators = customtrakt.cachesyncSeasons(imdb, tvdb, timeout=0, tmdb=tmdb)
			counts = indicators[1] if indicators and len(indicators) > 1 else {}
			cached_total = sum(v.get('total', 0) for v in counts.values()) if counts else 0
			stale = has_next_episode or (tmdb_total_aired and int(tmdb_total_aired) > cached_total)
			if stale and indicators:
				if counts and sum(v.get('watched', 0) for v in counts.values()) == cached_total:
					try:
						from resources.lib.database import cache as _cache
						from resources.lib.indexers import tmdb as _tmdb
						tmdb_result = _cache.get(_tmdb.TVshows().IdLookup, 96, imdb, tvdb)
						tmdb_id = str(tmdb_result.get('id', '')) if tmdb_result else ''
						if tmdb_id:
							_cache.get(_tmdb.TVshows().get_showSeasons_meta, 0, tmdb_id)  # force fresh, updates cache
							indicators = customtrakt.cachesyncSeasons(imdb, tvdb, timeout=0, tmdb=tmdb)  # re-run with fresh totals
					except:
						from resources.lib.modules import log_utils
						log_utils.error()
			return indicators
		elif _floppy_ind():
			# syncSeasons derives totals from TMDb season meta (96h cache) — always fetch fresh from local DB
			indicators = floppy.cachesyncSeasons(imdb, tvdb, timeout=0)
			counts = indicators[1] if indicators and len(indicators) > 1 else {}
			cached_total = sum(v.get('total', 0) for v in counts.values()) if counts else 0
			stale = has_next_episode or (tmdb_total_aired and int(tmdb_total_aired) > cached_total)
			if stale and indicators:
				if counts and sum(v.get('watched', 0) for v in counts.values()) == cached_total:
					try:
						from resources.lib.database import cache as _cache
						from resources.lib.indexers import tmdb as _tmdb
						tmdb_result = _cache.get(_tmdb.TVshows().IdLookup, 96, imdb, tvdb)
						tmdb_id = str(tmdb_result.get('id', '')) if tmdb_result else ''
						if tmdb_id:
							_cache.get(_tmdb.TVshows().get_showSeasons_meta, 0, tmdb_id)  # force fresh, updates cache
							indicators = floppy.cachesyncSeasons(imdb, tvdb, timeout=0)  # re-run with fresh totals
					except:
						from resources.lib.modules import log_utils
						log_utils.error()
			return indicators
		elif _scrob_ind():
			# syncSeasons derives totals from TMDb season meta (96h cache) — always fetch fresh from local DB
			_scrob_kwargs = {'tmdb': tmdb} if tmdb else {}
			indicators = scrob.cachesyncSeasons(imdb, tvdb, timeout=0, **_scrob_kwargs)
			counts = indicators[1] if indicators and len(indicators) > 1 else {}
			cached_total = sum(v.get('total', 0) for v in counts.values()) if counts else 0
			stale = has_next_episode or (tmdb_total_aired and int(tmdb_total_aired) > cached_total)
			if stale and indicators:
				if counts and sum(v.get('watched', 0) for v in counts.values()) == cached_total:
					try:
						from resources.lib.database import cache as _cache
						from resources.lib.indexers import tmdb as _tmdb
						tmdb_result = _cache.get(_tmdb.TVshows().IdLookup, 96, imdb, tvdb)
						tmdb_id = str(tmdb_result.get('id', '')) if tmdb_result else ''
						if tmdb_id:
							_cache.get(_tmdb.TVshows().get_showSeasons_meta, 0, tmdb_id)  # force fresh, updates cache
							indicators = scrob.cachesyncSeasons(imdb, tvdb, timeout=0, **_scrob_kwargs)  # re-run with fresh totals
					except:
						from resources.lib.modules import log_utils
						log_utils.error()
			return indicators
		elif _punchplay_ind():
			# syncSeasons derives totals from TMDb season meta (96h cache) — always fetch fresh from local DB
			indicators = punchplay.cachesyncSeasons(imdb, tvdb, timeout=0)
			counts = indicators[1] if indicators and len(indicators) > 1 else {}
			cached_total = sum(v.get('total', 0) for v in counts.values()) if counts else 0
			stale = has_next_episode or (tmdb_total_aired and int(tmdb_total_aired) > cached_total)
			if stale and indicators:
				if counts and sum(v.get('watched', 0) for v in counts.values()) == cached_total:
					try:
						from resources.lib.database import cache as _cache
						from resources.lib.indexers import tmdb as _tmdb
						tmdb_result = _cache.get(_tmdb.TVshows().IdLookup, 96, imdb, tvdb)
						tmdb_id = str(tmdb_result.get('id', '')) if tmdb_result else ''
						if tmdb_id:
							_cache.get(_tmdb.TVshows().get_showSeasons_meta, 0, tmdb_id)  # force fresh, updates cache
							indicators = punchplay.cachesyncSeasons(imdb, tvdb, timeout=0)  # re-run with fresh totals
					except:
						from resources.lib.modules import log_utils
						log_utils.error()
			return indicators
		else:
			from resources.lib.database import watchedcache
			return [watchedcache, watchedcache]
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def getMovieOverlay(indicators, imdb):
	# Kodi can reuse Python modules after the user changes the selected provider.
	if punchplay.getPunchPlayIndicatorsInfo():
		return '5' if imdb in (indicators or punchplay.cachesyncMovies() or []) else '4'
	if not indicators: return '4'
	try:
		if _trakt_ind():
			playcount = [i for i in indicators if i == imdb]
			playcount = '5' if len(playcount) > 0 else '4'
			return playcount
		elif _simkl_ind():
			playcount = [i for i in indicators if i == imdb]
			playcount = '5' if len(playcount) > 0 else '4'
			return playcount
		elif _mdblist_ind() or _custom_ind() or _floppy_ind() or _scrob_ind() or _punchplay_ind():
			playcount = [i for i in indicators if i == imdb]
			playcount = '5' if len(playcount) > 0 else '4'
			return playcount
		else: # indicators will be metahandler object
			playcount = indicators.get_watched('movie', imdb, '')
			return str(playcount)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return '4'

def getTVShowOverlay(indicators, imdb, tvdb): # tvdb no longer used
	if isinstance(indicators, dict):
		total = sum(v.get('total', 0) for v in indicators.values())
		return '5' if total > 0 and total == sum(v.get('watched', 0) for v in indicators.values()) else '4'
	if not indicators: return '4'
	try: #{1: {'total': 10, 'watched': 10, 'unwatched': 0}, 2: {'total': 2, 'watched': 2, 'unwatched': 0}}
		if _trakt_ind():
			playcount = {'total': 0, 'watched': 0}
			for key, value in iter(indicators.items()):
				playcount['total'] += value['total']
				playcount['watched'] += value['watched']
			playcount = '5' if playcount['total'] == playcount['watched'] else '4'
			return playcount
		elif _simkl_ind():
			playcount = {'total': 0, 'watched': 0}
			for key, value in iter(indicators.items()):
				playcount['total'] += value['total']
				playcount['watched'] += value['watched']
			playcount = '5' if playcount['total'] == playcount['watched'] else '4'
			return playcount
		elif _mdblist_ind() or _custom_ind() or _floppy_ind() or _scrob_ind() or _punchplay_ind():
			playcount = {'total': 0, 'watched': 0}
			for key, value in iter(indicators.items()):
				playcount['total'] += value['total']
				playcount['watched'] += value['watched']
			playcount = '5' if playcount['total'] == playcount['watched'] else '4'
			return playcount
		else:
			playcount = indicators._get_watched('tvshow', imdb, '')
			return str(playcount)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return '4'

def getSeasonOverlay(indicators, imdb, tvdb, season): # tvdb no longer used
	if isinstance(indicators, (list, tuple)):
		return '5' if str(season) in [str(s) for s in indicators] else '4'
	if not indicators: return '4'
	try:
		if _trakt_ind():
			playcount = [i for i in indicators if int(season) == int(i)]
			playcount = '5' if len(playcount) > 0 else '4'
			return playcount
		elif _simkl_ind():
			playcount = [i for i in indicators if int(season) == int(i)]
			playcount = '5' if len(playcount) > 0 else '4'
			return playcount
		elif _mdblist_ind() or _custom_ind() or _floppy_ind() or _scrob_ind() or _punchplay_ind():
			playcount = [i for i in indicators if int(season) == int(i)]
			playcount = '5' if len(playcount) > 0 else '4'
			return playcount
		else:
			playcount = indicators._get_watched('season', imdb, '', season)
			return str(playcount)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return '4'

def getEpisodeOverlay(indicators, imdb, tvdb, season, episode, tmdb='', custom_progress=None):
	if tmdb:
		from resources.lib.modules import episode_mapping, anthology_tracking
		if episode_mapping.supported(tmdb):
			provider = anthology_tracking.PROVIDERS.get(getSetting('indicators.alt'), 'local')
			if provider == 'local': indicators = anthology_tracking.local_indicators(tmdb)
			return '5' if int(episode) in episode_mapping.watched_episodes(indicators, provider, tmdb, season) else '4'
	# Custom season indicators use server progress. Use that same snapshot for
	# episodes, since the incremental local history may be incomplete or stale.
	if _custom_ind() and imdb:
		# Episode flags need no catalog totals. Reuse one provider snapshot per
		# listing, including failed reads, instead of parsing/enriching it per row.
		if custom_progress is None:
			progress = customtrakt.getShowProgress(imdb, enrich=False)
		else:
			if imdb not in custom_progress:
				custom_progress[imdb] = customtrakt.getShowProgress(imdb, enrich=False)
			progress = custom_progress[imdb]
		if progress:
			for s in progress.get('seasons', []):
				if int(s.get('number', -1)) != int(season): continue
				for e in s.get('episodes', []):
					if int(e.get('number', -1)) == int(episode):
						return '5' if e.get('completed') else '4'
				# Do not mix an authoritative progress snapshot with stale history.
				if not s.get('episodes') and int(s.get('aired', 0)) > 0 and int(s.get('completed', 0)) == int(s.get('aired', 0)):
					return '5' if 0 < int(episode) <= int(s['aired']) else '4'
				return '4'
			return '4'
	if not indicators: return '4'
	try:
		if _trakt_ind() or _simkl_ind() or _mdblist_ind() or _custom_ind() or _floppy_ind() or _scrob_ind() or _punchplay_ind():
			from resources.lib.modules.progress_identity import matches_show
			eps_data = [i[2] for i in indicators if matches_show(i[0], imdb, tmdb, tvdb)]
			eps_data = eps_data[0] if eps_data else []
			if isinstance(eps_data, dict): # range format: {season: [(start_ep, end_ep), ...]}
				s_ranges = eps_data.get(int(season), [])
				ep_int = int(episode)
				return '5' if any(s <= ep_int <= e for s, e in s_ranges) else '4'
			else: # legacy tuple-list format: [(season, episode), ...]
				return '5' if any(int(season) == int(i[0]) and int(episode) == int(i[1]) for i in eps_data) else '4'
		else: # indicators will be metahandler object
			playcount = indicators.get_watched_episode('episode', imdb, '', season=season, episode=episode)
			return str(playcount)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return '4'

def getShowCount(indicators, imdb, tvdb): # ID's currently not used. totals from indicators
	if isinstance(indicators, dict):
		return {key: sum(v.get(key, 0) for v in indicators.values()) for key in ('total', 'watched', 'unwatched')}
	try:
		if _trakt_ind():
			if not indicators: return None
			result = {'total': 0, 'watched': 0, 'unwatched': 0}
			for key, value in iter(indicators.items()):
				result['total'] += value['total']
				result['watched'] += value['watched']
				result['unwatched'] += value['unwatched']
			return result
		elif _simkl_ind():
			if not indicators: return None
			result = {'total': 0, 'watched': 0, 'unwatched': 0}
			for key, value in iter(indicators.items()):
				result['total'] += value['total']
				result['watched'] += value['watched']
				result['unwatched'] += value['unwatched']
			return result
		elif _mdblist_ind() or _custom_ind() or _floppy_ind() or _scrob_ind() or _punchplay_ind():
			if not indicators: return None
			result = {'total': 0, 'watched': 0, 'unwatched': 0}
			for key, value in iter(indicators.items()):
				result['total'] += value['total']
				result['watched'] += value['watched']
				result['unwatched'] += value['unwatched']
			return result
		else:
			try:
				from resources.lib.database import watchedcache as wc
				from resources.lib.indexers import tmdb as tmdb_indexer
				from resources.lib.database import cache
				watched_count = wc.get_watched_count_for_show(imdb)
				if not watched_count: return None
				tmdb_result = cache.get(tmdb_indexer.TVshows().IdLookup, 96, imdb, tvdb)
				tmdb_id = str(tmdb_result.get('id')) if tmdb_result else ''
				if not tmdb_id: return None
				seasons_meta = cache.get(tmdb_indexer.TVshows().get_showSeasons_meta, 96, tmdb_id)
				total = sum(s.get('episode_count', 0) for s in (seasons_meta or {}).get('seasons', []) if s.get('season_number', 0) > 0)
				return {'total': total, 'watched': watched_count, 'unwatched': max(0, total - watched_count)}
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
				return None
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return None

def getSeasonCount(imdb, tvdb, season=None, tmdb=''):
	if tmdb:
		from resources.lib.modules import episode_mapping, anthology_tracking
		if episode_mapping.supported(tmdb):
			counts = anthology_tracking.season_indicators(anthology_tracking.PROVIDERS.get(getSetting('indicators.alt'), 'local'), tmdb)[1]
			return counts.get(int(season)) if season is not None else counts
	try:
		if all(not value for value in (imdb, tvdb)): return
		#if not traktIndicators or not simklIndicators: return None # metahandler does not currently provide counts
		if _trakt_ind(): result = trakt.seasonCount(imdb, tvdb)
		elif _simkl_ind(): result = simkl.seasonCount(imdb, tvdb)
		elif _mdblist_ind(): result = mdblist.seasonCount(imdb, tvdb)
		elif _custom_ind(): result = customtrakt.seasonCount(imdb, tvdb)
		elif _floppy_ind(): result = floppy.seasonCount(imdb, tvdb)
		elif _scrob_ind(): result = scrob.seasonCount(imdb, tvdb)
		elif _punchplay_ind(): result = punchplay.seasonCount(imdb, tvdb)
		else:
			try:
				from resources.lib.database import watchedcache as wc
				from resources.lib.indexers import tmdb as tmdb_indexer
				from resources.lib.database import cache
				tmdb_result = cache.get(tmdb_indexer.TVshows().IdLookup, 96, imdb, tvdb)
				tmdb_id = str(tmdb_result.get('id')) if tmdb_result else ''
				if not tmdb_id: return None
				seasons_meta = cache.get(tmdb_indexer.TVshows().get_showSeasons_meta, 96, tmdb_id)
				watched_eps = wc.get_watched_episode_ids(imdb)
				result = {}
				for s in (seasons_meta or {}).get('seasons', []):
					snum = s.get('season_number', 0)
					if snum == 0: continue
					total = s.get('episode_count', 0)
					watched = sum(1 for ep in watched_eps if int(ep[0]) == snum)
					result[snum] = {'total': total, 'watched': watched, 'unwatched': max(0, total - watched)}
				if not result: return None
				if not season: return result
				else: return result.get(int(season))
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
				return None
		if not result: return None
		if not season: return result
		else: return result.get(int(season))
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
		return None

def markMovieDuringPlayback(imdb, watched):
	try:
		watch_history_service = getSetting('indicators.alt')
		is_watch = int(watched) == 5
		if watch_history_service == '1' and _trakt_creds() and not trakt.isReadOnly():
			ok = bool(trakt.markMovieAsWatched(imdb) if is_watch else trakt.markMovieAsNotWatched(imdb))
			if _trakt_ind():
				trakt.update_syncMovies(imdb, remove_id=(not is_watch))
			if not ok:
				from resources.lib.database import trakt_queue
				trakt_queue.enqueue('watch' if is_watch else 'unwatch', 'movie', imdb=imdb, notify=False)
		elif watch_history_service == '2' and _simkl_creds():
			if int(watched) == 5: simkl.markMovieAsWatched(imdb)
			else: simkl.markMovieAsNotWatched(imdb)
			if _simkl_ind(): simkl.cachesyncMovies()
		elif watch_history_service == '3' and _mdblist_creds():
			if int(watched) == 5: mdblist.markMovieAsWatched(imdb)
			else: mdblist.markMovieAsNotWatched(imdb)
			if _mdblist_ind(): mdblist.cachesyncMovies()
		elif watch_history_service == '4' and _custom_creds():
			if int(watched) == 5: customtrakt.markMovieAsWatched(imdb)
			else: customtrakt.markMovieAsNotWatched(imdb)
			if _custom_ind(): customtrakt.cachesyncMovies()
		elif watch_history_service == '5' and _floppy_creds() and not floppy.isReadOnly():
			if int(watched) == 5: floppy.markMovieAsWatched(imdb)
			else: floppy.markMovieAsNotWatched(imdb)
			if _floppy_ind(): floppy.cachesyncMovies()
		elif watch_history_service == '6' and _scrob_creds():
			if int(watched) == 5: scrob.markMovieAsWatched(imdb)
			else: scrob.markMovieAsNotWatched(imdb)
			if _scrob_ind(): scrob.cachesyncMovies()
		elif watch_history_service == '7' and _punchplay_creds():
			punchplay.markMovieDuringPlayback(imdb, watched)
		else:
			from resources.lib.database import watchedcache
			watchedcache.change_watched('movie', imdb, '', watched=int(watched))
		if watch_history_service != '1' and getSetting('trakt.markwatched') == 'true' and _trakt_creds() and not trakt.isReadOnly():
			ok = bool(trakt.markMovieAsWatched(imdb) if is_watch else trakt.markMovieAsNotWatched(imdb))
			if not ok:
				from resources.lib.database import trakt_queue
				trakt_queue.enqueue('watch' if is_watch else 'unwatch', 'movie', imdb=imdb, notify=False)
		if watch_history_service != '2' and getSetting('simkl.markwatched') == 'true' and _simkl_creds():
			if int(watched) == 5: simkl.markMovieAsWatched(imdb)
			else: simkl.markMovieAsNotWatched(imdb)
		if watch_history_service != '3' and getSetting('mdblist.markwatched') == 'true' and _mdblist_creds():
			if int(watched) == 5: mdblist.markMovieAsWatched(imdb)
			else: mdblist.markMovieAsNotWatched(imdb)
		if watch_history_service != '4' and getSetting('custom.markwatched') == 'true' and _custom_creds():
			if int(watched) == 5: customtrakt.markMovieAsWatched(imdb)
			else: customtrakt.markMovieAsNotWatched(imdb)
		if watch_history_service != '5' and getSetting('floppy.markwatched') == 'true' and _floppy_creds() and not floppy.isReadOnly():
			if int(watched) == 5: floppy.markMovieAsWatched(imdb)
			else: floppy.markMovieAsNotWatched(imdb)
		if watch_history_service != '6' and getSetting('scrob.markwatched') == 'true' and _scrob_creds():
			if int(watched) == 5: scrob.markMovieAsWatched(imdb)
			else: scrob.markMovieAsNotWatched(imdb)
		if watch_history_service != '7' and getSetting('punchplay.markwatched') == 'true' and _punchplay_creds():
			punchplay.markMovieDuringPlayback(imdb, watched)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def markEpisodeDuringPlayback(imdb, tvdb, season, episode, watched, tmdb=''):
	clear_season_indicator_memo()
	if tmdb:
		from resources.lib.modules import episode_mapping, anthology_tracking
		if episode_mapping.supported(tmdb):
			return anthology_tracking.mark(tmdb, season, episode, watched, refresh=False)
	try:
		watch_history_service = getSetting('indicators.alt')
		is_watch = int(watched) == 5
		if watch_history_service == '1' and _trakt_creds() and not trakt.isReadOnly():
			ok = bool(trakt.markEpisodeAsWatched(imdb, tvdb, season, episode) if is_watch else trakt.markEpisodeAsNotWatched(imdb, tvdb, season, episode))
			if ok:
				if _trakt_ind(): trakt.cachesyncTV(imdb, tvdb)
			else:
				if _trakt_ind():
					trakt.optimistic_patch_tv('episode', imdb, tvdb, season=season, episode=episode, watched=is_watch)
				from resources.lib.database import trakt_queue
				trakt_queue.enqueue('watch' if is_watch else 'unwatch', 'episode', imdb=imdb, tvdb=tvdb, tmdb=tmdb, season=season, episode=episode, notify=False)
		elif watch_history_service == '2' and _simkl_creds():
			if int(watched) == 5: simkl.markEpisodeAsWatched(imdb, tvdb, season, episode)
			else: simkl.markEpisodeAsNotWatched(imdb, tvdb, season, episode)
			if _simkl_ind(): simkl.cachesyncTV(imdb, tvdb)
		elif watch_history_service == '3' and _mdblist_creds():
			if int(watched) == 5: mdblist.markEpisodeAsWatched(imdb, tvdb, season, episode)
			else: mdblist.markEpisodeAsNotWatched(imdb, tvdb, season, episode)
			if _mdblist_ind(): mdblist.cachesyncTV(imdb, tvdb)
		elif watch_history_service == '4' and _custom_creds():
			if int(watched) == 5: customtrakt.markEpisodeAsWatched(imdb, tvdb, season, episode)
			else: customtrakt.markEpisodeAsNotWatched(imdb, tvdb, season, episode)
			if _custom_ind(): customtrakt.cachesyncTV(imdb, tvdb)
		elif watch_history_service == '5' and _floppy_creds() and not floppy.isReadOnly():
			if int(watched) == 5: floppy.markEpisodeAsWatched(imdb, tvdb, season, episode)
			else: floppy.markEpisodeAsNotWatched(imdb, tvdb, season, episode)
			if _floppy_ind(): floppy.cachesyncTV(imdb, tvdb)
		elif watch_history_service == '6' and _scrob_creds():
			if int(watched) == 5: scrob.markEpisodeAsWatched(imdb, tvdb, season, episode)
			else: scrob.markEpisodeAsNotWatched(imdb, tvdb, season, episode)
			if _scrob_ind(): scrob.cachesyncTV(imdb, tvdb)
		elif watch_history_service == '7' and _punchplay_creds():
			punchplay.markEpisodeDuringPlayback(imdb, tvdb, season, episode, watched)
		else:
			from resources.lib.database import watchedcache
			watchedcache.change_watched('episode', imdb, '', season=season, episode=episode, watched=int(watched))
		if watch_history_service != '1' and getSetting('trakt.markwatched') == 'true' and _trakt_creds() and not trakt.isReadOnly():
			ok = bool(trakt.markEpisodeAsWatched(imdb, tvdb, season, episode) if is_watch else trakt.markEpisodeAsNotWatched(imdb, tvdb, season, episode))
			if not ok:
				from resources.lib.database import trakt_queue
				trakt_queue.enqueue('watch' if is_watch else 'unwatch', 'episode', imdb=imdb, tvdb=tvdb, tmdb=tmdb, season=season, episode=episode, notify=False)
		if watch_history_service != '2' and getSetting('simkl.markwatched') == 'true' and _simkl_creds():
			if int(watched) == 5: simkl.markEpisodeAsWatched(imdb, tvdb, season, episode)
			else: simkl.markEpisodeAsNotWatched(imdb, tvdb, season, episode)
		if watch_history_service != '3' and getSetting('mdblist.markwatched') == 'true' and _mdblist_creds():
			if int(watched) == 5: mdblist.markEpisodeAsWatched(imdb, tvdb, season, episode)
			else: mdblist.markEpisodeAsNotWatched(imdb, tvdb, season, episode)
		if watch_history_service != '4' and getSetting('custom.markwatched') == 'true' and _custom_creds():
			if int(watched) == 5: customtrakt.markEpisodeAsWatched(imdb, tvdb, season, episode)
			else: customtrakt.markEpisodeAsNotWatched(imdb, tvdb, season, episode)
		if watch_history_service != '5' and getSetting('floppy.markwatched') == 'true' and _floppy_creds() and not floppy.isReadOnly():
			if int(watched) == 5: floppy.markEpisodeAsWatched(imdb, tvdb, season, episode)
			else: floppy.markEpisodeAsNotWatched(imdb, tvdb, season, episode)
		if watch_history_service != '6' and getSetting('scrob.markwatched') == 'true' and _scrob_creds():
			if int(watched) == 5: scrob.markEpisodeAsWatched(imdb, tvdb, season, episode)
			else: scrob.markEpisodeAsNotWatched(imdb, tvdb, season, episode)
		if watch_history_service != '7' and getSetting('punchplay.markwatched') == 'true' and _punchplay_creds():
			punchplay.markEpisodeDuringPlayback(imdb, tvdb, season, episode, watched)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def movies(name, imdb, watched):
	try:
		watch_history_service = getSetting('indicators.alt')
		if watch_history_service == '1' and _trakt_creds():
			if int(watched) == 5: trakt.watch(content_type='movie', name=name, imdb=imdb, refresh=True)
			else: trakt.unwatch(content_type='movie', name=name, imdb=imdb, refresh=True)
		elif watch_history_service == '2' and _simkl_creds():
			if int(watched) == 5: simkl.watch(content_type='movie', name=name, imdb=imdb, refresh=True)
			else: simkl.unwatch(content_type='movie', name=name, imdb=imdb, refresh=True)
		elif watch_history_service == '3' and _mdblist_creds():
			if int(watched) == 5: mdblist.watch(content_type='movie', name=name, imdb=imdb, refresh=True)
			else: mdblist.unwatch(content_type='movie', name=name, imdb=imdb, refresh=True)
		elif watch_history_service == '4' and _custom_creds():
			if int(watched) == 5: customtrakt.watch(content_type='movie', name=name, imdb=imdb, refresh=True)
			else: customtrakt.unwatch(content_type='movie', name=name, imdb=imdb, refresh=True)
		elif watch_history_service == '5' and _floppy_creds():
			if int(watched) == 5: floppy.watch(content_type='movie', name=name, imdb=imdb, refresh=True)
			else: floppy.unwatch(content_type='movie', name=name, imdb=imdb, refresh=True)
		elif watch_history_service == '6' and _scrob_creds():
			if int(watched) == 5: scrob.watch(content_type='movie', name=name, imdb=imdb, refresh=True)
			else: scrob.unwatch(content_type='movie', name=name, imdb=imdb, refresh=True)
		elif watch_history_service == '7' and _punchplay_creds():
			if int(watched) == 5: punchplay.watch(content_type='movie', name=name, imdb=imdb, refresh=True)
			else: punchplay.unwatch(content_type='movie', name=name, imdb=imdb, refresh=True)
		else:
			from resources.lib.database import watchedcache
			watchedcache.change_watched('movie', imdb, '', title=name, watched=int(watched))
			containerRefresh()
		if watch_history_service != '1' and getSetting('trakt.markwatched') == 'true' and _trakt_creds():
			if int(watched) == 5: trakt.watch(content_type='movie', name=name, imdb=imdb, refresh=False)
			else: trakt.unwatch(content_type='movie', name=name, imdb=imdb, refresh=False)
		if watch_history_service != '2' and getSetting('simkl.markwatched') == 'true' and _simkl_creds():
			if int(watched) == 5: simkl.watch(content_type='movie', name=name, imdb=imdb, refresh=False)
			else: simkl.unwatch(content_type='movie', name=name, imdb=imdb, refresh=False)
		if watch_history_service != '3' and getSetting('mdblist.markwatched') == 'true' and _mdblist_creds():
			if int(watched) == 5: mdblist.watch(content_type='movie', name=name, imdb=imdb, refresh=False)
			else: mdblist.unwatch(content_type='movie', name=name, imdb=imdb, refresh=False)
		if watch_history_service != '4' and getSetting('custom.markwatched') == 'true' and _custom_creds():
			if int(watched) == 5: customtrakt.watch(content_type='movie', name=name, imdb=imdb, refresh=False)
			else: customtrakt.unwatch(content_type='movie', name=name, imdb=imdb, refresh=False)
		if watch_history_service != '5' and getSetting('floppy.markwatched') == 'true' and _floppy_creds():
			if int(watched) == 5: floppy.watch(content_type='movie', name=name, imdb=imdb, refresh=False)
			else: floppy.unwatch(content_type='movie', name=name, imdb=imdb, refresh=False)
		if watch_history_service != '6' and getSetting('scrob.markwatched') == 'true' and _scrob_creds():
			if int(watched) == 5: scrob.watch(content_type='movie', name=name, imdb=imdb, refresh=False)
			else: scrob.unwatch(content_type='movie', name=name, imdb=imdb, refresh=False)
		if watch_history_service != '7' and getSetting('punchplay.markwatched') == 'true' and _punchplay_creds():
			if int(watched) == 5: punchplay.watch(content_type='movie', name=name, imdb=imdb, refresh=False)
			else: punchplay.unwatch(content_type='movie', name=name, imdb=imdb, refresh=False)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def tvshows(tvshowtitle, imdb, tvdb, season, watched, tmdb=''):
	clear_season_indicator_memo()
	if tmdb:
		from resources.lib.modules import episode_mapping, anthology_tracking
		if episode_mapping.supported(tmdb):
			return anthology_tracking.mark(tmdb, season, None, watched, refresh=True)
	try:
		watch_history_service = getSetting('indicators.alt')
		content_type = 'season' if season else 'tvshow'
		if watch_history_service == '1' and _trakt_creds():
			if int(watched) == 5: trakt.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
			else: trakt.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
		elif watch_history_service == '2' and _simkl_creds():
			if int(watched) == 5: simkl.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
			else: simkl.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
		elif watch_history_service == '3' and _mdblist_creds():
			if int(watched) == 5: mdblist.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
			else: mdblist.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
		elif watch_history_service == '4' and _custom_creds():
			if int(watched) == 5: customtrakt.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
			else: customtrakt.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
		elif watch_history_service == '5' and _floppy_creds():
			if int(watched) == 5: floppy.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
			else: floppy.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
		elif watch_history_service == '6' and _scrob_creds():
			if int(watched) == 5: scrob.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
			else: scrob.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
		elif watch_history_service == '7' and _punchplay_creds():
			if int(watched) == 5: punchplay.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
			else: punchplay.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=True)
		else:
			from resources.lib.database import watchedcache as wc
			from resources.lib.indexers import tmdb as tmdb_indexer
			from resources.lib.database import cache
			try:
				tmdb_result = cache.get(tmdb_indexer.TVshows().IdLookup, 96, imdb, tvdb)
				tmdb_id = str(tmdb_result.get('id')) if isinstance(tmdb_result, dict) else ''
				seasons_meta = cache.get(tmdb_indexer.TVshows().get_showSeasons_meta, 96, tmdb_id) if tmdb_id else {}
				for s in (seasons_meta if isinstance(seasons_meta, dict) else {}).get('seasons', []):
					snum = s.get('season_number', 0)
					if snum == 0: continue
					if season and str(snum) != str(season): continue
					for ep_num in range(1, s.get('episode_count', 0) + 1):
						wc.change_watched('episode', imdb, '', season=snum, episode=ep_num, title=tvshowtitle, watched=int(watched))
					wc.change_watched('season', imdb, '', season=snum, title=tvshowtitle, watched=int(watched))
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
			if not season:
				wc.change_watched('tvshow', imdb, '', title=tvshowtitle, watched=int(watched))
			containerRefresh()
		if watch_history_service != '1' and getSetting('trakt.markwatched') == 'true' and _trakt_creds():
			if int(watched) == 5: trakt.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
			else: trakt.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
		if watch_history_service != '2' and getSetting('simkl.markwatched') == 'true' and _simkl_creds():
			if int(watched) == 5: simkl.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
			else: simkl.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
		if watch_history_service != '3' and getSetting('mdblist.markwatched') == 'true' and _mdblist_creds():
			if int(watched) == 5: mdblist.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
			else: mdblist.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
		if watch_history_service != '4' and getSetting('custom.markwatched') == 'true' and _custom_creds():
			if int(watched) == 5: customtrakt.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
			else: customtrakt.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
		if watch_history_service != '5' and getSetting('floppy.markwatched') == 'true' and _floppy_creds():
			if int(watched) == 5: floppy.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
			else: floppy.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
		if watch_history_service != '6' and getSetting('scrob.markwatched') == 'true' and _scrob_creds():
			if int(watched) == 5: scrob.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
			else: scrob.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
		if watch_history_service != '7' and getSetting('punchplay.markwatched') == 'true' and _punchplay_creds():
			if int(watched) == 5: punchplay.watch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
			else: punchplay.unwatch(content_type=content_type, name=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, refresh=False)
		if watch_history_service != '0' and not (_trakt_creds() or _simkl_creds() or _mdblist_creds() or _custom_creds() or _floppy_creds() or _scrob_creds() or _punchplay_creds()):
			from metahandler import metahandlers
			from resources.lib.menus import episodes
			from sys import exit as sysexit

			name = addonInfo('name')
			dialog = progressDialogBG
			dialog.create(str(name), str(tvshowtitle))
			dialog.update(0, str(name), str(tvshowtitle))

			metaget = metahandlers.MetaData(tmdb_api_key, omdb_api_key, tvdb_api_key)
			metaget.get_meta('tvshow', name='', imdb_id=imdb)
			items = episodes.Episodes().get(tvshowtitle, '0', imdb, tvdb, {}, create_directory=False)

			for i in range(len(items)):
				items[i]['season'] = int(items[i]['season'])
				items[i]['episode'] = int(items[i]['episode'])
			try: items = [i for i in items if int('%01d' % int(season)) == int('%01d' % i['season'])]
			except: pass

			items = [{'label': '%s S%02dE%02d' % (tvshowtitle, i['season'], i['episode']), 'season': int('%01d' % i['season']), 'episode': int('%01d' % i['episode'])} for i in items]
			count = len(items)
			for i in range(count):
				if monitor.abortRequested(): return sysexit()
				dialog.update(int(100.0 / count * i), str(name), str(items[i]['label']))
				season, episode = items[i]['season'], items[i]['episode']
				metaget.get_episode_meta('', imdb_id=imdb, season=season, episode=episode)
				metaget.change_watched('episode', '', imdb_id=imdb, season=season, episode=episode, watched=int(watched))
			tvshowsUpdate(imdb=imdb, tvdb=tvdb)

			try: dialog.close()
			except: pass
			del dialog
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def seasons(tvshowtitle, imdb, tvdb, season, watched):
	tvshows(tvshowtitle=tvshowtitle, imdb=imdb, tvdb=tvdb, season=season, watched=watched)

def episodes(name, imdb, tvdb, season, episode, watched, tmdb=''):
	clear_season_indicator_memo()
	if tmdb:
		from resources.lib.modules import episode_mapping, anthology_tracking
		if episode_mapping.supported(tmdb):
			return anthology_tracking.mark(tmdb, season, episode, watched, refresh=True)
	try:
		watch_history_service = getSetting('indicators.alt')
		if watch_history_service == '1' and _trakt_creds():
			if int(watched) == 5: trakt.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
			else: trakt.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
		elif watch_history_service == '2' and _simkl_creds():
			if int(watched) == 5: simkl.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
			else: simkl.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
		elif watch_history_service == '3' and _mdblist_creds():
			if int(watched) == 5: mdblist.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
			else: mdblist.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
		elif watch_history_service == '4' and _custom_creds():
			if int(watched) == 5: customtrakt.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
			else: customtrakt.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
		elif watch_history_service == '5' and _floppy_creds():
			if int(watched) == 5: floppy.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
			else: floppy.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
		elif watch_history_service == '6' and _scrob_creds():
			if int(watched) == 5: scrob.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
			else: scrob.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
		elif watch_history_service == '7' and _punchplay_creds():
			if int(watched) == 5: punchplay.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
			else: punchplay.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=True)
		else:
			from resources.lib.database import watchedcache
			watchedcache.change_watched('episode', imdb, '', season=season, episode=episode, title=name, watched=int(watched))
			containerRefresh()
		if watch_history_service != '1' and getSetting('trakt.markwatched') == 'true' and _trakt_creds():
			if int(watched) == 5: trakt.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
			else: trakt.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
		if watch_history_service != '2' and getSetting('simkl.markwatched') == 'true' and _simkl_creds():
			if int(watched) == 5: simkl.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
			else: simkl.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
		if watch_history_service != '3' and getSetting('mdblist.markwatched') == 'true' and _mdblist_creds():
			if int(watched) == 5: mdblist.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
			else: mdblist.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
		if watch_history_service != '4' and getSetting('custom.markwatched') == 'true' and _custom_creds():
			if int(watched) == 5: customtrakt.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
			else: customtrakt.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
		if watch_history_service != '5' and getSetting('floppy.markwatched') == 'true' and _floppy_creds():
			if int(watched) == 5: floppy.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
			else: floppy.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
		if watch_history_service != '6' and getSetting('scrob.markwatched') == 'true' and _scrob_creds():
			if int(watched) == 5: scrob.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
			else: scrob.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
		if watch_history_service != '7' and getSetting('punchplay.markwatched') == 'true' and _punchplay_creds():
			if int(watched) == 5: punchplay.watch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
			else: punchplay.unwatch(content_type='episode', name=name, imdb=imdb, tvdb=tvdb, season=season, episode=episode, refresh=False)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def tvshowsUpdate(imdb, tvdb):
	clear_season_indicator_memo()
	try:
		if _trakt_creds(): return
		if _simkl_creds(): return
		if _mdblist_creds(): return
		if _custom_creds(): return
		if _floppy_creds(): return
		if _scrob_creds(): return
		if _punchplay_creds(): return
		from metahandler import metahandlers
		from resources.lib.menus import seasons, episodes
		from resources.lib.indexers import tmdb as tmdb_indexer
		from resources.lib.database import cache

		# name = addonInfo('name')
		metaget = metahandlers.MetaData(tmdb_api_key, omdb_api_key, tvdb_api_key)
		show_meta = metaget.get_meta('tvshow', name='', imdb_id=imdb)
		tvshowtitle = show_meta.get('title', '') # useless because it's in cleantitle format
		# seasons_meta = seasons.Seasons().get('', '', imdb, '', tvdb, {}, create_directory=False)
		# items = seasons.Seasons().get('', '', imdb, '', tvdb, {}, create_directory=False)
	# def get(self, tvshowtitle, year, imdb, tmdb, tvdb, art, idx=True, create_directory=True):

		tmdb = ''
		if not tmdb and (imdb or tvdb):
			try:
				result = cache.get(tmdb_indexer.TVshows().IdLookup, 96, imdb, tvdb)
				tmdb = str(result.get('id')) if result else ''
			except:
				if getSetting('debug.level') != '1': return
				from resources.lib.modules import log_utils
				return log_utils.log('tvshowtitle: (%s) missing tmdb_id: ids={imdb: %s, tmdb: %s, tvdb: %s}' % (tvshowtitle, imdb, tmdb, tvdb), __name__, log_utils.LOGDEBUG) # log TMDb shows that they do not have
		items = cache.get(tmdb_indexer.TVshows().get_showSeasons_meta, 96, tmdb)
		items = items.get('seasons', [])
		# for i in items:

		# items = episodes.Episodes().get('', '', imdb, '', tvdb, {}, create_directory=False)
	# def get(self, tvshowtitle, year, imdb, tmdb, tvdb, meta, season=None, episode=None, create_directory=True):

		for i in range(len(items)):
			items[i]['season'] = int(items[i]['season'])
			items[i]['episode'] = int(items[i]['episode'])

		seasons = {}
		for i in items:
			if i['season'] not in seasons: seasons[i['season']] = []
			seasons[i['season']].append(i)

		countSeason = 0
		metaget.get_seasons('', imdb, seasons.keys()) # Must be called to initialize the database.

		for key, value in iter(seasons.items()):
			countEpisode = 0
			for i in value:
				countEpisode += int(metaget._get_watched_episode({'imdb_id': i['imdb'], 'season': i['season'], 'episode': i['episode'], 'premiered': ''}) == 5)
			countSeason += int(countEpisode == len(value))
			metaget.change_watched('season', '', imdb_id=imdb, season=key, watched = 5 if countEpisode == len(value) else 4)
		metaget.change_watched('tvshow', '', imdb_id=imdb, watched = 5 if countSeason == len(seasons.keys()) else 4)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	containerRefresh()
