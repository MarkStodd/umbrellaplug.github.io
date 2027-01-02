# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""

from hashlib import md5
from threading import Thread
from json import dumps as jsdumps, loads as jsloads
from sys import argv
from sqlite3 import dbapi2 as database
from urllib.parse import unquote
import xbmc
from resources.lib.database.cache import clear_local_bookmarks
from resources.lib.database.metacache import fetch as fetch_metacache
from resources.lib.database.traktsync import fetch_bookmarks
from resources.lib.modules import control
from resources.lib.modules import log_utils
from resources.lib.modules import playcount
from resources.lib.modules.lazy_modules import trakt, simkl, mdblist, customtrakt, floppy, scrob, punchplay, simklsync
from resources.lib.modules import opensubs
from difflib import SequenceMatcher
from resources.lib.modules.source_utils import seas_ep_filter
from urllib.request import urlopen, Request
import fnmatch
import os
import re
import time

LOGINFO = 1
getLS = control.lang
getSetting = control.setting
homeWindow = control.homeWindow
playerWindow = control.playerWindow

# Progress below this is "just started"; it must never become a remote resume point.
from resources.lib.modules.playback_progress import MIN_RESUME_PERCENT as _MIN_SCROBBLE_PERCENT
# Non-zero offset returned when a percent resume point exists but meta has no
# runtime. It only marks that a resume is pending; Player._seek_resume seeks to
# resume_percent of the file's real length.
_RESUME_BY_PERCENT = 1.0


def _remote_playback_enabled(scrobble_source, provider_source, markwatched_setting):
	"""Local resume tracking does not send remote progress/scrobble events."""
	return (scrobble_source != '0'
		and (scrobble_source == provider_source or getSetting(markwatched_setting) == 'true'))


def _mdblist_restore_started(since):
	"""Give Kodi's return-to-directory reload a chance before queuing another."""
	from urllib.parse import urlsplit, parse_qsl
	def is_progress():
		path = control.infoLabel('Container.FolderPath')
		return (urlsplit(path).netloc == 'plugin.video.umbrella'
			and dict(parse_qsl(urlsplit(path).query)).get('action') == 'mdblist_calendar')
	if not is_progress(): return False
	for _ in range(40):
		try: started = float(homeWindow.getProperty('umbrella.mdb.build_started') or 0)
		except (ValueError, TypeError): started = 0
		if started >= since:
			return True
		# An existing populated directory still needs the explicit watched refresh.
		if control.infoLabel('Container.NumItems') not in ('', '0'): return False
		if control.monitor.waitForAbort(0.25): return True
		if not is_progress(): return True # user navigated away while waiting
	return False # no automatic reload appeared; retain the explicit fallback


def _navigation_busy():
	return (control.condVisibility('Window.IsActive(busydialog)')
		or control.condVisibility('Window.IsActive(busydialognocancel)'))


def _playback_refresh_target_matches(folder):
	# FolderPath still names the previous directory while Back is loading its
	# parent. Refreshing then cancels that navigation and reloads the old folder.
	if _navigation_busy(): return False
	return not folder or control.infoLabel('Container.FolderPath') == folder


def _refresh_after_player_closes(request_id, watched_update_thread=None, folder=''):
	"""Refresh only after Kodi has restored the underlying window."""
	try:
		refresh_started = time.time()
		# used to detect when the full screen playback window has been destroyed.
		for _ in range(20):
			if (not control.player.isPlaying()
					and not control.condVisibility('Window.IsActive(fullscreenvideo)')):
				break
			if control.monitor.waitForAbort(0.25): return
		else:
			log_utils.log('post-playback refresh abandoned: player window did not close', level=log_utils.LOGDEBUG)
			return
		for _ in range(20):
			if 'plugin.video.umbrella' in control.infoLabel('Container.PluginName'):
				break
			if control.monitor.waitForAbort(0.25): return
		else:
			log_utils.log('post-playback container refresh skipped: Umbrella directory was not restored', level=log_utils.LOGDEBUG)
			return
		# Episode watch-history updates run off the player callback thread. Do not
		# rebuild the directory until the provider write and indicator sync finish.
		if watched_update_thread and watched_update_thread.is_alive():
			watched_update_thread.join(20)
			if watched_update_thread.is_alive():
				log_utils.log('post-playback refresh continuing after watched update timeout', level=log_utils.LOGWARNING)
		if _mdblist_restore_started(refresh_started): return
		if control.monitor.waitForAbort(0.5): return
		# A loading spinner is usually brief. Let it settle (up to 3 seconds), then
		# check the folder: if Back was pressed it will have changed and we skip,
		# otherwise the watched-state refresh still happens.
		for _ in range(12):
			if not _navigation_busy(): break
			if control.monitor.waitForAbort(0.25): return
		if homeWindow.getProperty('umbrella.container_refresh_request') != request_id:
			return
		if not _playback_refresh_target_matches(folder):
			log_utils.log('post-playback container refresh skipped: directory changed or navigation is loading', level=log_utils.LOGDEBUG)
			return
		homeWindow.clearProperty('umbrella.container_refresh_request')
		homeWindow.clearProperty('umbrella.playback_cleanup')
		homeWindow.clearProperty('umbrella.widget_refresh_pending')
		log_utils.log('container.refresh issued after player window closed', level=log_utils.LOGDEBUG)
		control.refresh()
	except: log_utils.error()
	finally:
		# Do not leave refreshes disabled if Kodi aborts or never restores the
		# directory. A newer playback request owns a different request id.
		if homeWindow.getProperty('umbrella.container_refresh_request') == request_id:
			homeWindow.clearProperty('umbrella.container_refresh_request')
			homeWindow.clearProperty('umbrella.playback_cleanup')


def _playlist_position():
	position = control.playlist.getposition()
	current = playerWindow.getProperty('umbrella.queue.current')
	if current:
		for index in range(control.playlist.size()):
			if control.playlist[index].getPath() == current: return index
	if position == -1 and control.playlist.size() > 1:
		# Only treat our own detached queue as current + next.
		next_url = playerWindow.getProperty('umbrella.standalone.next')
		if next_url and control.playlist[1].getPath() == next_url: return 0
	return position


def _next_playlist_index():
	"""Locate our queued episode even when Kodi detached the current stream."""
	next_url = playerWindow.getProperty('umbrella.standalone.next')
	current = playerWindow.getProperty('umbrella.queue.current')
	if next_url and next_url != current:
		for index in range(control.playlist.size()):
			if control.playlist[index].getPath() == next_url: return index
	position = _playlist_position()
	return position + 1 if 0 <= position < control.playlist.size() - 1 else None


def _reset_binge_streak():
	playerWindow.setProperty('umbrella.binge.episodes', '0')
	playerWindow.setProperty('umbrella.binge.start_ts', str(time.monotonic()))


def advance_playnext(expected_path=None):
	"""Select one next item, including a queue not attached to Kodi's player."""
	if playerWindow.getProperty('umbrella.playnext.transition') == 'true': return False
	if expected_path:
		try:
			if control.player.getPlayingFile() != expected_path: return False
		except Exception: return False
	next_index = _next_playlist_index()
	if next_index is None: return False
	playerWindow.setProperty('umbrella.playnext.transition', 'true')
	try:
		if control.playlist.getposition() == -1 or next_index != control.playlist.getposition() + 1:
			playerWindow.clearProperty('umbrella.standalone.next')
			control.player.play(control.playlist, startpos=next_index)
		else:
			control.player.playnext()
		return True
	except Exception:
		playerWindow.clearProperty('umbrella.playnext.transition')
		log_utils.error()
		return False


def _floppy_completion_reached(current_time, media_length, credits=None, next_episode=False):
	if next_episode: return True
	position, duration = float(current_time or 0), float(media_length or 0)
	if credits is not None and float(credits) > 0 and position >= float(credits): return True
	return duration > 0 and position >= duration * 0.9


_VIDEO_MIME_MAP = {
	'.mkv': 'video/x-matroska',
	'.mp4': 'video/mp4',
	'.m4v': 'video/mp4',
	'.avi': 'video/x-msvideo',
	'.ts': 'video/mp2t',
	'.m2ts': 'video/mp2t',
	'.webm': 'video/webm',
	'.mov': 'video/quicktime',
}


def _guess_video_mimetype(url):
	if not url:
		return None
	clean = url.split('|', 1)[0].split('?', 1)[0].lower()
	for ext, mime in _VIDEO_MIME_MAP.items():
		if clean.endswith(ext):
			return mime
	return None


def _resolve_credit_skip(credit_start, credit_end, post_credits=None, media_length=0.0, end_margin=20.0):
	"""Determine skip target and prompt label for a credits segment.

	Returns (target_time, action, label_id):
	  - action == 'post_credits' (label 49025: Skip to Post-Credits) when an explicit
	    post-credits scene exists or credits end meaningfully before the file runtime.
	  - action == 'credits' (label 49024: Skip Credits) when credits run to the end.
	"""
	start = float(credit_start)
	end = float(credit_end) if credit_end is not None else None
	duration = float(media_length or 0.0)

	if post_credits is not None:
		post_start = float(post_credits[0])
		if post_start > start and (duration <= 0 or post_start < duration - 2.0):
			return post_start, 'post_credits', 49025

	if end is not None and end > start and duration > 0 and end < (duration - end_margin):
		return end, 'post_credits', 49025

	if duration > 0:
		target = min(duration, max(start + 1.0, duration - 1.5))
		if end is not None and end > start and end < target:
			target = end
		return target, 'credits', 49024
	if end is not None and end > start:
		return end, 'credits', 49024
	return start, 'credits', 49024


def finish_credits_skip(running_path=None):
	"""Finish playback when skipping end-of-file credits: advance playlist or stop."""
	skipped_path = running_path or ''
	if not skipped_path:
		try:
			skipped_path = xbmc.Player().getPlayingFile()
		except Exception:
			skipped_path = ''
	if skipped_path:
		playerWindow.setProperty('umbrella.credits_skipped_path', skipped_path)
	if _next_playlist_index() is not None:
		if advance_playnext(running_path):
			return
	xbmc.Player().stop()


class Player(xbmc.Player):
	def __init__(self):
		xbmc.Player.__init__(self)
		self.play_next_triggered = False
		self.preScrape_triggered = False
		self.playbackStopped_triggered = False
		self.playback_resumed = False
		self.onPlayBackStopped_ran = False
		self.scrobble_sent = False
		self.scrobble_sent = False
		self.av_started_ran = False
		self._playback_path = None
		self.media_type = None
		self.DBID = None
		self.offset = '0'
		self.trakt_resume_percent = None
		self.mdblist_resume_percent = None
		self.resume_percent = None
		self.media_length = 0
		self.current_time = 0
		self.meta = {}
		self.enable_playnext = getSetting('enable.playnext') == 'true'
		self.playnext_time = int(getSetting('playnext.time')) or 60
		self.playnext_percentage = int(getSetting('playnext.percent')) or 80
		self.markwatched_percentage = int(getSetting('markwatched.percent')) or 85
		self.watched_during_playback = False
		self.watched_update_thread = None
		self.traktCredentials = trakt.getTraktCredentialsInfo()
		self.simklCredentials = simkl.getSimKLCredentialsInfo()
		self.mdblistCredentials = mdblist.getMDBListCredentialsInfo()
		self.customCredentials = customtrakt.getCustomCredentialsInfo()
		self.floppyCredentials = floppy.getFloppyCredentialsInfo()
		self.scrobCredentials = scrob.getScrobCredentialsInfo()
		self.punchplayCredentials = punchplay.getPunchPlayCredentialsInfo()
		self._scrob_heartbeat_at = 0
		self._punchplay_heartbeat_at = 0
		self._trakt_checkpoint_at = 0.0
		self.prefer_tmdbArt = getSetting('prefer.tmdbArt') == 'true'
		self.subtitletime = None
		self._sub_playback_start = 0.0
		self._sub_last_checked = 0.0
		self._sub_last_key = None
		self._sub_last_parsed = None
		self._sub_av_ready_checked = False
		self._sub_lookup_inflight = False
		self._sub_async_result = None
		self.debuglog = getSetting('debug.enabled') == 'true' and getSetting('debug.level') == '1'
		self.multi_season = getSetting('umbrella.multiSeason') == 'true'
		self.playnext_method = getSetting('playnext.method')
		self.playnext_theme = getSetting('playnext.theme')
		self.playnext_min = getSetting('playnext.min.seconds')
		self.skip_intro_auto = getSetting('skip.intro.auto') == 'true'
		self.skip_recap_auto = getSetting('skip.recap.auto') == 'true'
		self.skip_credits_auto = getSetting('skip.credits.auto') == 'true'
		self.skip_intro_enabled = getSetting('skip.intro.enable') == 'true' or self.skip_intro_auto
		self.skip_recap_enabled = getSetting('skip.recap.enable') == 'true' or self.skip_recap_auto
		self.skip_credits_enabled = getSetting('skip.credits.enable') == 'true' or self.skip_credits_auto
		self.skip_movie_intro_auto = getSetting('skip.movie.intro.auto') == 'true'
		self.skip_movie_credits_auto = getSetting('skip.movie.credits.auto') == 'true'
		self.skip_movie_intro_enabled = getSetting('skip.movie.intro.enable') == 'true' or self.skip_movie_intro_auto
		self.skip_movie_credits_enabled = getSetting('skip.movie.credits.enable') == 'true' or self.skip_movie_credits_auto
		self.skip_intro = None
		self.skip_recaps = []
		self.segment_credits = None
		self.segment_credits_segments = []
		self.segment_post_credits = None
		self.segment_lookup_complete = False
		self.skip_intro_prompted = False
		self.skip_recaps_prompted = set()
		self.skip_credits_prompted = set()
		self.skip_intro_lookup_started = False
		self.custom_rewatch = False
		playerWindow.setProperty('umbrella.playnextPlayPressed', str(0))

	def play_source(self, title, year, season, episode, imdb, tmdb, tvdb, url, meta, debridPackCall=False):
		self._playback_folder = control.infoLabel('Container.FolderPath')
		#if self.debuglog:
			#try:
				#log_utils.log('play_source Title: %s Type: %s' % (str(title), type(title)), level=log_utils.LOGDEBUG)
				#log_utils.log('play_source Year: %s Type: %s' % (str(year), type(year)), level=log_utils.LOGDEBUG)
				#log_utils.log('play_source Season: %s Type: %s' % (str(season), type(season)), level=log_utils.LOGDEBUG)
				#log_utils.log('play_source Episode: %s Type: %s' % (str(episode), type(episode)), level=log_utils.LOGDEBUG)
				#log_utils.log('play_source IMDB: %s Type: %s TMDB: %s Type: %s TVDB: %s Type: %s' % (str(imdb), type(imdb), str(tmdb), type(tmdb), str(tvdb), type(tvdb)), level=log_utils.LOGDEBUG)
				#log_utils.log('play_source URL: %s Type: %s' % (str(url), type(url)), level=log_utils.LOGDEBUG)
				#log_utils.log('play_source Meta: %s Type: %s' % (str(self.meta), type(self.meta)), level=log_utils.LOGDEBUG)
			#except:
				#log_utils.error()
		try:
			from sys import argv # some functions like ActivateWindow() throw invalid handle less this is imported here.
			if not url: raise Exception
			# if self.debuglog:
			# 	log_utils.log('Play Source Received title: %s year: %s metatype: %s' % (title, year, type(meta)), level=log_utils.LOGDEBUG)
			self.media_type = 'movie' if season is None or episode is None else 'episode'
			self.title, self.year = title, str(year)
			if self.media_type == 'movie':
				self.name, self.season, self.episode = '%s (%s)' % (title, self.year), None, None
			
			elif self.media_type == 'episode':
				self.name, self.season, self.episode = '%s S%02dE%02d' % (title, int(season), int(episode)), '%01d' % int(season), '%01d' % int(episode)
			self.imdb, self.tmdb, self.tvdb = imdb or '', tmdb or '', tvdb or ''
			self.ids = {'imdb': self.imdb, 'tmdb': self.tmdb, 'tvdb': self.tvdb}
## - compare meta received to database and use largest(eventually switch to a request to fetch missing db meta for item)
			self.imdb_user = getSetting('imdbuser').replace('ur', '')
			self.tmdb_key = getSetting('tmdb.apikey')
			if not self.tmdb_key: self.tmdb_key = 'edde6b5e41246ab79a2697cd125e1781'
			self.tvdb_key = getSetting('tvdb.apikey')
			if self.media_type == 'episode': self.user = str(self.imdb_user) + str(self.tvdb_key)
			else: self.user = str(self.tmdb_key)
			self.lang = control.apiLanguage()['tvdb']
			meta1 = dict((k, v) for k, v in iter(meta.items()) if v is not None and v != '') if meta else None
			meta2 = fetch_metacache([{'imdb': self.imdb, 'tmdb': self.tmdb, 'tvdb': self.tvdb}], self.lang, self.user)[0]
			if meta2 != self.ids: meta2 = dict((k, v) for k, v in iter(meta2.items()) if v is not None and v != '')
			if meta1 is not None:
				try:
					if len(meta2) > len(meta1):
						meta2.update(meta1)
						meta = meta2
					else: meta = meta1
				except: log_utils.error()
			else: meta = meta2 if meta2 != self.ids else meta1
##################
			self.poster = meta.get('poster') if meta else ''
			self.fanart = meta.get('fanart') if meta else ''
			self.meta = meta
			poster, thumb, season_poster, fanart, banner, clearart, clearlogo, discart, meta = self.getMeta(meta)
			try:
				bookmark = Bookmarks()
				self.trakt_resume_percent = None
				self.mdblist_resume_percent = None
				self.resume_percent = None
				# Kodi's fourth plugin argument is resume:true only when the caller asked
				# Kodi to resume (PlayMedia(url,resume) or JSON-RPC Player.Open with
				# resume). Umbrella list items carry no Kodi resume point, so Kodi shows
				# no resume menu of its own; Umbrella's prompt/auto-resume decides.
				kodi_resume = None
				if len(argv) > 3 and str(argv[3]).lower() in ('resume:true', 'resume:false'):
					kodi_resume = str(argv[3]).lower() == 'resume:true'
				log_utils.log('play_source resume arg: argv[3]=%s kodi_resume=%s handle=%s container=%s' % (argv[3] if len(argv) > 3 else 'missing', kodi_resume, argv[1] if len(argv) > 1 else 'missing', control.infoLabel('Container.PluginName') or 'none'), level=log_utils.LOGDEBUG)
				self.offset = bookmark.get(name=self.name, imdb=imdb, tmdb=tmdb, tvdb=tvdb, season=season, episode=episode, year=self.year, runtime=meta.get('duration') if meta else 0, kodi_resume=kodi_resume)
				self.trakt_resume_percent = bookmark.trakt_resume_percent
				self.mdblist_resume_percent = bookmark.mdblist_resume_percent
				self.resume_percent = bookmark.resume_percent
				self.custom_rewatch = bookmark.custom_rewatch
			except:
				if self.debuglog:
					log_utils.log('Get offset failed in player play_source name:%s imdb: %s tmdb: %s tvdb: %s' % (str(self.name), imdb, tmdb, tvdb),1)
				self.offset = '0'
				self.resume_percent = None
			if self.offset == '-1':
				if self.debuglog:
					log_utils.log('User requested playback cancel', level=log_utils.LOGDEBUG)
				control.notification(message=32328)
				return control.cancelPlayback()
			item = control.item(path=url)
			#item.setUniqueIDs(self.ids) #changed for kodi20 setinfo method
			setUniqueIDs = self.ids #changed for kodi20 setinfo method
			if self.media_type == 'episode':
				art = {'tvshow.clearart': clearart, 'tvshow.clearlogo': clearlogo, 'tvshow.discart': discart, 'thumb': thumb, 'tvshow.poster': season_poster, 'season.poster': season_poster, 'tvshow.fanart': fanart}
			else:
				art = {'clearart': clearart, 'clearlogo': clearlogo, 'discart': discart, 'thumb': thumb, 'poster': poster, 'fanart': fanart}
			item.setArt({key: value or '' for key, value in art.items()})
			#if 'castandart' in meta: item.setCast(meta.get('castandart', '')) #changed for kodi20 setinfo method
			#item.setInfo(type='video', infoLabels=control.metadataClean(meta))
			control.set_info(item, meta, setUniqueIDs=setUniqueIDs, fileNameandPath=url) #changed for kodi20 setinfo method

			item.setProperty('IsPlayable', 'true')
			lower_url = (url or '').split('|', 1)[0].split('?', 1)[0].lower()
			if lower_url.startswith(('http://', 'https://')) and not lower_url.endswith(('.m3u8', '.mpd')):
				mime = _guess_video_mimetype(url)
				if mime:
					item.setMimeType(mime)
				item.setContentLookup(False)
			playlistAdded = self.checkPlaylist(item)
			if debridPackCall: 
				control.player.play(url, item) # seems this is only way browseDebrid pack files will play and have meta marked as watched
				if self.debuglog:
					log_utils.log('debridPackCallPlayed file as player.play', level=log_utils.LOGDEBUG)
			else:
				if playlistAdded:
					control.player.play(control.playlist)
				else:
					control.resolve(int(argv[1]), True, item)
				if self.media_type == 'episode' and self.enable_playnext:
					Thread(target=self.addEpisodetoPlaylist, daemon=True).start()
				if self.debuglog:
					log_utils.log('Played file as resolve.', level=log_utils.LOGDEBUG)
			homeWindow.setProperty('script.trakt.ids', jsdumps(self.ids))
			self.keepAlive()
			# Kodi tears down this invocation when play_source returns. Keep the
			# bounded refresh worker alive long enough to finish its final checks.
			refresh_thread = getattr(self, '_container_refresh_thread', None)
			if refresh_thread and refresh_thread.is_alive(): refresh_thread.join(36)
			homeWindow.clearProperty('script.trakt.ids')
		except:
			log_utils.error()
			return control.cancelPlayback()

	def _close_mdblist_session(self):
		# Must run before the watched mark: afterwards MDBList ignores pause/stop for the
		# item ("recently marked as watched") and the session opened at start or resume
		# expires into ~79% paused progress, i.e. back into Finish Watching.
		try:
			if self.mdblistCredentials and _remote_playback_enabled(getSetting('scrobble.source'), '3', 'mdblist.markwatched'):
				mdblist._clear_scrobble_session('movie' if self.media_type == 'movie' else 'episode',
					self.imdb, self.tmdb, self.tvdb, self.season or '', self.episode or '')
		except: log_utils.error()

	def _mark_episode_watched(self):
		self._close_mdblist_session()
		playcount.markEpisodeDuringPlayback(self.imdb, self.tvdb, self.season, self.episode, '5', self.tmdb)

	def addEpisodetoPlaylist(self):
		try:
			from resources.lib.menus import seasons, episodes
			if self.debuglog: log_utils.log('addEpisodetoPlaylist: starting for "%s" S%sE%s tmdb=%s imdb=%s multi_season=%s' % (self.meta.get('tvshowtitle', ''), self.season, self.episode, self.tmdb, self.imdb, self.multi_season), level=log_utils.LOGDEBUG)
			if self.season is None or self.episode is None:
				if self.debuglog: log_utils.log('addEpisodetoPlaylist: season or episode is None (season=%s episode=%s)' % (self.season, self.episode), level=log_utils.LOGWARNING)
				return
			try:
				season_int = int(self.season)
				episode_int = int(self.episode)
			except (TypeError, ValueError):
				if self.debuglog: log_utils.log('addEpisodetoPlaylist: cannot convert season/episode to int (season=%s episode=%s)' % (self.season, self.episode), level=log_utils.LOGWARNING)
				return
			def safe_int(val):
				try:
					return int(val)
				except (TypeError, ValueError):
					return None
			seasons_list = seasons.Seasons().tmdb_list(tvshowtitle='', imdb='', tmdb=self.tmdb, tvdb='', art=None)
			if not seasons_list:
				if self.debuglog: log_utils.log('addEpisodetoPlaylist: tmdb_list returned empty/None for tmdb=%s' % self.tmdb, level=log_utils.LOGWARNING)
				return
			season_nums = []
			for s in seasons_list:
				if isinstance(s, dict):
					val = s.get('season')
					try:
						if val is not None:
							s_num = int(val)
							if s_num >= season_int and (self.multi_season or s_num == season_int):
								season_nums.append(s_num)
					except (TypeError, ValueError):
						continue
			season_nums = sorted(set(season_nums))
			if self.debuglog: log_utils.log('addEpisodetoPlaylist: candidate seasons %s' % season_nums, level=log_utils.LOGDEBUG)
			show_meta = dict(self.meta)
			try:
				series_rating = next(float(s.get('rating') or 0) for s in seasons_list if float(s.get('rating') or 0) > 0)
				show_meta['rating'] = series_rating
			except: pass
			found_current = False
			item = None
			for s_num in season_nums:
				season_eps = episodes.Episodes().get(self.meta.get('tvshowtitle'), self.meta.get('year'), self.imdb, self.tmdb, self.tvdb, show_meta, season=s_num, create_directory=False) or []
				for ep in season_eps:
					if not isinstance(ep, dict) or ep.get('unaired') == 'true':
						continue
					if found_current:
						item = ep
						break
					s_int = safe_int(ep.get('season'))
					e_int = safe_int(ep.get('episode'))
					if s_int is not None and e_int is not None and s_int == season_int and e_int == episode_int:
						found_current = True
				if item is not None:
					break
			if not found_current:
				if self.debuglog: log_utils.log('addEpisodetoPlaylist: current episode S%sE%s not found in seasons %s' % (season_int, episode_int, season_nums), level=log_utils.LOGWARNING)
				return
			if item is None:
				if self.debuglog: log_utils.log('addEpisodetoPlaylist: no next episode after S%sE%s' % (season_int, episode_int), level=log_utils.LOGWARNING)
				return
			if not isinstance(item, dict):
				if self.debuglog: log_utils.log('addEpisodetoPlaylist: next item is not a dict', level=log_utils.LOGWARNING)
				return
			item_season = safe_int(item.get('season')) if isinstance(item, dict) else None
			if item_season is None:
				if self.debuglog: log_utils.log('addEpisodetoPlaylist: next item has no season value', level=log_utils.LOGWARNING)
				return
			if item_season > season_int and not self.multi_season:
				if self.debuglog: log_utils.log('addEpisodetoPlaylist: next episode is S%sE%s but multi_season is disabled - not adding to playlist' % (item_season, item.get('episode')), level=log_utils.LOGWARNING)
				return
			# Preserve an existing user playlist, using the incoming episode's URL
			# to locate its successor instead of Kodi's possibly stale position.
			current_url = getattr(self, '_queue_current', '')
			if current_url:
				for position in range(control.playlist.size() - 1):
					if control.playlist[position].getPath() == current_url:
						playerWindow.setProperty('umbrella.standalone.next', control.playlist[position + 1].getPath())
						return
			playlist_items = episodes.Episodes().episodeDirectory([item], next=False, playlist=True)
			added = False
			if getattr(self, 'av_started_ran', False) and not self.isPlayingVideo(): return
			for url, li, folder in playlist_items:
				if url and li:
					# A stale Kodi position can point behind the episode resolving now.
					# Check the actual next URL rather than treating any later row as next.
					if not any(control.playlist[index].getPath() == url for index in range(control.playlist.size())):
						control.playlist.add(url=url, listitem=li)
					playerWindow.setProperty('umbrella.standalone.next', url)
					added = True
					if self.debuglog: log_utils.log('addEpisodetoPlaylist: successfully added S%sE%s to playlist (playlist size now: %s)' % (item.get('season'), item.get('episode'), control.playlist.size()), level=log_utils.LOGDEBUG)
			if not added:
				if self.debuglog: log_utils.log('addEpisodetoPlaylist: episodeDirectory returned no valid items for S%sE%s' % (item.get('season'), item.get('episode')), level=log_utils.LOGWARNING)
		except Exception:
			log_utils.error()

	def getMeta(self, meta):
		try:
			if not meta or not isinstance(meta, dict) or ('videodb' in control.infoLabel('ListItem.FolderPath')): raise Exception()
			#
			def getDBID(meta):
				try:
					try:
						int(self.year)
					except (TypeError, ValueError):
						return None
					if self.media_type == 'movie':
						meta = control.jsonrpc('{"jsonrpc": "2.0", "method": "VideoLibrary.GetMovies", "params": {"filter":{"or": [{"field": "year", "operator": "is", "value": "%s"}, {"field": "year", "operator": "is", "value": "%s"}, {"field": "year", "operator": "is", "value": "%s"}]}, "properties" : ["title", "originaltitle", "uniqueid", "year", "premiered", "genre", "studio", "country", "runtime", "rating", "votes", "mpaa", "director", "writer", "cast", "plot", "plotoutline", "tagline", "thumbnail", "art", "file"]}, "id": 1}' % (self.year, str(int(self.year) + 1), str(int(self.year) - 1)))
						meta = jsloads(meta)['result']['movies']
						try:
							meta = [i for i in meta if (isinstance(i, dict) and ((i.get('uniqueid', {}).get('imdb', '') == self.imdb) or (i.get('uniqueid', {}).get('unknown', '') == self.imdb)))] # scraper now using "unknown"
						except:
							if self.debuglog:
								log_utils.log('Get Meta Failed in getMeta: %s' % str(meta), level=log_utils.LOGDEBUG)
							meta = None
						if meta: meta = meta[0]
						else: raise Exception()
						return meta.get('movieid')
					if self.media_type == 'episode':
						show_meta = control.jsonrpc('{"jsonrpc": "2.0", "method": "VideoLibrary.GetTVShows", "params": {"filter":{"or": [{"field": "year", "operator": "is", "value": "%s"}, {"field": "year", "operator": "is", "value": "%s"}, {"field": "year", "operator": "is", "value": "%s"}]}, "properties" : ["title", "originaltitle", "uniqueid", "mpaa", "year", "genre", "runtime", "thumbnail", "file"]}, "id": 1}' % (self.year, str(int(self.year)+1), str(int(self.year)-1)))
						show_meta = jsloads(show_meta)['result']['tvshows']
						show_meta = [i for i in show_meta if isinstance(i, dict) and ((i.get('uniqueid', {}).get('imdb', '') == self.imdb) or (i.get('uniqueid', {}).get('unknown', '') == self.imdb))]
						if show_meta: show_meta = show_meta[0]
						else: raise Exception()
						tvshowid = show_meta['tvshowid']
						if tvshowid:
							dbidmetameta = control.jsonrpc('{"jsonrpc": "2.0", "method": "VideoLibrary.GetEpisodes", "params":{"tvshowid": %d, "filter":{"and": [{"field": "season", "operator": "is", "value": "%s"}, {"field": "episode", "operator": "is", "value": "%s"}]}, "properties": ["showtitle", "title", "season", "episode", "firstaired", "runtime", "rating", "director", "writer", "cast", "plot", "thumbnail", "art", "file"]}, "id": 1}' % (tvshowid, self.season, self.episode))
							dbidmetameta = jsloads(dbidmetameta)['result']['episodes']
						if dbidmetameta: meta = dbidmetameta[0]
						else: raise Exception()
						return meta.get('episodeid')
				except:
					log_utils.error()
					return None
			poster = meta.get('poster3') or meta.get('poster2') or meta.get('poster') #poster2 and poster3 may not be passed anymore
			thumb = meta.get('thumb')
			thumb = thumb or poster or control.addonThumb()
			season_poster = meta.get('season_poster') or poster
			fanart = meta.get('fanart')
			banner = meta.get('banner')
			clearart = meta.get('clearart')
			clearlogo = meta.get('clearlogo')
			discart = meta.get('discart')
			if 'mediatype' not in meta:
				meta.update({'mediatype': 'episode' if self.episode else 'movie'})
				if self.episode: meta.update({'tvshowtitle': self.title, 'season': self.season, 'episode': self.episode})
			self.DBID = getDBID(meta)
			return (poster, thumb, season_poster, fanart, banner, clearart, clearlogo, discart, meta)
		except Exception:
			log_utils.error()
		try:
			def cleanLibArt(art):
				if not art: return ''
				art = unquote(art.replace('image://', ''))
				if art.endswith('/'): art = art[:-1]
				return art
			def sourcesDirMeta(metadata): # pass player minimal meta needed from lib pull
				if not metadata: return metadata
				allowed = ['mediatype', 'imdb', 'tmdb', 'tvdb', 'poster', 'season_poster', 'fanart', 'banner', 'clearart', 'clearlogo', 'discart', 'thumb', 'title', 'tvshowtitle', 'year', 'premiered', 'rating', 'plot', 'duration', 'mpaa', 'season', 'episode', 'castandrole']
				return {k: v for k, v in iter(metadata.items()) if k in allowed}
			poster, thumb, season_poster, fanart, banner, clearart, clearlogo, discart, meta = '', '', '', '', '', '', '', '', {'title': self.name}
			if self.media_type != 'movie': raise Exception()
			try:
				int(self.year)
			except (TypeError, ValueError):
				raise Exception()
			# do not add IMDBNUMBER as tmdb scraper puts their id in the key value
			meta = control.jsonrpc('{"jsonrpc": "2.0", "method": "VideoLibrary.GetMovies", "params": {"filter":{"or": [{"field": "year", "operator": "is", "value": "%s"}, {"field": "year", "operator": "is", "value": "%s"}, {"field": "year", "operator": "is", "value": "%s"}]}, "properties" : ["title", "originaltitle", "uniqueid", "year", "premiered", "genre", "studio", "country", "runtime", "rating", "votes", "mpaa", "director", "writer", "cast", "plot", "plotoutline", "tagline", "thumbnail", "art", "file"]}, "id": 1}' % (self.year, str(int(self.year) + 1), str(int(self.year) - 1)))
			meta = jsloads(meta)['result']['movies']
			try:
				meta = [i for i in meta if isinstance(i, dict) and ((i.get('uniqueid', {}).get('imdb', '') == self.imdb) or (i.get('uniqueid', {}).get('unknown', '') == self.imdb))] # scraper now using "unknown"
			except:
				if self.debuglog:
					log_utils.log('Get Meta Failed in getMeta: %s' % str(meta), level=log_utils.LOGDEBUG)
				meta = None
			if meta: meta = meta[0]
			else: raise Exception()
			if 'mediatype' not in meta: meta.update({'mediatype': 'movie'})
			if 'duration' not in meta: meta.update({'duration': meta.get('runtime')}) # Trakt scrobble resume needs this for lib playback
			if 'castandrole' not in meta: meta.update({'castandrole': [(i['name'], i['role']) for i in meta.get('cast')]})
			thumb = cleanLibArt(meta.get('art').get('thumb', ''))
			poster = cleanLibArt(meta.get('art').get('poster', '')) or self.poster
			fanart = cleanLibArt(meta.get('art').get('fanart', '')) or self.fanart
			banner = cleanLibArt(meta.get('art').get('banner', '')) # not sure this is even used by player
			clearart = cleanLibArt(meta.get('art').get('clearart', ''))
			clearlogo = cleanLibArt(meta.get('art').get('clearlogo', ''))
			discart = cleanLibArt(meta.get('art').get('discart'))
			if 'plugin' not in control.infoLabel('Container.PluginName'):
				self.DBID = meta.get('movieid')
			meta = sourcesDirMeta(meta)
			return (poster, thumb, '', fanart, banner, clearart, clearlogo, discart, meta)
		except: log_utils.error()
		try:
			if self.media_type != 'episode': raise Exception()
			try:
				int(self.year)
			except (TypeError, ValueError):
				raise Exception()
			# do not add IMDBNUMBER as tmdb scraper puts their id in the key value
			show_meta = control.jsonrpc('{"jsonrpc": "2.0", "method": "VideoLibrary.GetTVShows", "params": {"filter":{"or": [{"field": "year", "operator": "is", "value": "%s"}, {"field": "year", "operator": "is", "value": "%s"}, {"field": "year", "operator": "is", "value": "%s"}]}, "properties" : ["title", "originaltitle", "uniqueid", "mpaa", "year", "genre", "runtime", "thumbnail", "file"]}, "id": 1}' % (self.year, str(int(self.year)+1), str(int(self.year)-1)))
			show_meta = jsloads(show_meta)['result']['tvshows']
			show_meta = [i for i in show_meta if isinstance(i, dict) and ((i.get('uniqueid', {}).get('imdb', '') == self.imdb) or (i.get('uniqueid', {}).get('unknown', '') == self.imdb))] # scraper now using "unknown"
			if show_meta: show_meta = show_meta[0]
			else: raise Exception()
			tvshowid = show_meta['tvshowid']
			meta = control.jsonrpc('{"jsonrpc": "2.0", "method": "VideoLibrary.GetEpisodes", "params":{"tvshowid": %d, "filter":{"and": [{"field": "season", "operator": "is", "value": "%s"}, {"field": "episode", "operator": "is", "value": "%s"}]}, "properties": ["showtitle", "title", "season", "episode", "firstaired", "runtime", "rating", "director", "writer", "cast", "plot", "thumbnail", "art", "file"]}, "id": 1}' % (tvshowid, self.season, self.episode))
			meta = jsloads(meta)['result']['episodes']
			if meta: meta = meta[0]
			else: raise Exception()
			if 'mediatype' not in meta: meta.update({'mediatype': 'episode'})
			if 'tvshowtitle' not in meta: meta.update({'tvshowtitle': meta.get('showtitle')})
			if 'castandrole' not in meta: meta.update({'castandrole': [(i['name'], i['role']) for i in meta.get('cast')]})
			if 'genre' not in meta: meta.update({'genre': show_meta.get('genre')})
			if 'duration' not in meta: meta.update({'duration': meta.get('runtime')}) # Trakt scrobble resume needs this for lib playback but Kodi lib returns "0" for shows or episodes
			if 'mpaa' not in meta: meta.update({'mpaa': show_meta.get('mpaa')})
			if 'premiered' not in meta: meta.update({'premiered': meta.get('firstaired')})
			if 'year' not in meta: meta.update({'year': show_meta.get('year')}) # shows year not year episode aired
			thumb = cleanLibArt(meta.get('art').get('thumb', ''))
			season_poster = poster = cleanLibArt(meta.get('art').get('season.poster', '')) or self.poster
			fanart = cleanLibArt(meta.get('art').get('tvshow.fanart', '')) or self.poster
			banner = cleanLibArt(meta.get('art').get('tvshow.banner', '')) # not sure this is even used by player
			clearart = cleanLibArt(meta.get('art').get('tvshow.clearart', ''))
			clearlogo = cleanLibArt(meta.get('art').get('tvshow.clearlogo', ''))
			discart = cleanLibArt(meta.get('art').get('discart'))
			if 'plugin' not in control.infoLabel('Container.PluginName'):
				self.DBID = meta.get('episodeid')
			meta = sourcesDirMeta(meta)
			return (poster, thumb, season_poster, fanart, banner, clearart, clearlogo, discart, meta)
		except:
			log_utils.error()
			return (poster, thumb, season_poster, fanart, banner, clearart, clearlogo, discart, meta)

	def checkPlaylist(self, item):
		#just checking here for an empty playlist.
		try:
			from sys import argv
			# The request URL identifies the incoming playlist entry before Kodi
			# updates getposition(). Preserve that entry during plugin resolution.
			if self.media_type == 'episode' and self.enable_playnext:
				try:
					request_url = argv[0] + argv[2]
					self._queue_current = ''
					for index in range(control.playlist.size()):
						if control.playlist[index].getPath() == request_url:
							self._queue_current = request_url
							self._standalone_playlist = True
							playerWindow.setProperty('umbrella.queue.current', request_url)
							playerWindow.clearProperty('umbrella.standalone.next')
							return False
				except: pass
			# Kodi owns playback for a valid plugin handle. Resolve that request
			# in play_source instead of stopping it to launch another playlist.
			if int(argv[1]) >= 0:
				# Resolving a standalone episode does not necessarily put it in
				# Kodi's playlist (notably when launched from a skin widget).
				# Seed it without launching a second player or cancelling the handle.
				if self.media_type == 'episode' and self.enable_playnext and control.playlist.getposition() == -1 and control.playlist.size():
					# Replace only a detached queue we previously created. Other
					# add-ons and user playlists must retain their entries.
					owned = playerWindow.getProperty('umbrella.standalone.current')
					if owned and control.playlist[0].getPath() == owned:
						control.playlist.clear()
				if self.media_type == 'episode' and self.enable_playnext and control.playlist.size() == 0:
					playerWindow.clearProperty('umbrella.standalone.next')
					self._standalone_playlist = self.singleItemPlaylist(item)
					if self._standalone_playlist:
						playerWindow.setProperty('umbrella.standalone.current', item.getPath() or item.getVideoInfoTag().getFilenameAndPath())
						self._queue_current = item.getPath() or item.getVideoInfoTag().getFilenameAndPath()
						playerWindow.setProperty('umbrella.queue.current', self._queue_current)
				return False
			#check if no playlist is currently added.
			# Kodi can report position 0 for an empty video playlist after source
			# selection. Seed the current episode before appending the next one.
			if self.media_type == 'episode' and (control.playlist.size() == 0 or control.playlist.getposition() == -1):
				control.playlist.clear()
				if getSetting('play.mode.tv') == '0' and self.enable_playnext:
					# Source select + playnext: add directly without cancelPlayback() to avoid
					# resolve(False) on a stale handle triggering onPlayBackStopped and clearing the playlist
					try:
						episodelabel = '%sx%02d %s' % (int(self.season), int(self.episode), self.meta.get('title', ''))
						if self.meta.get('title'):
							item.setLabel(episodelabel)
						newurl = item.getPath() or item.getVideoInfoTag().getFilenameAndPath()
						if newurl:
							control.playlist.add(url=newurl, listitem=item)
							return True
					except: pass
					return False
				return self.singleItemPlaylist(item)
			else:
				return False
		except:
			return False

	def singleItemPlaylist(self, item):
		log_utils.log('singleItemPlaylist() started.', level=log_utils.LOGDEBUG)
		try:
			newurl = item.getPath() or item.getVideoInfoTag().getFilenameAndPath()
			if not newurl: return False
			episodelabel = '%sx%02d %s' % (int(self.season), int(self.episode), self.meta.get('title'))
			if self.meta.get('title'):
				item.setLabel(episodelabel)
			control.playlist.add(url=newurl, listitem=item)
			log_utils.log('singleItemPlaylist() returning true.', level=log_utils.LOGDEBUG)
			return True
		except:
			log_utils.log('singleItemPlaylist() exception: returning false', level=log_utils.LOGDEBUG)
			return False

	def getWatchedPercent(self, live=True):
		try:
			if live and self.isPlayback():
				try:
					position = self.getTime()
					if position != 0: self.current_time = position
					total_length = self.getTotalTime()
					if total_length > 0: self.media_length = max(self.media_length, total_length)
				except: pass
			current_position = self.current_time
			#log_utils.log('getWatchedPercent() current_position: %s' % current_position, level=log_utils.LOGDEBUG)
			total_length = self.media_length
			#log_utils.log('getWatchedPercent() total_length: %s' % total_length, level=log_utils.LOGDEBUG)
			watched_percent = 0
			if int(total_length) != 0:
				try:
					watched_percent = float(current_position) / float(total_length) * 100
					if watched_percent > 100: watched_percent = 100
				except: log_utils.error()
			return watched_percent
		except:
			log_utils.error()
			return 0

	def getRemainingTime(self):
		remaining_time = 0
		if self.isPlayback():
			try:
				current_position = self.getTime()
				remaining_time = int(self.media_length) - int(current_position)
			except: pass
		return remaining_time

	def _wait_for_playback_resume(self, running_path, grace_seconds=8.0):
		"""Allow brief Android/Shield sleep-wake surface suspends to resume without tearing down Next Up."""
		deadline = time.time() + float(grace_seconds)
		while time.time() < deadline:
			if control.monitor.abortRequested() or self.onPlayBackStopped_ran or self.scrobble_sent:
				return 'stopped'
			if self.isPlayingVideo():
				try: cur_path = self.getPlayingFile()
				except Exception: cur_path = ''
				if cur_path == running_path:
					return 'resumed'
				if cur_path:
					return 'skipped'
			if control.monitor.waitForAbort(0.5):
				return 'stopped'
		return 'stopped'

	def keepAlive(self):
		control.hide()
		control.sleep(200)
		pname = '%s.player.overlay' % control.addonInfo('id')
		homeWindow.clearProperty(pname)
		for i in range(0, 500):
			if self.isPlayback():
				# skip closeAll when window_monitor owns the source dialog — avoids "Window id does not exist" crash in skins with timers (e.g. Arctic Fuse 2)
				if homeWindow.getProperty('umbrella.window_keep_alive') != 'true':
					control.closeAll()
				break
			if self.onPlayBackStopped_ran:
				return
			xbmc.sleep(200)

		for _ in range(10):
			if control.monitor.abortRequested() or self.onPlayBackStopped_ran or self.scrobble_sent:
				return
			if control.monitor.waitForAbort(0.5):
				return
		playlist_skip = False
		try: running_path = self.getPlayingFile() # original video that playlist playback started with
		except: running_path = ''
		if running_path and not getattr(self, '_playback_path', None):
			self._playback_path = running_path
		_segments_for_media = (
			(self.media_type == 'episode'
				and (self.skip_intro_enabled or self.skip_recap_enabled or self.skip_credits_enabled or self.playnext_method == '3'))
			or (self.media_type == 'movie'
				and (self.skip_movie_intro_enabled or self.skip_movie_credits_enabled))
		)
		if running_path and _segments_for_media:
			self._start_skip_intro_lookup(running_path)
		if playerWindow.getProperty('umbrella.playlistStart_position'): pass
		else:
			if control.playlist.size() > 1: playerWindow.setProperty('umbrella.playlistStart_position', str(control.playlist.getposition()))

		homeWindow.setProperty('umbrella.player.keepalive_active', 'true')
		try:
			while not control.monitor.abortRequested():
				if not self.isPlayingVideo():
					if self.media_length > 0 and self.current_time >= self.media_length - 3:
						break
					state = self._wait_for_playback_resume(running_path)
					if state == 'resumed':
						log_utils.log('keepAlive resumed playback after transient suspend', level=log_utils.LOGDEBUG)
						continue
					if state == 'skipped':
						playlist_skip = True
					break
				try:
					if running_path != self.getPlayingFile(): # will not match if user hits "Next" so break from keepAlive()
						playlist_skip = True
						break

					try:
						self.current_time = self.getTime()
						_total = self.getTotalTime()
						if _total > 0: self.media_length = max(self.media_length, _total)
					except: pass
					try:
						_scrob_src = getSetting('scrobble.source')
						if (self.traktCredentials and not trakt.isReadOnly()
								and _remote_playback_enabled(_scrob_src, '1', 'trakt.markwatched')
								and not self.watched_during_playback and self.media_length > 0):
							_now = time.time()
							if _now - self._trakt_checkpoint_at >= 30:
								_pct = self.getWatchedPercent()
								if _pct >= _MIN_SCROBBLE_PERCENT:
									self._trakt_checkpoint_at = _now
									from resources.lib.database import trakt_queue as _tq
									_tq.save_playback_checkpoint(
										self.media_type, imdb=self.imdb, tmdb=self.tmdb, tvdb=self.tvdb,
										season=self.season, episode=self.episode, title=self.title,
										current_time=self.current_time, media_length=self.media_length,
										percent=_pct, markwatched_percentage=self.markwatched_percentage
									)
					except Exception:
						pass
					self._maybe_show_skip_intro(running_path)
					self._maybe_show_skip_recap(running_path)
					self._maybe_show_skip_credits(running_path)
					try:

						scrobble_source = getSetting('scrobble.source')
						if self.scrobCredentials and _remote_playback_enabled(scrobble_source, '6', 'scrob.markwatched'):
							if self.current_time - self._scrob_heartbeat_at >= 30:
								self._scrob_heartbeat_at = self.current_time
								heartbeat_percent = round((self.current_time / self.media_length) * 100, 2) if self.media_length else 0
								if heartbeat_percent >= _MIN_SCROBBLE_PERCENT: Thread(target=scrob.scrobbleProgress, kwargs={
									'media_type': self.media_type, 'imdb': self.imdb, 'tmdb': self.tmdb, 'tvdb': self.tvdb,
									'season': self.season, 'episode': self.episode, 'watched_percent': heartbeat_percent,
									'current_time': self.current_time, 'total_time': self.media_length}).start()
						if self.punchplayCredentials and _remote_playback_enabled(scrobble_source, '7', 'punchplay.markwatched'):
							if self.current_time - self._punchplay_heartbeat_at >= 30:
								self._punchplay_heartbeat_at = self.current_time
								heartbeat_percent = round((self.current_time / self.media_length) * 100, 2) if self.media_length else 0
								if heartbeat_percent >= _MIN_SCROBBLE_PERCENT: Thread(target=punchplay.scrobbleProgress, kwargs={
									'media_type': self.media_type, 'imdb': self.imdb, 'tmdb': self.tmdb, 'tvdb': self.tvdb,
									'season': self.season, 'episode': self.episode, 'watched_percent': heartbeat_percent,
									'current_time': self.current_time, 'total_time': self.media_length}).start()
					except: pass
					watcher = (self.getWatchedPercent() >= int(self.markwatched_percentage))
					property = homeWindow.getProperty(pname)

					if self.media_type == 'movie':
						try:
							if watcher and property != '5':
								homeWindow.setProperty(pname, '5')
								if self.debuglog:
									log_utils.log('Sending Movie to be marked as watched. IMDB: %s Title: %s Watch Percentage Used: %s Current Percentage: %s' % (self.imdb, self.title, self.markwatched_percentage, self.getWatchedPercent()), level=log_utils.LOGDEBUG)
								self._close_mdblist_session()
								playcount.markMovieDuringPlayback(self.imdb, '5')
								self.watched_during_playback = True
								try:
									from resources.lib.database import trakt_queue as _tq
									_tq.clear_playback_checkpoint()
								except Exception: pass
						except: pass
						xbmc.sleep(2000)
					elif self.media_type == 'episode':
						try:
							if watcher and property != '5':
								homeWindow.setProperty(pname, '5')
								if self.debuglog:
									log_utils.log('Sending Episode to be marked as watched. IMDB: %s TVDB: %s Season: %s Episode: %s Title: %s Watch Percentage Used: %s Current Percentage: %s' % (self.imdb, self.tvdb, self.season, self.episode, self.title, self.markwatched_percentage, self.getWatchedPercent()), level=log_utils.LOGDEBUG)
								self.watched_update_thread = Thread(target=self._mark_episode_watched)
								self.watched_update_thread.start()
								self.watched_during_playback = True
								try:
									from resources.lib.database import trakt_queue as _tq
									_tq.clear_playback_checkpoint()
								except Exception: pass
							if self.enable_playnext and not self.play_next_triggered:
								playlist_size = int(control.playlist.size())
								if _next_playlist_index() is not None:
									if self.preScrape_triggered == False:
										xbmc.executebuiltin('RunPlugin(plugin://plugin.video.umbrella/?action=play_preScrapeNext)')
										self.preScrape_triggered = True
									remaining_time = self.getRemainingTime()
									if self.playnext_method== '0':
										if remaining_time < (self.playnext_time + 1) and remaining_time > 0:
											if self.debuglog:
												log_utils.log('Playnext triggered by method time. IMDB: %s Title: %s Time Used: %s Remaining Time: %s' % (self.imdb, self.title, self.playnext_time, remaining_time), level=log_utils.LOGDEBUG)
											playerWindow.clearProperty('umbrella.playnext.trigger')
											xbmc.executebuiltin('RunPlugin(plugin://plugin.video.umbrella/?action=play_nextWindowXML)')
											self.play_next_triggered = True
									elif self.playnext_method== '1':
										if self.getWatchedPercent() >= int(self.playnext_percentage) and remaining_time >= 0:
											if self.debuglog:
												log_utils.log('Playnext triggered by method percentage. IMDB: %s Title: %s Percentage Used: %s Current Percentage: %s' % (self.imdb, self.title, self.playnext_percentage, self.getWatchedPercent()), level=log_utils.LOGDEBUG)
											playerWindow.clearProperty('umbrella.playnext.trigger')
											xbmc.executebuiltin('RunPlugin(plugin://plugin.video.umbrella/?action=play_nextWindowXML)')
											self.play_next_triggered = True
									elif self.playnext_method == '2':
										playerWindow.clearProperty('umbrella.playnext.trigger')
										self._evaluate_playnext_subtitles(
											remaining_time,
											backup_method=getSetting('playnext.sub.backupmethod') or '0',
											backup_seconds=int(getSetting('playnext.sub.seconds') or 60),
											backup_percent=int(getSetting('playnext.sub.percent') or 80),
											source_label='subtitle',
										)
									elif self.playnext_method == '3':
										if self._evaluate_playnext_online_credits(remaining_time):
											pass
										elif self.segment_lookup_complete and self.segment_credits is None and remaining_time > 0:
											secondary = getSetting('playnext.segment.secondary') or '0'
											fallback_seconds = int(getSetting('playnext.segment.fallback') or 60)
											fallback_percent = int(getSetting('playnext.segment.fallback.percent') or 90)
											if secondary == '0':
												playerWindow.clearProperty('umbrella.playnext.trigger')
												final_method = getSetting('playnext.segment.final.method') or '0'
												self._evaluate_playnext_subtitles(
													remaining_time,
													backup_method=final_method,
													backup_seconds=fallback_seconds,
													backup_percent=fallback_percent,
													source_label='online-credits->subtitle',
												)
											elif secondary == '1':
												if remaining_time <= fallback_seconds:
													if self.debuglog:
														log_utils.log('Playnext triggered by online credits fallback seconds (fallback=%s, remaining=%s)' % (fallback_seconds, remaining_time), level=log_utils.LOGDEBUG)
													playerWindow.clearProperty('umbrella.playnext.trigger')
													xbmc.executebuiltin('RunPlugin(plugin://plugin.video.umbrella/?action=play_nextWindowXML)')
													self.play_next_triggered = True
											elif secondary == '2':
												if self.getWatchedPercent() >= fallback_percent:
													if self.debuglog:
														log_utils.log('Playnext triggered by online credits fallback percentage (percent=%s, current=%s)' % (fallback_percent, self.getWatchedPercent()), level=log_utils.LOGDEBUG)
													playerWindow.clearProperty('umbrella.playnext.trigger')
													xbmc.executebuiltin('RunPlugin(plugin://plugin.video.umbrella/?action=play_nextWindowXML)')
													self.play_next_triggered = True
									else:
										if self.debuglog:
											log_utils.log('No match found for playnext method.', level=log_utils.LOGDEBUG)
						except: log_utils.error()
						xbmc.sleep(1000)

				except:
					log_utils.error()
					xbmc.sleep(1000)
			homeWindow.clearProperty(pname)
			if playlist_skip:
				if not self.scrobble_sent:
					self._sendFinishedItemState()
			else:
				if not self.scrobble_sent:
					self.playbackStopped_triggered = True
					self.onPlayBackStopped()
		finally:
			try: homeWindow.clearProperty('umbrella.player.keepalive_active')
			except Exception: pass

	def _evaluate_playnext_online_credits(self, remaining_time):
		at_credits = self.segment_credits is not None and self.current_time >= self.segment_credits
		if not (at_credits and remaining_time > 0):
			return False
		segments = getattr(self, 'segment_credits_segments', [])
		has_later_credits = any(s is not None and s > self.current_time for s, _ in segments)
		if has_later_credits:
			return True
		credit_start, credit_end = self.segment_credits, None
		for seg_start, seg_end in segments:
			if seg_start is not None and self.current_time >= seg_start:
				credit_start, credit_end = seg_start, seg_end
		credit_target, credit_action, _ = _resolve_credit_skip(
			credit_start, credit_end, self.segment_post_credits, self.media_length
		)
		if credit_action == 'credits':
			playerWindow.setProperty('umbrella.playnext.trigger', 'online_credits')
			xbmc.executebuiltin('RunPlugin(plugin://plugin.video.umbrella/?action=play_nextWindowXML)')
			self.play_next_triggered = True
			if self.debuglog:
				log_utils.log('Playnext triggered by online credits timestamp (credits=%s)' % (self.segment_credits,), level=log_utils.LOGDEBUG)
		elif (
			self.current_time >= credit_target
			and remaining_time <= max(int(getattr(self, 'playnext_time', 60) or 60), 15)
			and playerWindow.getProperty('umbrella.skipintro.dialog') != 'true'
		):
			playerWindow.clearProperty('umbrella.playnext.trigger')
			xbmc.executebuiltin('RunPlugin(plugin://plugin.video.umbrella/?action=play_nextWindowXML)')
			self.play_next_triggered = True
			if self.debuglog:
				log_utils.log('Playnext triggered after post-credits target (credits=%s, target=%s)' % (self.segment_credits, credit_target), level=log_utils.LOGDEBUG)
		return True

	def _evaluate_playnext_subtitles(self, remaining_time, backup_method='0', backup_seconds=60, backup_percent=80, source_label='subtitle'):
		_now_sub = time.time()
		_cur_gen = getattr(self, '_playback_generation', 0)
		if not self._sub_playback_start:
			self._sub_playback_start = _now_sub
		_async_res = getattr(self, '_sub_async_result', None)
		if _async_res is not None:
			self._sub_async_result = None
			if _async_res[0] == 'download' and _async_res[1] == _cur_gen:
				_sub_res, _av_flag = _async_res[2], _async_res[3]
				if _sub_res == 'pending' and not _av_flag and (_now_sub - self._sub_playback_start) < 60.0:
					self.subtitletime = 'pending'
				elif _sub_res in (None, 'pending'):
					self.subtitletime = 'default'
				else:
					self.subtitletime = _sub_res
			elif _async_res[0] == 'ext' and _async_res[1] == _cur_gen:
				_ext_time, _sub_key, _sub_parsed = _async_res[2], _async_res[3], _async_res[4]
				self._sub_last_key = _sub_key
				self._sub_last_parsed = _sub_parsed
				if _ext_time is not None:
					self.subtitletime = _ext_time
		if not getattr(self, '_sub_lookup_inflight', False):
			if self.subtitletime in (None, 'pending'):
				_av_just_finished = bool(self.av_started_ran and not self._sub_av_ready_checked)
				if self.subtitletime is None or _av_just_finished or (_now_sub - self._sub_last_checked) >= 5.0:
					self._sub_last_checked = _now_sub
					if self.av_started_ran:
						self._sub_av_ready_checked = True
					if self.subtitletime is None:
						self.subtitletime = 'pending'
					self._sub_lookup_inflight = True
					_title, _year, _imdb = self.title, self.year, self.imdb
					_season, _episode, _media_len = self.season, self.episode, self.media_length
					_premiered = self.meta.get('premiered') or self.meta.get('firstaired')
					_pb_start, _av_flag = self._sub_playback_start, self.av_started_ran
					def _fetch_sub_playnext():
						try:
							_res = Subtitles().downloadForPlayNext(
								_title, _year, _imdb, _season, _episode, _media_len,
								premiered=_premiered, playback_start_time=_pb_start, av_started_ran=_av_flag
							)
							if getattr(self, '_playback_generation', 0) == _cur_gen:
								self._sub_async_result = ('download', _cur_gen, _res, _av_flag)
						except Exception:
							log_utils.error()
							if getattr(self, '_playback_generation', 0) == _cur_gen:
								self._sub_async_result = ('download', _cur_gen, 'default', _av_flag)
						finally:
							self._sub_lookup_inflight = False
					Thread(target=_fetch_sub_playnext, daemon=True).start()
			elif (_now_sub - self._sub_last_checked) >= 10.0:
				self._sub_last_checked = _now_sub
				self._sub_lookup_inflight = True
				_media_len, _pb_start = self.media_length, self._sub_playback_start
				_prev_key, _prev_parsed = self._sub_last_key, self._sub_last_parsed
				def _check_ext_srt():
					try:
						_ext_time, _sub_key, _sub_parsed = Subtitles().checkMidPlaybackExternalSrt(
							_media_len, _pb_start, _prev_key, _prev_parsed
						)
						if getattr(self, '_playback_generation', 0) == _cur_gen:
							self._sub_async_result = ('ext', _cur_gen, _ext_time, _sub_key, _sub_parsed)
					except Exception:
						log_utils.error()
					finally:
						self._sub_lookup_inflight = False
				Thread(target=_check_ext_srt, daemon=True).start()
		if str(self.subtitletime) in ('default', 'pending'):
			if backup_method == '0': # subtitle failed, use seconds as fallback
				if remaining_time < (backup_seconds + 1) and remaining_time > 0:
					if self.debuglog:
						log_utils.log('Playnext triggered by method %s backup. IMDB: %s Title: %s Time Used: %s Current Time: %s' % (source_label, self.imdb, self.title, backup_seconds, remaining_time), level=log_utils.LOGDEBUG)
					xbmc.executebuiltin('RunPlugin(plugin://plugin.video.umbrella/?action=play_nextWindowXML)')
					self.play_next_triggered = True
			elif backup_method == '1': # subtitle failed, use percentage as fallback
				if self.getWatchedPercent() >= int(backup_percent) and remaining_time > 0:
					if self.debuglog:
						log_utils.log('Playnext triggered by method %s backup. IMDB: %s Title: %s Percent Used: %s Current Percent: %s' % (source_label, self.imdb, self.title, backup_percent, self.getWatchedPercent()), level=log_utils.LOGDEBUG)
					xbmc.executebuiltin('RunPlugin(plugin://plugin.video.umbrella/?action=play_nextWindowXML)')
					self.play_next_triggered = True
		elif self.subtitletime is not None and str(self.subtitletime) != 'default':
			if int(self.subtitletime) < 0:
				# negative time for subtitles
				self.subtitletime = backup_seconds
			if int(self.subtitletime) > 600:
				# subtitle time is greater than 10 minutes we need to use the default now.
				log_utils.log('Playnext triggered by method %s but the time is over 10 minutes. IMDB: %s Title: %s Time Attempting to Use Was: %s Changed to: %s Current Time: %s' % (source_label, self.imdb, self.title, self.subtitletime, backup_seconds, remaining_time), level=log_utils.LOGDEBUG)
				self.subtitletime = backup_seconds
			if (remaining_time < (int(self.subtitletime) + 1) or remaining_time < int(self.playnext_min or 20)) and remaining_time > 0:
				if self.debuglog:
					log_utils.log('Playnext triggered by method %s. IMDB: %s Title: %s Subtitle Time Used: %s Current Time: %s' % (source_label, self.imdb, self.title, self.subtitletime, remaining_time), level=log_utils.LOGDEBUG)
				xbmc.executebuiltin('RunPlugin(plugin://plugin.video.umbrella/?action=play_nextWindowXML)')
				self.play_next_triggered = True
		else:
			log_utils.error()

	def _start_skip_intro_lookup(self, running_path):
		if self.skip_intro_lookup_started: return
		self.skip_intro_lookup_started = True
		gen = getattr(self, '_playback_generation', 0)
		def lookup():
			try:
				from resources.lib.indexers.segments import SegmentScraper
				scraper = SegmentScraper(
					self.imdb, self.tmdb,
					season=None if self.media_type == 'movie' else self.season,
					episode=None if self.media_type == 'movie' else self.episode,
					media_type=self.media_type or 'episode',
				)
				result = scraper.run_detailed()
				intro = result.get('intro')
				recaps = result.get('recaps') or []
				credits = result.get('credits')
				credits_segments = result.get('credits_segments') or []
				post_credits = result.get('post_credits')
				if getattr(self, '_playback_generation', 0) == gen and self.isPlayingVideo() and self.getPlayingFile() == running_path:
					intro_enabled = self.skip_movie_intro_enabled if self.media_type == 'movie' else self.skip_intro_enabled
					if intro_enabled: self.skip_intro = intro
					if self.media_type != 'movie' and self.skip_recap_enabled: self.skip_recaps = recaps
					self.segment_credits = credits
					self.segment_credits_segments = credits_segments
					self.segment_post_credits = post_credits
					if self.debuglog:
						log_utils.log('Playback segments (%s): intro=%s recaps=%s credits=%s credits_segments=%s post_credits=%s' % (
							self.media_type, intro, recaps, credits, credits_segments, post_credits), level=log_utils.LOGDEBUG)
			except Exception:
				log_utils.error()
			finally:
				if getattr(self, '_playback_generation', 0) == gen and self.isPlayingVideo() and self.getPlayingFile() == running_path:
					self.segment_lookup_complete = True
		thread = Thread(target=lookup)
		thread.daemon = True
		thread.start()

	def _maybe_show_skip_intro(self, running_path):
		if self.skip_intro_prompted or not self.skip_intro: return
		is_movie = self.media_type == 'movie'
		if is_movie and not self.skip_movie_intro_enabled: return
		if not is_movie and not self.skip_intro_enabled: return
		intro_start, intro_end = self.skip_intro
		if self.current_time > intro_end:
			self.skip_intro_prompted = True
			return
		if self.current_time < intro_start: return
		automatic = self.skip_movie_intro_auto if is_movie else self.skip_intro_auto
		if self._skip_segment(running_path, intro_start, intro_end, 40813, automatic):
			self.skip_intro_prompted = True

	def _maybe_show_skip_recap(self, running_path):
		if self.media_type == 'movie' or not self.skip_recaps: return
		for index, recap in enumerate(self.skip_recaps):
			if index in self.skip_recaps_prompted: continue
			recap_start, recap_end = recap
			if self.current_time > recap_end:
				self.skip_recaps_prompted.add(index)
				continue
			if self.current_time < recap_start: return
			if self._skip_segment(running_path, recap_start, recap_end, 40820, self.skip_recap_auto):
				self.skip_recaps_prompted.add(index)
			return

	def _maybe_show_skip_credits(self, running_path):
		if not self.segment_credits_segments: return
		is_movie = self.media_type == 'movie'
		if is_movie and not self.skip_movie_credits_enabled: return
		if not is_movie and not self.skip_credits_enabled: return
		automatic = self.skip_movie_credits_auto if is_movie else self.skip_credits_auto
		for index, segment in enumerate(self.segment_credits_segments):
			if index in self.skip_credits_prompted: continue
			credit_start, credit_end = segment
			target, action, label_id = _resolve_credit_skip(
				credit_start, credit_end, self.segment_post_credits, self.media_length,
				end_margin=25.0 if is_movie else 20.0,
			)
			if self.current_time >= target:
				self.skip_credits_prompted.add(index)
				continue
			if self.current_time < credit_start: return
			if not is_movie and action == 'credits':
				if self.play_next_triggered or (self.enable_playnext and _next_playlist_index() is not None):
					self.skip_credits_prompted.add(index)
					continue
			stop_on_skip = (action == 'credits')
			if self._skip_segment(running_path, credit_start, target, label_id, automatic, stop_on_skip=stop_on_skip):
				self.skip_credits_prompted.add(index)
			return

	def _skip_segment(self, running_path, segment_start, segment_end, label_id, automatic, stop_on_skip=False):
		if not automatic:
			return self._show_skip_segment(running_path, segment_end, label_id, stop_on_skip=stop_on_skip)
		try:
			if not self.isPlayingVideo() or self.getPlayingFile() != running_path: return False
			current = self.getTime()
			if current >= segment_end and not stop_on_skip: return True
			if current < segment_start: return False
			if stop_on_skip:
				finish_credits_skip(running_path)
			else:
				self._programmatic_seek_until = time.monotonic() + 3.0
				self.seekTime(segment_end)
				self.current_time = segment_end
			return True
		except Exception:
			log_utils.error()
			return False

	def _show_skip_segment(self, running_path, segment_end, label_id, stop_on_skip=False):
		if playerWindow.getProperty('umbrella.skipintro.dialog') == 'true': return False
		playerWindow.setProperty('umbrella.skipintro.dialog', 'true')
		def show_dialog():
			try:
				from resources.lib.windows.skip_intro import SkipSegmentXML
				skip_window = 'skip_intro.xml'
				if self.playnext_theme == '1': skip_window = 'skip_intro_ah.xml'
				elif self.playnext_theme == '2': skip_window = 'skip_intro_aura.xml'
				elif self.playnext_theme == '3': skip_window = 'skip_intro_ah_compact.xml'
				window = SkipSegmentXML(skip_window, control.addonPath(control.addonId()),
						playing_file=running_path, segment_end=segment_end, label_id=label_id, stop_on_skip=stop_on_skip)
				window.doModal()
				del window
			except Exception:
				log_utils.error()
			finally:
				playerWindow.clearProperty('umbrella.skipintro.dialog')
		thread = Thread(target=show_dialog)
		thread.daemon = True
		thread.start()
		return True
			
	def isPlayingFile(self):
		if self._running_path is None or self._running_path.startswith("plugin://"):
			return False

	def isPlayback(self):
		# Kodi often starts playback where isPlaying() is true and isPlayingVideo() is false, since the video loading is still in progress, whereas the play is already started.
		try:
			playing = self.isPlaying()
		except:
			playing = False
		try:
			playingvideo = self.isPlayingVideo()
		except:
			playingvideo = False
		if not playing or not playingvideo:
			return False
		try:
			playTime = self.getTime() >= 0
		except:
			playTime = False
		#log_utils.log('isPlayBack Call isPlaying: %s isPlayingVideo: %s self.getTime: %s' % (playing, playingvideo, playTime))
		return playing and playingvideo and playTime

	def libForPlayback(self):
		if not self.DBID: return
		try:
			if self.media_type == 'movie':
				rpc = '{"jsonrpc": "2.0", "method": "VideoLibrary.SetMovieDetails", "params": {"movieid": %s, "playcount": 1 }, "id": 1 }' % str(self.DBID)
			elif self.media_type == 'episode':
				rpc = '{"jsonrpc": "2.0", "method": "VideoLibrary.SetEpisodeDetails", "params": {"episodeid": %s, "playcount": 1 }, "id": 1 }' % str(self.DBID)
			control.jsonrpc(rpc)
		except: log_utils.error()

### Kodi player callback methods ###
	def onAVStarted(self): 
		# Each resolved playlist item has its own Player. Kodi can deliver the
		# next item's callbacks to the previous instance while it is finishing.
		if self.av_started_ran or self.media_type is None: return
		prev_path = getattr(self, '_playback_path', None)
		try: self._playback_path = self.getPlayingFile()
		except: pass
		is_transition = bool(prev_path and prev_path != self._playback_path)
		was_auto = playerWindow.getProperty('umbrella.playnext.transition') == 'true'
		playerWindow.clearProperty('umbrella.playnext.transition')
		playerWindow.clearProperty('umbrella.playnext.trigger')
		if not was_auto or not playerWindow.getProperty('umbrella.binge.start_ts'):
			_reset_binge_streak()
		if is_transition:
			self._playback_generation = getattr(self, '_playback_generation', 0) + 1
		# Clear stale credits_skipped_path if a fresh playback of that same path begins
		skipped_path = playerWindow.getProperty('umbrella.credits_skipped_path')
		if skipped_path and skipped_path == getattr(self, '_playback_path', None):
			playerWindow.clearProperty('umbrella.credits_skipped_path')
		self.watched_during_playback = False
		self.watched_update_thread = None
		self.scrobble_sent = False
		self.scrobble_sent = False
		self.onPlayBackStopped_ran = False
		# Initialize tracking for this resolved item only.
		self.av_started_ran = False
		self.playback_resumed = False
		self._scrob_heartbeat_at = 0
		self._punchplay_heartbeat_at = 0
		self.play_next_triggered = False
		if is_transition:
			self.preScrape_triggered = False
		self.subtitletime = None
		self._sub_playback_start = time.time()
		self._sub_last_checked = 0.0
		self._sub_last_key = None
		self._sub_last_parsed = None
		self._sub_av_ready_checked = False
		self._sub_lookup_inflight = False
		self._sub_async_result = None
		# Segment data belongs to the episode that just started. Player instances
		# survive playlist transitions, so retaining these values can make a prior
		# episode's failed lookup force the fallback on every following episode.
		if is_transition:
			self.skip_intro = None
			self.skip_recaps = []
			self.segment_credits = None
			self.segment_credits_segments = []
			self.segment_post_credits = None
			self.segment_lookup_complete = False
			self.skip_intro_prompted = False
			self.skip_recaps_prompted = set()
			self.skip_credits_prompted = set()
			self.skip_intro_lookup_started = False
		#control.sleep(200)
		homeWindow.clearProperty('umbrella.window_keep_alive')
		for i in range(0, 500):
			if self.onPlayBackStopped_ran or self.scrobble_sent: return
			if self.isPlayback():
				#control.closeAll() #i cannot remember what this was for.
				break
			else: control.sleep(200)
		if self.offset != '0' and self.playback_resumed is False:
			control.sleep(200)
			_resume_source = getSetting('scrobble.source')
			if self.traktCredentials and _resume_source == '1': # re-adjust the resume point since dialog is based on meta runtime vs. getTotalTime() and inaccurate
				try:
					total_time = self.getTotalTime()
					# Keep the resume point accepted before playback; startup sync or
					# another callback may have cleared the cached bookmark since then.
					progress = self.trakt_resume_percent
					if progress is None:
						progress = float(fetch_bookmarks(self.imdb, self.tmdb, self.tvdb, self.season, self.episode))
					self.offset = (progress / 100) * total_time
				except: pass
			elif self.simklCredentials and _resume_source == '2':
				try:
					total_time = self.getTotalTime()
					progress = float(simklsync.fetch_bookmarks(self.imdb, self.tmdb, self.tvdb, self.season, self.episode))
					self.offset = (progress / 100) * total_time
				except: pass
			elif self.mdblistCredentials and _resume_source == '3':
				try:
					from resources.lib.database import mdbsync
					total_time = self.getTotalTime()
					progress = self.mdblist_resume_percent
					if progress is None:
						progress = float(mdbsync.fetch_bookmarks(self.imdb, self.tmdb, self.tvdb, self.season, self.episode))
					self.offset = (progress / 100) * total_time
				except: pass
			elif self.customCredentials and _resume_source == '4':
				try:
					from resources.lib.database import customtraktsync
					total_time = self.getTotalTime()
					progress = float(customtraktsync.fetch_bookmarks(self.imdb, self.tmdb, self.tvdb, self.season, self.episode))
					self.offset = (progress / 100) * total_time
				except: pass
			elif self.floppyCredentials and _resume_source == '5':
				try:
					from resources.lib.database import floppysync
					total_time = self.getTotalTime()
					progress = float(floppysync.fetch_bookmarks(self.imdb, self.tmdb, self.tvdb, self.season, self.episode))
					self.offset = (progress / 100) * total_time
				except: pass
			elif self.scrobCredentials and _resume_source == '6':
				try:
					from resources.lib.database import scrobsync
					total_time = self.getTotalTime()
					progress = float(scrobsync.fetch_bookmarks(self.imdb, self.tmdb, self.tvdb, self.season, self.episode))
					self.offset = (progress / 100) * total_time
				except: pass
			elif self.punchplayCredentials and _resume_source == '7':
				try:
					from resources.lib.database import punchplaysync
					total_time = self.getTotalTime()
					resume_item = punchplay.get_resume_item(self.tmdb, self.season, self.episode)
					if resume_item: self.offset = resume_item['position_seconds']
				except: pass
			self.playback_resumed = self._seek_resume()
		if getSetting('subtitles') == 'true':
			_sub_gen = getattr(self, '_playback_generation', 0)
			_sub_args = (self.title, self.year, self.imdb, self.season, self.episode)
			_sub_premiered = self.meta.get('premiered') or self.meta.get('firstaired')
			def _run_sub_get():
				try:
					if getattr(self, '_playback_generation', 0) != _sub_gen or self.onPlayBackStopped_ran or self.scrobble_sent:
						return
					Subtitles().get(*_sub_args, premiered=_sub_premiered)
				except Exception:
					log_utils.error()
			Thread(target=_run_sub_get, daemon=True).start()
		if self.onPlayBackStopped_ran or self.scrobble_sent or not self.isPlayingVideo(): return
		try:
			self.current_time = self.getTime()
			self.media_length = self.getTotalTime()
		except: pass
		if not self.av_started_ran:
			self.av_started_ran = True
			scrobble_source = getSetting('scrobble.source')
			_total_time = self.media_length
			try:
				_live_total = self.getTotalTime()
				if _live_total > 0: _total_time = _live_total
			except Exception: pass
			try: _start_percent = round((float(self.offset) / _total_time) * 100, 2) if self.playback_resumed and _total_time > 0 else 0
			except: _start_percent = 0
			_gen = getattr(self, '_playback_generation', 0)
			_trakt_creds = self.traktCredentials
			_simkl_creds = self.simklCredentials
			_mdblist_creds = self.mdblistCredentials
			_custom_creds = self.customCredentials
			_floppy_creds = self.floppyCredentials
			_scrob_creds = self.scrobCredentials
			_punchplay_creds = self.punchplayCredentials
			_do_custom_rewatch = bool(self.custom_rewatch and _custom_creds and self.media_type == 'episode' and _remote_playback_enabled(scrobble_source, '4', 'custom.markwatched'))
			_has_scrobble = _do_custom_rewatch or (
				(_trakt_creds and _remote_playback_enabled(scrobble_source, '1', 'trakt.markwatched'))
				or (_simkl_creds and _remote_playback_enabled(scrobble_source, '2', 'simkl.markwatched'))
				or (_mdblist_creds and _remote_playback_enabled(scrobble_source, '3', 'mdblist.markwatched'))
				or (_custom_creds and _remote_playback_enabled(scrobble_source, '4', 'custom.markwatched'))
				or (_floppy_creds and _remote_playback_enabled(scrobble_source, '5', 'floppy.markwatched'))
				or (_scrob_creds and _remote_playback_enabled(scrobble_source, '6', 'scrob.markwatched'))
				or (_punchplay_creds and _remote_playback_enabled(scrobble_source, '7', 'punchplay.markwatched'))
			)
			if not _has_scrobble:
				log_utils.log('onAVStarted callback', level=log_utils.LOGDEBUG)
				return
			if _do_custom_rewatch:
				self.custom_rewatch = False
			_ctx = {
				'media_type': self.media_type, 'title': getattr(self, 'title', ''), 'tvshowtitle': getattr(self, 'title', ''),
				'year': getattr(self, 'year', ''), 'imdb': getattr(self, 'imdb', ''), 'tmdb': getattr(self, 'tmdb', ''), 'tvdb': getattr(self, 'tvdb', ''),
				'season': getattr(self, 'season', ''), 'episode': getattr(self, 'episode', ''), 'watched_percent': _start_percent,
				'current_time': (self.offset if self.playback_resumed else 0),
				'total_time': _total_time, 'resumed': self.playback_resumed,
			}
			def _run_av_scrobbles():
				try:
					if getattr(self, '_playback_generation', 0) != _gen or self.onPlayBackStopped_ran or self.scrobble_sent:
						return
					if _do_custom_rewatch:
						# A deliberate replay starts a new watch cycle. Remove completed history now;
						# crossing the normal watched threshold will add it again during playback.
						customtrakt.markEpisodeAsNotWatched(_ctx['imdb'], _ctx['tvdb'], _ctx['season'], _ctx['episode'])
					if _trakt_creds and not trakt.isReadOnly() and _remote_playback_enabled(scrobble_source, '1', 'trakt.markwatched'):
						if getattr(self, '_playback_generation', 0) != _gen or self.onPlayBackStopped_ran or self.scrobble_sent: return
						trakt.scrobbleReset(imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], refresh=False)
						trakt.scrobbleStart(media_type=_ctx['media_type'], title=_ctx['title'], tvshowtitle=_ctx['tvshowtitle'], year=_ctx['year'], imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], watched_percent=_ctx['watched_percent'])
					if _simkl_creds and _remote_playback_enabled(scrobble_source, '2', 'simkl.markwatched'):
						if getattr(self, '_playback_generation', 0) != _gen or self.onPlayBackStopped_ran or self.scrobble_sent: return
						simkl.scrobbleReset(imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], refresh=False)
						simkl.scrobbleStart(media_type=_ctx['media_type'], title=_ctx['title'], tvshowtitle=_ctx['tvshowtitle'], year=_ctx['year'], imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], watched_percent=_ctx['watched_percent'])
					if _mdblist_creds and _remote_playback_enabled(scrobble_source, '3', 'mdblist.markwatched'):
						if getattr(self, '_playback_generation', 0) != _gen or self.onPlayBackStopped_ran or self.scrobble_sent: return
						mdblist.scrobbleStart(media_type=_ctx['media_type'], title=_ctx['title'], tvshowtitle=_ctx['tvshowtitle'], year=_ctx['year'], imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], watched_percent=_ctx['watched_percent'])
					if _custom_creds and _remote_playback_enabled(scrobble_source, '4', 'custom.markwatched'):
						if getattr(self, '_playback_generation', 0) != _gen or self.onPlayBackStopped_ran or self.scrobble_sent: return
						customtrakt.scrobbleReset(imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], refresh=False)
						customtrakt.scrobbleStart(media_type=_ctx['media_type'], title=_ctx['title'], tvshowtitle=_ctx['tvshowtitle'], year=_ctx['year'], imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], watched_percent=_ctx['watched_percent'])
					if _floppy_creds and not floppy.isReadOnly() and _remote_playback_enabled(scrobble_source, '5', 'floppy.markwatched'):
						if getattr(self, '_playback_generation', 0) != _gen or self.onPlayBackStopped_ran or self.scrobble_sent: return
						floppy.scrobbleReset(imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], refresh=False, remote=False)
						floppy.scrobbleStart(media_type=_ctx['media_type'], title=_ctx['title'], tvshowtitle=_ctx['tvshowtitle'], year=_ctx['year'], imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], watched_percent=_ctx['watched_percent'], current_time=_ctx['current_time'], total_time=_ctx['total_time'])
					if _scrob_creds and _remote_playback_enabled(scrobble_source, '6', 'scrob.markwatched'):
						if getattr(self, '_playback_generation', 0) != _gen or self.onPlayBackStopped_ran or self.scrobble_sent: return
						scrob.scrobbleReset(imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], refresh=False, remote=False)
						scrob.scrobbleStart(media_type=_ctx['media_type'], title=_ctx['title'], tvshowtitle=_ctx['tvshowtitle'], year=_ctx['year'], imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], watched_percent=_ctx['watched_percent'], current_time=_ctx['current_time'], total_time=_ctx['total_time'], resumed=_ctx['resumed'])
					if _punchplay_creds and _remote_playback_enabled(scrobble_source, '7', 'punchplay.markwatched'):
						if getattr(self, '_playback_generation', 0) != _gen or self.onPlayBackStopped_ran or self.scrobble_sent: return
						punchplay.scrobbleStart(media_type=_ctx['media_type'], title=_ctx['title'], tvshowtitle=_ctx['tvshowtitle'], year=_ctx['year'], imdb=_ctx['imdb'], tmdb=_ctx['tmdb'], tvdb=_ctx['tvdb'], season=_ctx['season'], episode=_ctx['episode'], watched_percent=_ctx['watched_percent'], current_time=_ctx['current_time'], total_time=_ctx['total_time'])
				except Exception:
					log_utils.error()
			Thread(target=_run_av_scrobbles, daemon=True).start()
		log_utils.log('onAVStarted callback', level=log_utils.LOGDEBUG)

	def onPlayBackStarted(self):
		control.hide() #this is new.

	def onPlayBackSeek(self, time_ms, seekOffset):
		seekOffset /= 1000
		if time.monotonic() >= getattr(self, '_programmatic_seek_until', 0.0):
			_reset_binge_streak()

	def onPlayBackSeekChapter(self, chapter):
		log_utils.log('onPlayBackSeekChapter callback', level=log_utils.LOGDEBUG)
		_reset_binge_streak()

	def onQueueNextItem(self):
		log_utils.log('onQueueNextItem callback', level=log_utils.LOGDEBUG)

	def _sendFinishedItemState(self, completed=False):
		skipped_path = playerWindow.getProperty('umbrella.credits_skipped_path')
		if skipped_path and skipped_path == getattr(self, '_playback_path', None):
			playerWindow.clearProperty('umbrella.credits_skipped_path')
			if self.media_length > 0:
				self.current_time = self.media_length
		Bookmarks().reset(self.current_time, self.media_length, self.name, self.year)
		self.scrobble_sent = True
		try:
			from resources.lib.database import trakt_queue as _tq
			_tq.clear_playback_checkpoint()
		except Exception:
			pass
		_scrobble_source = getSetting('scrobble.source')
		if self.traktCredentials and not trakt.isReadOnly() and _remote_playback_enabled(_scrobble_source, '1', 'trakt.markwatched'):
			Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, already_watched=self.watched_during_playback)
		if self.simklCredentials and _remote_playback_enabled(_scrobble_source, '2', 'simkl.markwatched'):
			Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='simkl', title=self.title, year=self.year, already_watched=self.watched_during_playback)
		if self.mdblistCredentials and _remote_playback_enabled(_scrobble_source, '3', 'mdblist.markwatched'):
			Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='mdblist', title=self.title, tvshowtitle=self.title, year=self.year, already_watched=self.watched_during_playback)
		if self.customCredentials and _remote_playback_enabled(_scrobble_source, '4', 'custom.markwatched'):
			Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='custom', title=self.title, tvshowtitle=self.title, year=self.year, already_watched=self.watched_during_playback)
		if self.floppyCredentials and not floppy.isReadOnly() and _remote_playback_enabled(_scrobble_source, '5', 'floppy.markwatched'):
			Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='floppy', title=self.title, tvshowtitle=self.title, year=self.year, already_watched=self.watched_during_playback,
				completed=completed or _floppy_completion_reached(self.current_time, self.media_length, getattr(self, 'segment_credits', None), playerWindow.getProperty('umbrella.playnext.transition') == 'true'))
		if self.scrobCredentials and _remote_playback_enabled(_scrobble_source, '6', 'scrob.markwatched'):
			Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='scrob', title=self.title, tvshowtitle=self.title, year=self.year, already_watched=self.watched_during_playback)
		if self.punchplayCredentials and _remote_playback_enabled(_scrobble_source, '7', 'punchplay.markwatched'):
			Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='punchplay', title=self.title, tvshowtitle=self.title, year=self.year, already_watched=self.watched_during_playback)
		watcher = self.getWatchedPercent(live=False)
		seekable = (int(self.current_time) > 180 and (watcher < int(self.markwatched_percentage)))
		# Remote services can retain progress before Umbrella's three-minute local
		# bookmark cutoff. Custom/ScrobbleSync keeps progress from one percent (nothing
		# below that is sent); the other resume sources become visible from two percent.
		remote_resume_saved = (_scrobble_source == '4' and watcher >= _MIN_SCROBBLE_PERCENT
				or _scrobble_source in ('1', '2', '3', '5', '6', '7') and watcher >= 2)
		resume_available = ((seekable or remote_resume_saved)
				and watcher < int(self.markwatched_percentage))
		if watcher >= int(self.markwatched_percentage):
			self.libForPlayback() # only write playcount to local lib
			if _scrobble_source == '0':
				if getSetting('localnotify') == 'true': control.notification(title=self.title, message=getLS(35510))
				if not self.watched_during_playback:
					# Watched history is independent of the resume/scrobble source.
					if self.media_type == 'episode':
						playcount.markEpisodeDuringPlayback(self.imdb, self.tvdb, self.season, self.episode, '5', tmdb=self.tmdb)
					elif self.media_type == 'movie':
						playcount.markMovieDuringPlayback(self.imdb, '5')
					self.watched_during_playback = True
				if self.imdb:
					from resources.lib.database import watchedcache as _wc
					_wc.delete_progress(self.media_type, self.imdb, self.tmdb or '', self.season or 0, self.episode or 0)
		elif seekable and _scrobble_source == '0' and self.imdb:
			from resources.lib.database import watchedcache as _wc
			_wc.save_progress(self.media_type, self.imdb, self.tmdb or '',
							  self.season or 0, self.episode or 0,
							  self.name, round(watcher, 2), self.current_time)
		return resume_available, _scrobble_source

	def _seek_resume(self):
		# AVStarted can precede a seekable stream or a valid duration. Do not
		# count a failed seek as a successful resume.
		for attempt in range(10):
			try:
				if self.onPlayBackStopped_ran or self.scrobble_sent: return False
				if self.isPlayingVideo() and self.getTotalTime() > 0:
					progress = None
					if getSetting('scrobble.source') == '1': progress = self.trakt_resume_percent
					elif getSetting('scrobble.source') == '3': progress = self.mdblist_resume_percent
					# Percent resume points accepted before playback (every source except
					# PunchPlay). Needed when meta had no runtime and offset is only a marker.
					if progress is None: progress = self.resume_percent
					target = float(self.offset) if progress is None else float(progress) * self.getTotalTime() / 100
					if target <= 0: return False
					self._programmatic_seek_until = time.monotonic() + 3.0
					self.seekTime(target)
					self.offset = target
					return True
			except Exception:
				pass
			if control.monitor.waitForAbort(0.2): return False
		log_utils.log('Unable to apply resume point: %s' % self.offset, level=log_utils.LOGWARNING)
		return False

	def onPlayBackStopped(self):
		try:
			playerWindow.clearProperty('umbrella.playnext.trigger')
			try: homeWindow.setProperty('umbrella.playback_ended_at', str(time.time())) # holds widget refreshes while Kodi restores the folder
			except Exception: pass
			skipped_path = playerWindow.getProperty('umbrella.credits_skipped_path')
			if skipped_path and skipped_path == getattr(self, '_playback_path', None):
				playerWindow.clearProperty('umbrella.credits_skipped_path')
				if self.media_length > 0:
					self.current_time = self.media_length
			current_owner = playerWindow.getProperty('umbrella.queue.current')
			if (getattr(self, '_queue_current', '') and current_owner
					and self._queue_current != current_owner):
				# A newer resolver owns the queue, even before its AVStarted event.
				if not self.scrobble_sent: self._sendFinishedItemState(completed=getattr(self, 'media_type', None) == 'episode')
				return
			# The outgoing Player may receive a delayed stop after the next
			# episode has started. It no longer owns that episode's queue.
			if self.scrobble_sent and self.isPlayingVideo(): return
			# keepAlive's EOF fallback is distinct from Kodi's explicit Stop
			# callback. Only the fallback may complete a detached episode.
			if (self.playbackStopped_triggered and not self.onPlayBackStopped_ran
					and not self.scrobble_sent and getattr(self, '_standalone_playlist', False)
					and self.media_length > 0 and self.current_time >= self.media_length - 3
					and _next_playlist_index() is not None):
				self.onPlayBackEnded()
				return
			playerWindow.clearProperty('umbrella.standalone.next')
			playnext_transition = playerWindow.getProperty('umbrella.playnext.transition') == 'true'
			if not playnext_transition:
				playerWindow.clearProperty('umbrella.preResolved_nextUrl')
				playerWindow.clearProperty('umbrella.preResolved_season')
				playerWindow.clearProperty('umbrella.preResolved_episode')
				playerWindow.clearProperty('umbrella.preResolved_imdb')
				playerWindow.clearProperty('umbrella.preResolved_tmdb')
				playerWindow.clearProperty('umbrella.playlistStart_position')
			homeWindow.clearProperty('umbrella.window_keep_alive')
			clear_local_bookmarks()
			try:
				current_pos = control.playlist.getposition()
				has_next_queued = current_pos != -1 and control.playlist.size() > current_pos + 1
			except:
				has_next_queued = False
			if not playnext_transition and not has_next_queued:
				control.playlist.clear()
			if (not self.onPlayBackStopped_ran or (self.playbackStopped_triggered and not self.onPlayBackStopped_ran)) and not self.scrobble_sent: # Kodi callback unreliable and often not issued
				self.onPlayBackStopped_ran = True
				self.playbackStopped_triggered = False
				# Every enabled tracking service may request a widget refresh while
				# _sendFinishedItemState runs. Block all of them until Kodi has restored
				# the directory; this applies equally to Custom, Trakt, Simkl, MDBList,
				# Floppy and Scrob progress sources.
				homeWindow.setProperty('umbrella.playback_cleanup', 'true')
				seekable, _scrobble_source = self._sendFinishedItemState()
				# Never refresh from inside this callback. Kodi has not necessarily restored
				# the underlying directory yet, so even one Container.Refresh here can reuse
				# a closing plugin handle and produce an empty or duplicated listing.
				# A newly saved resume point must be reflected by the directory even when
				# the optional general-purpose container refresh setting is disabled.
				if ((getSetting('crefresh') == 'true' or seekable) and not playnext_transition
						and not has_next_queued):
					request_id = str(time.time_ns())
					homeWindow.setProperty('umbrella.container_refresh_request', request_id)
					refresh_thread = Thread(target=_refresh_after_player_closes, args=(request_id, self.watched_update_thread, getattr(self, '_playback_folder', '')))
					self._container_refresh_thread = refresh_thread
					refresh_thread.daemon = True
					refresh_thread.start()
				else:
					homeWindow.clearProperty('umbrella.playback_cleanup')
				#control.trigger_widget_refresh() # skinshortcuts handles widget refresh
				#control.checkforSkin(action='off')
				try:
					from resources.lib.modules import tools
					tools.delete_all_subs()
				except:
					log_utils.error()
				log_utils.log('onPlayBackStopped callback', level=log_utils.LOGDEBUG)
		except:
			homeWindow.clearProperty('umbrella.playback_cleanup')
			log_utils.error()

	def onPlayBackEnded(self):
		try:
			try: homeWindow.setProperty('umbrella.playback_ended_at', str(time.time())) # holds widget refreshes while Kodi restores the folder
			except Exception: pass
			# Kodi may deliver the outgoing stream's end to a new resolver before
			# its own stream starts. It has no completed playback to hand off yet.
			if not getattr(self, 'av_started_ran', True): return
			# A delayed end event from the previous playlist item can arrive after
			# this item's AVStarted. Do not close the session still playing here.
			if self._playback_path and self.isPlayingVideo():
				try:
					if self.getPlayingFile() == self._playback_path:
						log_utils.log('Ignoring previous playlist item end callback during active playback', level=log_utils.LOGDEBUG)
						return
				except: pass
			skipped_path = playerWindow.getProperty('umbrella.credits_skipped_path')
			if skipped_path and skipped_path == getattr(self, '_playback_path', None):
				playerWindow.clearProperty('umbrella.credits_skipped_path')
				if self.media_length > 0:
					self.current_time = self.media_length
			if getSetting('crefresh') == 'true': homeWindow.setProperty('umbrella.playback_cleanup', 'true')
			Bookmarks().reset(self.current_time, self.media_length, self.name, self.year)
			self.libForPlayback()
			_scrobble_source = getSetting('scrobble.source')
			if not self.scrobble_sent:
				self.scrobble_sent = True
				try:
					from resources.lib.database import trakt_queue as _tq
					_tq.clear_playback_checkpoint()
				except Exception:
					pass
				if self.traktCredentials and not trakt.isReadOnly() and _remote_playback_enabled(_scrobble_source, '1', 'trakt.markwatched'):
					Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, already_watched=self.watched_during_playback)
				if self.simklCredentials and _remote_playback_enabled(_scrobble_source, '2', 'simkl.markwatched'):
					Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='simkl', title=self.title, year=self.year, already_watched=self.watched_during_playback)
				if self.mdblistCredentials and _remote_playback_enabled(_scrobble_source, '3', 'mdblist.markwatched'):
					Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='mdblist', title=self.title, tvshowtitle=self.title, year=self.year, already_watched=self.watched_during_playback)
				if self.customCredentials and _remote_playback_enabled(_scrobble_source, '4', 'custom.markwatched'):
					Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='custom', title=self.title, tvshowtitle=self.title, year=self.year, already_watched=self.watched_during_playback)
				if self.floppyCredentials and not floppy.isReadOnly() and _remote_playback_enabled(_scrobble_source, '5', 'floppy.markwatched'):
					Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='floppy', title=self.title, tvshowtitle=self.title, year=self.year, already_watched=self.watched_during_playback, completed=True)
				if self.scrobCredentials and _remote_playback_enabled(_scrobble_source, '6', 'scrob.markwatched'):
					Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='scrob', title=self.title, tvshowtitle=self.title, year=self.year, already_watched=self.watched_during_playback)
				if self.punchplayCredentials and _remote_playback_enabled(_scrobble_source, '7', 'punchplay.markwatched'):
					Bookmarks().set_scrobble(self.current_time, self.media_length, self.media_type, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, service='punchplay', title=self.title, tvshowtitle=self.title, year=self.year, already_watched=self.watched_during_playback)
			if _scrobble_source == '0':
				if getSetting('localnotify') == 'true': control.notification(title=self.title, message=getLS(35510))
				if not self.watched_during_playback and self.media_length > 0:
					_pct = float(self.current_time / self.media_length) * 100
					if _pct >= int(self.markwatched_percentage):
						# Watched history is independent of the resume/scrobble source.
						if self.media_type == 'episode':
							playcount.markEpisodeDuringPlayback(self.imdb, self.tvdb, self.season, self.episode, '5', tmdb=self.tmdb)
						elif self.media_type == 'movie':
							playcount.markMovieDuringPlayback(self.imdb, '5')
						self.watched_during_playback = True
				if self.imdb:
					from resources.lib.database import watchedcache as _wc
					_wc.delete_progress(self.media_type, self.imdb, self.tmdb or '', self.season or 0, self.episode or 0)
			try:
				playingfile = self.isPlaying()
			except:
				playingfile = False
			playlist_position = control.playlist.getposition()
			playlist_size = control.playlist.size()
			owner_url = getattr(self, '_queue_current', '')
			owns_queue = (owner_url == playerWindow.getProperty('umbrella.queue.current')
				if owner_url else getattr(self, '_standalone_playlist', False))
			if (not playingfile and playlist_position == -1 and self.enable_playnext
					and owns_queue and _next_playlist_index() is not None):
				# The stream has ended. Start the queued episode now, without ever
				# stopping/restarting the current stream during initial resolution.
				if advance_playnext():
					self._standalone_playlist = False
					self._queue_current = ''
					homeWindow.clearProperty('umbrella.playback_cleanup')
					return
			has_next_queued = (_next_playlist_index() is not None
				or playerWindow.getProperty('umbrella.playnext.transition') == 'true'
				or (playlist_position == -1 and playlist_size > 1))
			log_utils.log('onPlayBackEnded Playlist Position: %s Playlist Count: %s Has Next: %s isPlaying: %s' % (playlist_position, playlist_size, has_next_queued, playingfile), level=log_utils.LOGDEBUG)
			# Kodi can briefly report position 0 with no active file between plugin
			# playlist items. Position 0 is not a reason to clear when position 1 is
			# the next episode; doing so breaks continuous playback after the second
			# episode even though the Play Next window found and displayed episode 3.
			if not playingfile and not has_next_queued and (playlist_size <= 1 or playlist_position >= playlist_size - 1):
				control.playlist.clear()
			if getSetting('crefresh') == 'true' and not has_next_queued:
				request_id = str(time.time_ns())
				homeWindow.setProperty('umbrella.container_refresh_request', request_id)
				refresh_thread = Thread(target=_refresh_after_player_closes, args=(request_id, self.watched_update_thread, getattr(self, '_playback_folder', '')))
				self._container_refresh_thread = refresh_thread
				refresh_thread.daemon = True
				refresh_thread.start()
			else:
				homeWindow.clearProperty('umbrella.playback_cleanup')
			log_utils.log('onPlayBackEnded callback', level=log_utils.LOGDEBUG)
			#control.checkforSkin(action='off')
		except: log_utils.error()

	def _clear_playback_window_props(self, clear_pre_resolved=True):
		playerWindow.clearProperty('umbrella.standalone.next')
		playerWindow.clearProperty('umbrella.playnext.transition')
		playerWindow.clearProperty('umbrella.playnext.trigger')
		if clear_pre_resolved:
			playerWindow.clearProperty('umbrella.preResolved_nextUrl')
			playerWindow.clearProperty('umbrella.preResolved_season')
			playerWindow.clearProperty('umbrella.preResolved_episode')
			playerWindow.clearProperty('umbrella.preResolved_imdb')
			playerWindow.clearProperty('umbrella.preResolved_tmdb')
			playerWindow.clearProperty('umbrella.playlistStart_position')
		homeWindow.clearProperty('umbrella.window_keep_alive')

	def onPlayBackError(self):
		self._clear_playback_window_props(clear_pre_resolved=True)

		Bookmarks().reset(self.current_time, self.media_length, self.name, self.year)
		try:
			_scrobble_source = getSetting('scrobble.source')
			if (self.traktCredentials and not trakt.isReadOnly()
					and not self.scrobble_sent and self.media_length > 0
					and _remote_playback_enabled(_scrobble_source, '1', 'trakt.markwatched')):
				from resources.lib.database import trakt_queue as _tq
				_pct = self.getWatchedPercent(live=False)
				if _pct >= int(self.markwatched_percentage) and not self.watched_during_playback:
					if self.media_type == 'movie':
						trakt.update_syncMovies(self.imdb)
					elif self.media_type == 'episode':
						trakt.optimistic_patch_tv('episode', self.imdb, self.tvdb, season=self.season, episode=self.episode, watched=True)
					_tq.enqueue(
						'watch', self.media_type, imdb=self.imdb, tvdb=self.tvdb, tmdb=self.tmdb,
						season=self.season if self.media_type == 'episode' else None,
						episode=self.episode if self.media_type == 'episode' else None,
						progress=_pct, name=self.title, notify=False
					)
					self.scrobble_sent = True
					self.watched_during_playback = True
				elif _pct >= _MIN_SCROBBLE_PERCENT and not self.watched_during_playback:
					_tq.enqueue(
						'scrobble_pause', self.media_type, imdb=self.imdb, tvdb=self.tvdb, tmdb=self.tmdb,
						season=self.season if self.media_type == 'episode' else None,
						episode=self.episode if self.media_type == 'episode' else None,
						progress=_pct, name=self.title, notify=False
					)
					self.scrobble_sent = True
				_tq.clear_playback_checkpoint()
		except Exception:
			log_utils.error()
		log_utils.log('onPlayBackError callback', level=log_utils.LOGDEBUG)
		#control.checkforSkin(action='off')

	def onPlayBackPaused(self):
		log_utils.log('onPlayBackPaused callback', level=log_utils.LOGDEBUG)
		if not getattr(self, 'play_next_triggered', False):
			_reset_binge_streak()
		try:
			if self.watched_during_playback: return
			total_time = self.getTotalTime()
			if total_time <= 0: return
			pause_percent = round((self.getTime() / total_time) * 100, 2)
			if pause_percent < _MIN_SCROBBLE_PERCENT: return # a pause this early must not save a resume point
			scrobble_source = getSetting('scrobble.source')
			if self.traktCredentials and not trakt.isReadOnly() and _remote_playback_enabled(scrobble_source, '1', 'trakt.markwatched'):
				try:
					from resources.lib.database import trakt_queue as _tq
					_tq.enqueue(
						'scrobble_pause', self.media_type, imdb=self.imdb, tvdb=self.tvdb, tmdb=self.tmdb,
						season=self.season if self.media_type == 'episode' else None,
						episode=self.episode if self.media_type == 'episode' else None,
						progress=pause_percent, name=self.title, notify=False
					)
				except Exception:
					if self.media_type == 'movie':
						Thread(target=trakt.scrobbleMovie, args=(self.imdb, self.tmdb, pause_percent), daemon=True).start()
					else:
						Thread(target=trakt.scrobbleEpisode, args=(self.imdb, self.tmdb, self.tvdb, self.season, self.episode, pause_percent), daemon=True).start()
			if self.simklCredentials and _remote_playback_enabled(scrobble_source, '2', 'simkl.markwatched'):
				if self.media_type == 'movie':
					simkl.scrobbleMovie(self.title, self.year, self.imdb, self.tmdb, pause_percent)
				else:
					simkl.scrobbleEpisode(self.title, self.year, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, pause_percent)
			if self.mdblistCredentials and _remote_playback_enabled(scrobble_source, '3', 'mdblist.markwatched'):
				if self.media_type == 'movie':
					mdblist.scrobbleMovie(self.title, self.year, self.imdb, self.tmdb, pause_percent)
				else:
					mdblist.scrobbleEpisode(self.title, self.year, self.imdb, self.tmdb, self.tvdb, self.season, self.episode, pause_percent)
			if self.customCredentials and _remote_playback_enabled(scrobble_source, '4', 'custom.markwatched'):
				if self.media_type == 'movie':
					customtrakt.scrobbleMovie(self.imdb, self.tmdb, pause_percent)
				else:
					customtrakt.scrobbleEpisode(self.imdb, self.tmdb, self.tvdb, self.season, self.episode, pause_percent)
			if self.floppyCredentials and not floppy.isReadOnly() and _remote_playback_enabled(scrobble_source, '5', 'floppy.markwatched'):
				if self.media_type == 'movie':
					floppy.scrobbleMovie(self.imdb, self.tmdb, pause_percent, current_time=self.getTime(), total_time=total_time)
				else:
					floppy.scrobbleEpisode(self.imdb, self.tmdb, self.tvdb, self.season, self.episode, pause_percent, current_time=self.getTime(), total_time=total_time)
			if self.scrobCredentials and _remote_playback_enabled(scrobble_source, '6', 'scrob.markwatched'):
				if self.media_type == 'movie':
					scrob.scrobbleMovie(self.imdb, self.tmdb, pause_percent, current_time=self.getTime(), total_time=total_time)
				else:
					scrob.scrobbleEpisode(self.imdb, self.tmdb, self.tvdb, self.season, self.episode, pause_percent, current_time=self.getTime(), total_time=total_time)
			if self.punchplayCredentials and _remote_playback_enabled(scrobble_source, '7', 'punchplay.markwatched'):
				if self.media_type == 'movie':
					punchplay.scrobbleMovie(self.imdb, self.tmdb, pause_percent, current_time=self.getTime(), total_time=total_time)
				else:
					punchplay.scrobbleEpisode(self.imdb, self.tmdb, self.tvdb, self.season, self.episode, pause_percent, current_time=self.getTime(), total_time=total_time)
		except RuntimeError:
			# Kodi may deliver the pause callback as playback is stopping, after the
			# player has already discarded its timing state.
			return
		except: log_utils.error()

	def onPlayBackResumed(self):
		log_utils.log('onPlayBackResumed callback', level=log_utils.LOGDEBUG)
		try:
			if self.watched_during_playback: return
			total_time = self.getTotalTime()
			if total_time <= 0: return
			resume_position = self.getTime() or self.current_time
			resume_percent = round((resume_position / total_time) * 100, 2)
			scrobble_source = getSetting('scrobble.source')
			if self.traktCredentials and not trakt.isReadOnly() and _remote_playback_enabled(scrobble_source, '1', 'trakt.markwatched'):
				Thread(target=trakt.scrobbleStart, kwargs={
					'media_type': self.media_type, 'title': self.title, 'tvshowtitle': self.title, 'year': self.year,
					'imdb': self.imdb, 'tmdb': self.tmdb, 'tvdb': self.tvdb, 'season': self.season, 'episode': self.episode,
					'watched_percent': resume_percent}, daemon=True).start()
			if self.simklCredentials and _remote_playback_enabled(scrobble_source, '2', 'simkl.markwatched'):
				simkl.scrobbleStart(media_type=self.media_type, title=self.title, tvshowtitle=self.title, year=self.year, imdb=self.imdb, tmdb=self.tmdb, tvdb=self.tvdb, season=self.season, episode=self.episode, watched_percent=resume_percent)
			if self.mdblistCredentials and _remote_playback_enabled(scrobble_source, '3', 'mdblist.markwatched'):
				mdblist.scrobbleStart(media_type=self.media_type, title=self.title, tvshowtitle=self.title, year=self.year, imdb=self.imdb, tmdb=self.tmdb, tvdb=self.tvdb, season=self.season, episode=self.episode, watched_percent=resume_percent)
			if self.customCredentials and _remote_playback_enabled(scrobble_source, '4', 'custom.markwatched'):
				customtrakt.scrobbleStart(media_type=self.media_type, title=self.title, tvshowtitle=self.title, year=self.year, imdb=self.imdb, tmdb=self.tmdb, tvdb=self.tvdb, season=self.season, episode=self.episode, watched_percent=resume_percent)
			if self.floppyCredentials and not floppy.isReadOnly() and _remote_playback_enabled(scrobble_source, '5', 'floppy.markwatched'):
				floppy.scrobbleStart(media_type=self.media_type, title=self.title, tvshowtitle=self.title, year=self.year, imdb=self.imdb, tmdb=self.tmdb, tvdb=self.tvdb, season=self.season, episode=self.episode, watched_percent=resume_percent, current_time=resume_position, total_time=total_time)
			if self.scrobCredentials and _remote_playback_enabled(scrobble_source, '6', 'scrob.markwatched'):
				scrob.scrobbleStart(media_type=self.media_type, title=self.title, tvshowtitle=self.title, year=self.year, imdb=self.imdb, tmdb=self.tmdb, tvdb=self.tvdb, season=self.season, episode=self.episode, watched_percent=resume_percent, current_time=resume_position, total_time=total_time, resumed=True)
			if self.punchplayCredentials and _remote_playback_enabled(scrobble_source, '7', 'punchplay.markwatched'):
				punchplay.scrobbleStart(media_type=self.media_type, title=self.title, tvshowtitle=self.title, year=self.year, imdb=self.imdb, tmdb=self.tmdb, tvdb=self.tvdb, season=self.season, episode=self.episode, watched_percent=resume_percent, current_time=resume_position, total_time=total_time, resumed=True)
		except: log_utils.error()

class PlayNext(xbmc.Player):
	def __init__(self):
		super(PlayNext, self).__init__()
		self.enable_playnext = getSetting('enable.playnext') == 'true'
		self.stillwatching_count = int(getSetting('stillwatching.count'))
		self.playing_file = None
		self.providercache_hours = int(getSetting('cache.providers'))
		self.debuglog = control.setting('debug.enabled') == 'true' and control.setting('debug.level') == '1'
		self.playnext_method = control.setting('playnext.method')
		self.playnext_theme = getSetting('playnext.theme')

	def display_xml(self):
		try:
			self.playing_file = self.getPlayingFile()
		except:
			log_utils.error("Kodi did not return a playing file, killing playnext xml's")
			return
		# Only show playnext if next episode meta is valid
		next_meta = self.getNext_meta() if _next_playlist_index() is not None else None
		if next_meta:
			if (
				self.playing_file != self.getPlayingFile()
				or not self.isPlayingVideo()
				or not xbmc.getCondVisibility('Window.IsVisible(fullscreenvideo)')
			):
				playerWindow.clearProperty('umbrella.playnext.trigger')
				return
			try:
				ep_count = int(playerWindow.getProperty('umbrella.binge.episodes') or 0) + 1
			except (ValueError, TypeError):
				ep_count = 1
			playerWindow.setProperty('umbrella.binge.episodes', str(ep_count))
			if self.isStill_watching(): target = self.show_stillwatching_xml
			elif self.enable_playnext: target = self.show_playnext_xml
			else:
				playerWindow.clearProperty('umbrella.playnext.trigger')
				return
			target()

	def isStill_watching(self):
		try:
			episodes = int(playerWindow.getProperty('umbrella.binge.episodes') or 0)
		except (ValueError, TypeError):
			episodes = 0
		try:
			start_ts = float(playerWindow.getProperty('umbrella.binge.start_ts') or 0)
		except (ValueError, TypeError):
			start_ts = 0.0
		try:
			min_minutes = int(getSetting('stillwatching.min.minutes') or 0)
		except (ValueError, TypeError):
			min_minutes = 0
		if episodes < self.stillwatching_count:
			return False
		if min_minutes > 0 and (start_ts <= 0 or (time.monotonic() - start_ts) < min_minutes * 60):
			return False
		return True

	def getNext_meta(self):
		try:
			
			from urllib.parse import parse_qsl
			next_index = _next_playlist_index()
			if next_index is None: return None
			next_url = control.playlist[next_index].getPath()
			# next_url=videodb://tvshows/titles/16/2/571?season=2&tvshowid=16 # library playback returns this
			params = dict(parse_qsl(next_url.replace('?', '')))
			#next_meta = jsloads(params.get('meta')) if params.get('meta') else '' # not available for library playback
			next_meta = {}
			#tmdbhelperbs
			if 'plugin.video.themoviedb.helper' in next_url and not control.addonInstalled('service.upnext'):
				tmdb = params.get('tmdb_id')
				helper_season = params.get('season')
				helper_episode = params.get('episode')
				from resources.lib.menus import seasons, episodes
				seasons = seasons.Seasons().tmdb_list(tvshowtitle='', imdb='', tmdb=tmdb, tvdb='', art=None)
				for season in seasons:
					if season.get('season') != helper_season: continue
					else: break
				items = episodes.Episodes().tmdb_list(tvshowtitle=season.get('tvshowtitle'), imdb=season.get('imdb'), tmdb=tmdb, tvdb=season.get('tvdb'), meta=season, season=helper_season)
				for item in items:
					if str(item.get('episode')) != helper_episode: continue #episode is a string.... important to note.
					else: break
				next_meta = {'tvshowtitle': item.get('tvshowtitle'), 'title': item.get('title'), 'year': item.get('year'), 'premiered': item.get('premiered'), 'season': helper_season, 'episode': helper_episode, 'imdb': item.get('imdb'),
									'tmdb': item.get('tmdb'), 'tvdb': item.get('tvdb'), 'rating': item.get('rating'), 'tvshow_rating': item.get('tvshow_rating'), 'landscape': '', 'fanart': item.get('fanart'), 'thumb': item.get('thumb'), 'duration': item.get('duration'), 'episode_type': item.get('episode_type')}
			elif 'plugin.video.umbrella' in next_url:
				next_meta = jsloads(params.get('meta')) if params.get('meta') else ''
			elif 'videob://' in next_url and not control.addonInstalled('service.upnext'):
				log_utils.log('Library not supported currently.', level=log_utils.LOGDEBUG)
			if next_meta:
				try: episode_rating = float(next_meta.get('rating') or 0)
				except: episode_rating = 0
				try: show_rating = float(next_meta.get('tvshow_rating') or 0)
				except: show_rating = 0
				rating = episode_rating if episode_rating > 0 else show_rating
				next_meta['rating'] = round(rating, 1) if rating > 0 else ''
		except:
			log_utils.error()
		return next_meta

	def show_playnext_xml(self):
		try:
			next_meta = self.getNext_meta()
			if not next_meta:
				log_utils.log('Next Meta Missing Title: %s Season: %s Episode: %s' % (getattr(self, 'title', ''), getattr(self, 'season', ''), getattr(self, 'episode', '')), level=log_utils.LOGDEBUG)
				raise Exception()
			#some changes here for playnext and themes.
			from resources.lib.windows.playnext import PlayNextXML
			cur_skin = getattr(control, 'current_skin', lambda: control.skin)()
			if self.playnext_theme == '2' and cur_skin in ('skin.auramod',):
				if self.debuglog:
					log_utils.log('Show Playnext Theme Netflix with Auramod Skin.', level=log_utils.LOGDEBUG)
				window = PlayNextXML('auraplaynext.xml', control.addonPath(control.addonId()), meta=next_meta)
			elif self.playnext_theme == '2' and cur_skin not in ('skin.auramod',):
				if self.debuglog:
					log_utils.log('Show Playnext Theme Netflix No Aura.', level=log_utils.LOGDEBUG)
				window = PlayNextXML('auraplaynext2.xml', control.addonPath(control.addonId()), meta=next_meta)
			elif self.playnext_theme == '1':
				if self.debuglog:
					log_utils.log('Show Playnext Theme AH2.', level=log_utils.LOGDEBUG)
				window = PlayNextXML('ahplaynext3.xml', control.addonPath(control.addonId()), meta=next_meta)
			elif self.playnext_theme == '3':
				if self.debuglog:
					log_utils.log('Show Playnext Theme Arctic Fuse.', level=log_utils.LOGDEBUG)
				window = PlayNextXML('ahplaynext4.xml', control.addonPath(control.addonId()), meta=next_meta)
			else:
				if self.debuglog:
					log_utils.log('Show Playnext Theme Default Theme.', level=log_utils.LOGDEBUG)
				window = PlayNextXML('playnext.xml', control.addonPath(control.addonId()), meta=next_meta)
			window.run()
			del window
			self.play_next_triggered = True
		except:
			log_utils.error()
			self.play_next_triggered = True

	def show_stillwatching_xml(self):
		try:
			next_meta = self.getNext_meta()
			if not next_meta: raise Exception()
			if self.debuglog:
				log_utils.log('Show Playnext Still Watching.', level=log_utils.LOGDEBUG)
			from resources.lib.windows.playnext_stillwatching import StillWatchingXML
			cur_skin = getattr(control, 'current_skin', lambda: control.skin)()
			if self.playnext_theme == '2' and cur_skin in ('skin.auramod',):
				window = StillWatchingXML('auraplaynext_stillwatching.xml', control.addonPath(control.addonId()), meta=next_meta)
			elif self.playnext_theme == '2' and cur_skin not in ('skin.auramod',):
				window = StillWatchingXML('auraplaynext_stillwatching2.xml', control.addonPath(control.addonId()), meta=next_meta)
			elif self.playnext_theme == '1':
				window = StillWatchingXML('ahplaynext_stillwatching3.xml', control.addonPath(control.addonId()), meta=next_meta)
			elif self.playnext_theme == '3':
				window = StillWatchingXML('ahplaynext_stillwatching4.xml', control.addonPath(control.addonId()), meta=next_meta)
			else:
				window = StillWatchingXML('playnext_stillwatching.xml', control.addonPath(control.addonId()), meta=next_meta)
			window.run()
			del window
			self.play_next_triggered = True
		except:
			log_utils.error()
			self.play_next_triggered = True

	def prescrapeNext(self):
		try:
			if getSetting('play.mode.tv') == '0':
				from resources.lib.modules import source_preferences
				if not source_preferences.get(self.getNext_meta()): return
			playlist_pos = _playlist_position()
			playlist_size = control.playlist.size()
			if _next_playlist_index() is not None:
				from resources.lib.modules import sources
				from resources.lib.database import providerscache
				next_meta=self.getNext_meta()
				if not next_meta:
					if self.debuglog: log_utils.log('prescrapeNext: next_meta is None - cannot prescrape', level=log_utils.LOGWARNING)
					raise Exception()
				title = next_meta.get('title')
				year = next_meta.get('year')
				imdb = next_meta.get('imdb')
				tmdb = next_meta.get('tmdb')
				tvdb = next_meta.get('tvdb')
				season = next_meta.get('season')
				episode = next_meta.get('episode')
				tvshowtitle = next_meta.get('tvshowtitle')
				premiered = next_meta.get('premiered')
				cached_url = sources.Sources().try_resolve_cached_pack(next_meta)
				if cached_url:
					if not self.isPlayingVideo():
						return playerWindow.clearProperty('umbrella.preResolved_nextUrl')
					playerWindow.setProperty('umbrella.preResolved_nextUrl', cached_url)
					playerWindow.setProperty('umbrella.preResolved_season', str(season))
					playerWindow.setProperty('umbrella.preResolved_episode', str(episode))
					playerWindow.setProperty('umbrella.preResolved_imdb', str(imdb))
					playerWindow.setProperty('umbrella.preResolved_tmdb', str(tmdb))
					if self.debuglog: log_utils.log('prescrapeNext: packcache hit for "%s" S%sE%s' % (tvshowtitle, season, episode), level=log_utils.LOGDEBUG)
					return
				if self.debuglog: log_utils.log('prescrapeNext: scraping sources for "%s" S%sE%s' % (tvshowtitle, season, episode), level=log_utils.LOGDEBUG)
				next_sources = providerscache.get(sources.Sources().getSources, self.providercache_hours, title, year, imdb, tmdb, tvdb, str(season), str(episode), tvshowtitle, premiered, next_meta, True)
				if not self.isPlayingVideo():
					return playerWindow.clearProperty('umbrella.preResolved_nextUrl')
				sources.Sources().preResolve(next_sources, next_meta)
			else:
				if self.debuglog: log_utils.log('prescrapeNext: at end of playlist (size=%s pos=%s) - clearing preResolved' % (playlist_size, playlist_pos), level=log_utils.LOGWARNING)
				playerWindow.clearProperty('umbrella.preResolved_nextUrl')
		except:
			log_utils.error()
			playerWindow.clearProperty('umbrella.preResolved_nextUrl')


class Subtitles:
	def __init__(self):
		self.debuglog = control.setting('debug.enabled') == 'true' and control.setting('debug.level') == '1'
		self.playnext_method = getSetting('playnext.method')

	def _language_code(self, language):
		language = (language or '').strip().lower()
		if not language: return ''
		# Kodi may expose a name, ISO-639-1/2 code, or a decorated stream label.
		aliases = {'gre': 'ell', 'ger': 'deu', 'fre': 'fra', 'dut': 'nld', 'rum': 'ron', 'chi': 'zho', 'cze': 'ces', 'slo': 'slk'}
		for value in (language, re.split(r'[^a-z]+', language)[0]):
			try: code = xbmc.convertLanguage(value, xbmc.ISO_639_2).lower()
			except: code = value
			code = aliases.get(code, code)
			if len(code) == 3: return code
		return aliases.get(language[:3], language[:3])

	def _select_embedded(self, preferred_language):
		preferred_code = self._language_code(preferred_language)
		prefer_hi = getSetting('subtitles.prefer.hearing_impaired') == 'true'
		prefer_forced = getSetting('subtitles.prefer.forced') == 'true'
		if getSetting('subtitles.prefer.embedded') != 'true' and not (prefer_hi or prefer_forced): return False
		# Some input streams report their tracks shortly after onAVStarted.
		for attempt in range(5):
			# JSON-RPC includes track names and flags; the Python player API may
			# return only language codes, hiding the distinction between SDH tracks.
			try:
				response = jsloads(control.jsonrpc(jsdumps({'jsonrpc': '2.0', 'id': 1,
					'method': 'Player.GetProperties', 'params': {'playerid': 1, 'properties': ['subtitles']}})))
				streams = response.get('result', {}).get('subtitles') or []
			except: streams = []
			if not streams:
				try: streams = [{'index': i, 'language': s, 'name': s} for i, s in enumerate(xbmc.Player().getAvailableSubtitleStreams() or [])]
				except: streams = []
			matches = []
			for stream in streams:
				if self._language_code(stream.get('language') or stream.get('name')) != preferred_code: continue
				label = str(stream.get('name') or '').lower()
				is_hi = bool(stream.get('isimpaired')) or bool(re.search(r'\b(sdh|cc|hi)\b|hearing[ -]impaired|closed caption', label))
				is_forced = bool(stream.get('isforced')) or 'forced' in label or 'foreign parts' in label
				score = (20 if is_hi == prefer_hi else -20) + (30 if is_forced == prefer_forced else -30)
				matches.append((score, stream['index']))
			if matches:
				xbmc.Player().setSubtitleStream(max(matches, key=lambda item: item[0])[1])
				return True
			if attempt < 4: control.sleep(250)
		return False

	def _subtitle_score(self, item, playing_filename):
		filename = item.get('fileName') or ''
		release = item.get('release') or filename
		score = max(SequenceMatcher(None, playing_filename.lower(), filename.lower()).ratio(),
			SequenceMatcher(None, playing_filename.lower(), release.lower()).ratio()) * 100
		if item.get('moviehash_match'): score += 200
		if item.get('from_trusted'): score += 20
		score += min(float(item.get('ratings') or 0), 10) * 2
		score += min(int(item.get('download_count') or 0), 10000) / 1000.0
		prefer_hi = getSetting('subtitles.prefer.hearing_impaired') == 'true'
		prefer_forced = getSetting('subtitles.prefer.forced') == 'true'
		score += 20 if bool(item.get('hearing_impaired')) == prefer_hi else -20
		score += 30 if bool(item.get('foreign_parts_only')) == prefer_forced else -30
		return score

	def get(self, title, year, imdb, season, episode, premiered=None):
		try:
			quality = ['bluray', 'hdrip', 'brrip', 'bdrip', 'dvdrip', 'webrip', 'hdtv']
			langs = []
			langs.append(getSetting('subtitles.lang.1'))
			langs.append(getSetting('subtitles.lang.2'))

			try: subLang = xbmc.Player().getSubtitles()
			except: subLang = ''
			embedded_selected = self._select_embedded(langs[0])
			if not embedded_selected and self._language_code(subLang) == self._language_code(langs[0]):
				if getSetting('subtitles.notification') == 'true':
					if Player().isPlayback():
						control.sleep(1000)
						control.notification(message=getLS(32393) % subLang.upper(), time=5000)
				return log_utils.log(getLS(32393) % subLang.upper(), level=log_utils.LOGDEBUG)
			if embedded_selected:
				if getSetting('subtitles.notification') == 'true':
					if Player().isPlayback():
						control.sleep(1000)
						control.notification(message=getLS(32394) % langs[0].upper(), time=5000)
				return log_utils.log(getLS(32394) % langs[0].upper(), level=log_utils.LOGDEBUG)
			if opensubs.Opensubs().auth():
				log_utils.log('OpenSubs Authorized.', level=log_utils.LOGDEBUG)
			else:
				return control.notification(message=getLS(40509), time=5000)
			if not (season is None or episode is None):
				#tv show

				result = opensubs.Opensubs().getSubs(title, imdb, year, season, episode)
				fmt = ['hdtv']

			else:
				#movie

				result = opensubs.Opensubs().getSubs(title, imdb, year, season, episode)
				if not result: return
				try: vidPath = xbmc.Player().getPlayingFile()
				except: vidPath = ''
				fmt = re.split(r'\.|\(|\)|\[|\]|\s|\-', vidPath)
				fmt = [i.lower() for i in fmt]
				fmt = [i for i in fmt if i in quality]
			filter = []
			try: vidPath = xbmc.Player().getPlayingFile()
			except: vidPath = ''
			pFileName = unquote(os.path.basename(vidPath))
			pFileName = os.path.splitext(pFileName)[0]
			matches = []
			if result:
				for j in result:
					if season:
							if seas_ep_filter(season, episode, j['fileName'], premiered=premiered):
								j['score'] = self._subtitle_score(j, pFileName)
								matches.append(j)
					else:
						j['score'] = self._subtitle_score(j, pFileName)
						matches.append(j)
			matches.sort(key = lambda i: i['score'], reverse = True)

			filter = matches
			if not filter: 
				if getSetting('subtitles.notification') == 'true':
					return control.notification(message=getLS(32395))
				else:
					return None
			
			try: lang = xbmc.convertLanguage(getSetting('subtitles.lang.1'), xbmc.ISO_639_1)
			except: lang = getSetting('subtitles.lang.1')
			filename = filter[0]['fileName']
			if self.debuglog:
				log_utils.log('downloaded subtitle=%s' % filename, level=log_utils.LOGDEBUG)
			try:
				downloadURL, downloadFileName = opensubs.Opensubs().downloadSubs(filter[0]['fileID'], filter[0]['fileName'])
			except:
				return log_utils.log('Error getting downloadurl or filename from opensubs.')
			if not downloadURL or not downloadFileName:
				return log_utils.log('Empty downloadurl or filename from opensubs.')
			if not control.existsPath(control.subtitlesPath): control.makeFile(control.subtitlesPath)
			download_path = control.subtitlesPath
			subtitle = download_path
			
			def find(pattern, path):
				result = []
				for root, dirs, files in os.walk(path):
					for name in files:
						if fnmatch.fnmatch(name, pattern):
							result.append(os.path.join(root, name))
				return result
			def download_opensubs(downloadURL, downloadFileName):
				log_utils.log('downloading srt file from opensubs.', level=log_utils.LOGDEBUG)
				reqqqq = Request(downloadURL, headers={'User-Agent' : "Magic Browser"})
				with urlopen(reqqqq, timeout=15) as http_response:
					raw = http_response.read()
				try:
					response = raw.decode('utf-8-sig')
				except UnicodeDecodeError:
					try:
						response = raw.decode('cp1252')
					except UnicodeDecodeError:
						response = raw.decode('utf-8', errors='replace')
				srtFile = os.path.join(download_path, downloadFileName+'.srt')
				with open(srtFile, 'w', encoding='utf-8') as f_out:
					f_out.write(response)
			from resources.lib.modules import tools
			tools.delete_all_subs()
			try:
				download_opensubs(downloadURL, downloadFileName)
			except:
				log_utils.error()
				return None
			subtitles = find('*.srt', subtitle)
			if not subtitles:
				return None
			subtitle_matches = []
			if len(subtitles) > 1:
				if season:
					for count, i in enumerate(subtitles):
						sFileName = unquote(os.path.basename(i))
						sFileName = os.path.splitext(sFileName)[0]
						if seas_ep_filter(season, episode, sFileName.lower(), premiered=premiered):
							seq = SequenceMatcher(None, pFileName.lower(), sFileName.lower())
							subtitle_matches.append({'fullPath': subtitles[count], 'matchRatio': seq.ratio()})
				else:
					for count, i in enumerate(subtitles):
						sFileName = unquote(os.path.basename(i))
						sFileName = os.path.splitext(sFileName)[0]
						seq = SequenceMatcher(None, pFileName.lower(), sFileName.lower())
						subtitle_matches.append({'fullPath': subtitles[count], 'matchRatio': seq.ratio()})
				if not subtitle_matches:
					return None
				subtitle_matches.sort(key = lambda i: i['matchRatio'], reverse = True)
				subtitles = subtitle_matches[0]['fullPath']
			else:
				subtitles = subtitles[0]
			xbmc.sleep(1000)
			tempFileName = control.joinPath(download_path,'TemporarySubs.%s.srt' % lang)
			tmpWriteName = tempFileName + '.tmp'
			with open(subtitles, 'rb') as f_src:
				raw_sub = f_src.read()
			with open(tmpWriteName, 'wb') as f_dst:
				f_dst.write(raw_sub)
			os.replace(tmpWriteName, tempFileName)

			xbmc.Player().setSubtitles(tempFileName)
			if getSetting('subtitles.notification') == 'true':
				if Player().isPlayback():
					control.sleep(500)
					control.notification(title=filename, message=getLS(40506) % lang.upper())
		except: log_utils.error()

	_SUB_CREDIT_RE = re.compile(
		r'(synced\s*by|sync\s*by|resync\s*by|opensubtitles|subtitles\s*by|subs\s*by|'
		r'translated\s*by|corrected\s*by|encoded\s*by|subscene|addic7ed|'
		r'https?://|www\.|\.(?:com|org|net|info|tv)\b)',
		re.IGNORECASE
	)
	_SRT_TIME_RE = re.compile(r'(\d{2}:\d{2}:\d{2})(?:,\d{1,3})?\s*-->\s*(\d{2}:\d{2}:\d{2})(?:,\d{1,3})?')
	_kodi_custom_sub_dir = None

	@staticmethod
	def _read_srt_text(fpath):
		"""Read an .srt file safely across UTF-8 (with BOM) and legacy Windows-1252/Latin-1 encodings."""
		raw = None
		try:
			with open(fpath, 'rb') as fh:
				raw = fh.read()
		except Exception:
			with control.openFile(fpath) as fh:
				if hasattr(fh, 'readBytes'):
					raw = bytes(fh.readBytes())
				else:
					txt = fh.read()
					return txt if isinstance(txt, str) else txt.decode('utf-8', errors='ignore')
		try:
			return raw.decode('utf-8-sig')
		except UnicodeDecodeError:
			return raw.decode('cp1252', errors='ignore')

	@classmethod
	def _get_kodi_custom_sub_dir(cls):
		if cls._kodi_custom_sub_dir is not None:
			return cls._kodi_custom_sub_dir
		custom_dir = ''
		try:
			raw = control.jsonrpc(
				'{"jsonrpc":"2.0","method":"Settings.GetSettingValue",'
				'"params":{"setting":"subtitles.custompath"},"id":1}'
			)
			data = jsloads(raw) if raw else {}
			val = (data.get('result') or {}).get('value') or ''
			if val:
				translated = control.transPath(val)
				if translated and os.path.isdir(translated):
					custom_dir = translated
		except Exception:
			custom_dir = ''
		cls._kodi_custom_sub_dir = custom_dir
		return custom_dir

	@classmethod
	def _extract_playnext_from_srt_text(cls, text, media_length):
		"""Return seconds remaining after the last non-credit dialogue cue, or None."""
		if not text or not media_length:
			return None
		blocks = re.split(r'\r?\n\r?\n+', text.strip())
		dialogue_end_times = []
		for block in blocks:
			lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
			if not lines:
				continue
			time_idx = None
			match = None
			for idx, ln in enumerate(lines):
				m = cls._SRT_TIME_RE.search(ln)
				if m:
					time_idx = idx
					match = m
					break
			if match is None:
				continue
			cue_text = ' '.join(lines[time_idx + 1:])
			cue_plain = re.sub(r'<[^>]+>|\{[^}]+\}', '', cue_text).strip()
			if not cue_plain:
				continue
			if cls._SUB_CREDIT_RE.search(cue_plain):
				continue
			dialogue_end_times.append(match.group(2))
		if not dialogue_end_times:
			return None
		last_ts = dialogue_end_times[-1]
		try:
			h, m, s = last_ts.split(':')
			total_seconds = int(h) * 3600 + int(m) * 60 + int(s)
			playnext_time = int(media_length) - int(total_seconds)
		except (TypeError, ValueError):
			return None
		if 0 <= playnext_time <= 600:
			return playnext_time
		return None

	def checkMidPlaybackExternalSrt(self, media_length, playback_start_time, prev_sub_key=None, prev_parsed=None):
		"""Trace mid-playback downloaded external .srt files only when an external sub is active or changed."""
		try:
			raw = control.jsonrpc(
				'{"jsonrpc":"2.0","method":"Player.GetProperties",'
				'"params":{"playerid":1,"properties":["currentsubtitle","subtitleenabled"]},"id":1}'
			)
			data = jsloads(raw) if raw else {}
			props = data.get('result') or {}
			if not props.get('subtitleenabled'):
				return None, prev_sub_key, prev_parsed
			cur = props.get('currentsubtitle') or {}
			sub_key = (cur.get('index'), cur.get('language', ''), cur.get('name', ''))
			is_external = bool(cur.get('isexternal')) or ('.srt' in str(cur.get('name') or '').lower())
			changed = (prev_sub_key is not None and sub_key != prev_sub_key)
			if not (is_external or changed):
				return None, sub_key, prev_parsed
			search_dirs = []
			for candidate_dir in (
				control.transPath('special://temp/'),
				control.transPath(control.subtitlesPath) if control.subtitlesPath else '',
				self._get_kodi_custom_sub_dir(),
			):
				if candidate_dir and os.path.isdir(candidate_dir) and candidate_dir not in search_dirs:
					search_dirs.append(candidate_dir)
			min_mtime = max(float(playback_start_time or 0.0) - 2.0, 0.0)
			candidates = []
			for d in search_dirs:
				try:
					for fname in os.listdir(d):
						if not fname.lower().endswith('.srt'):
							continue
						fpath = os.path.join(d, fname)
						try:
							st = os.stat(fpath)
						except OSError:
							continue
						if st.st_size > 0 and st.st_mtime >= min_mtime:
							candidates.append((st.st_mtime, fpath))
				except OSError:
					continue
			if not candidates:
				return None, sub_key, prev_parsed
			candidates.sort(reverse=True)
			newest_mtime, newest_path = candidates[0]
			parsed_sig = (newest_path, newest_mtime)
			if parsed_sig == prev_parsed:
				return None, sub_key, prev_parsed
			text = self._read_srt_text(newest_path)
			return self._extract_playnext_from_srt_text(text, media_length), sub_key, parsed_sig
		except Exception:
			log_utils.error()
			return None, prev_sub_key, prev_parsed

	def downloadForPlayNext(self, title, year, imdb, season, episode, media_length, premiered=None,
							playback_start_time=0.0, av_started_ran=True):
		try:
			try: lang = xbmc.convertLanguage(getSetting('subtitles.lang.1'), xbmc.ISO_639_1)
			except: lang = getSetting('subtitles.lang.1')
			if not control.existsPath(control.subtitlesPath): control.makeFile(control.subtitlesPath)
			download_path = control.subtitlesPath
			min_mtime = max(float(playback_start_time or 0.0) - 2.0, 0.0)
			try:
				tempFileName = control.joinPath(download_path,'TemporarySubs.%s.srt' % lang)
				if os.path.isfile(tempFileName):
					st = os.stat(tempFileName)
					if st.st_size > 0 and (not min_mtime or st.st_mtime >= min_mtime):
						log_utils.log('downloaded subtitle file found. getting time from file.', level=log_utils.LOGDEBUG)
						text = self._read_srt_text(tempFileName)
						playnextTime = self._extract_playnext_from_srt_text(text, media_length)
						if playnextTime is None:
							log_utils.log('subtitle time not found returning default', level=log_utils.LOGDEBUG)
							return 'default'
						return playnextTime
			except:
				log_utils.error()
				return 'default'
			if getSetting('subtitles') == 'true':
				# Auto-download runs on onAVStarted() before av_started_ran flips True.
				return 'default' if av_started_ran else 'pending'
			try:
				quality = ['bluray', 'hdrip', 'brrip', 'bdrip', 'dvdrip', 'webrip', 'hdtv']

				langs = []
				langs.append(getSetting('subtitles.lang.1'))
				langs.append(getSetting('subtitles.lang.2'))

				if opensubs.Opensubs().auth():
					pass
				else:
					log_utils.log('opensubs is not authorized but is set for playnext. please authorize open subs in addon. returning default', level=log_utils.LOGDEBUG)
					return 'default'
				if not (season is None or episode is None):

					result = opensubs.Opensubs().getSubs(title, imdb, year, season, episode)
					fmt = ['hdtv']
					if not result:
						log_utils.log('no results from opensubs for title: %s imdb: %s year: %s season: %s episode: %s returning default' % (title, imdb, year, season, episode), level=log_utils.LOGDEBUG)
						return 'default'
				else:
					#movie

					result = opensubs.Opensubs().getSubs(title, imdb, year, season, episode)
					if not result: return
					try: vidPath = xbmc.Player().getPlayingFile()
					except: vidPath = ''
					fmt = re.split(r'\.|\(|\)|\[|\]|\s|\-', vidPath)
					fmt = [i.lower() for i in fmt]
					fmt = [i for i in fmt if i in quality]
				filter = []
				try: vidPath = xbmc.Player().getPlayingFile()
				except: vidPath = ''
				pFileName = unquote(os.path.basename(vidPath))
				pFileName = os.path.splitext(pFileName)[0]
				matches = []
				if result:
					for j in result:
						if season:
								if seas_ep_filter(season, episode, j['fileName'], premiered=premiered):
									j['score'] = self._subtitle_score(j, pFileName)
									matches.append(j)
						else:
							j['score'] = self._subtitle_score(j, pFileName)
							matches.append(j)
				matches.sort(key = lambda i: i['score'], reverse = True)

				filter = matches
				if not filter: return None
				
				try: lang = xbmc.convertLanguage(getSetting('subtitles.lang.1'), xbmc.ISO_639_1)
				except: lang = getSetting('subtitles.lang.1')
				filename = filter[0]['fileName']
				if self.debuglog:
					log_utils.log('downloaded subtitle=%s' % filename, level=log_utils.LOGDEBUG)

				downloadURL, downloadFileName = opensubs.Opensubs().downloadSubs(filter[0]['fileID'], filter[0]['fileName'])
				if not downloadURL or not downloadFileName:
					return 'default'
				subtitle = control.transPath(download_path)
				
				def find(pattern, path):
					result = []
					for root, dirs, files in os.walk(path):
						for name in files:
							if fnmatch.fnmatch(name, pattern):
								result.append(os.path.join(root, name))
					return result
				def download_opensubs(downloadURL, downloadFileName):
					log_utils.log('downloading srt file from opensubs.', level=log_utils.LOGDEBUG)
					reqqqq = Request(downloadURL, headers={'User-Agent' : "Magic Browser"})
					with urlopen(reqqqq, timeout=15) as http_response:
						raw = http_response.read()
					try:
						response = raw.decode('utf-8-sig')
					except UnicodeDecodeError:
						try:
							response = raw.decode('cp1252')
						except UnicodeDecodeError:
							response = raw.decode('utf-8', errors='replace')
					log_utils.log('built http_response opensubs.', level=log_utils.LOGDEBUG)
					srtFile = os.path.join(download_path, downloadFileName+'.srt')
					with open(srtFile, 'w', encoding='utf-8') as f_out:
						log_utils.log('opened file %s' % srtFile, level=log_utils.LOGDEBUG)
						f_out.write(response)
						log_utils.log('wrote to file.', level=log_utils.LOGDEBUG)
				from resources.lib.modules import tools
				tools.delete_all_subs()
				download_opensubs(downloadURL, downloadFileName)
				subtitles = find('*.srt', subtitle)
				if not subtitles:
					return 'default'
				subtitle_matches = []
				if len(subtitles) > 1:
					if season:
						for count, i in enumerate(subtitles):
							sFileName = unquote(os.path.basename(i))
							sFileName = os.path.splitext(sFileName)[0]
							if seas_ep_filter(season, episode, sFileName.lower(), premiered=premiered):
								seq = SequenceMatcher(None, pFileName.lower(), sFileName.lower())
								subtitle_matches.append({'fullPath': subtitles[count], 'matchRatio': seq.ratio()})
					else:
						for count, i in enumerate(subtitles):
							sFileName = unquote(os.path.basename(i))
							sFileName = os.path.splitext(sFileName)[0]
							seq = SequenceMatcher(None, pFileName.lower(), sFileName.lower())
							subtitle_matches.append({'fullPath': subtitles[count], 'matchRatio': seq.ratio()})
					if not subtitle_matches:
						return 'default'
					subtitle_matches.sort(key = lambda i: i['matchRatio'], reverse = True)
					subtitles = subtitle_matches[0]['fullPath']
				else:
					subtitles = subtitles[0]
				tempFileName = control.joinPath(download_path,'TemporarySubs2.%s.srt' % lang)
				tmpWriteName = tempFileName + '.tmp'
				with open(subtitles, 'rb') as f_src:
					raw_sub = f_src.read()
				with open(tmpWriteName, 'wb') as f_dst:
					f_dst.write(raw_sub)
				os.replace(tmpWriteName, tempFileName)
				text = self._read_srt_text(tempFileName)
				playnextTime = self._extract_playnext_from_srt_text(text, media_length)
				if playnextTime is None:
					playnextTime = 'default'
				log_utils.log('Playnext Returning %s for time.' % playnextTime, level=log_utils.LOGDEBUG)
				return playnextTime
			except:
				log_utils.error()
				return 'default'
		except:
			log_utils.error()
			return 'default'


from resources.lib.modules.bookmarks import Bookmarks

