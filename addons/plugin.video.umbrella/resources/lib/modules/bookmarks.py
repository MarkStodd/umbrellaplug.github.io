# -*- coding: utf-8 -*-
"""
	Umbrella Add-on — Lightweight Bookmarks helper extracted from player.py
	so movie/episode directory views don't cold-import the full playback engine.
"""

from hashlib import md5
from sqlite3 import dbapi2 as database
from resources.lib.modules import control
from resources.lib.modules.playback_progress import MIN_RESUME_PERCENT as _MIN_SCROBBLE_PERCENT
from resources.lib.modules.lazy_modules import (
	trakt, simkl, mdblist, customtrakt, floppy, scrob, punchplay,
	traktsync, simklsync,
)

getLS = control.lang
getSetting = control.setting

# Non-zero offset returned when a percent resume point exists but meta has no
# runtime. It only marks that a resume is pending; Player._seek_resume seeks to
# resume_percent of the file's real length.
_RESUME_BY_PERCENT = 1.0


class Bookmarks:
	def __init__(self):
		self.debuglog = control.setting('debug.enabled') == 'true' and control.setting('debug.level') == '1'
		self.traktCredentials = trakt.getTraktCredentialsInfo()
		self.simklCredentials = simkl.getSimKLCredentialsInfo()
		self.mdblistCredentials = mdblist.getMDBListCredentialsInfo()
		self.customCredentials = customtrakt.getCustomCredentialsInfo()
		self.floppyCredentials = floppy.getFloppyCredentialsInfo()
		self.scrobCredentials = scrob.getScrobCredentialsInfo()
		self.punchplayCredentials = punchplay.getPunchPlayCredentialsInfo()
		self.custom_rewatch = False
		self._trakt_bm_map = None

	@staticmethod
	def _norm_se_key(val):
		if val is None:
			return ''
		s = str(val).strip()
		return str(int(s)) if s.isdigit() else s

	def preload_trakt_bookmarks(self, ret_type='episodes'):
		"""Preload all Trakt bookmarks of ret_type in 1 SQLite query for O(1) lookups in directory loops."""
		try:
			if not self.traktCredentials or getSetting('bookmarks') != 'true' or getSetting('scrobble.source') != '1':
				return
			rows = traktsync.fetch_bookmarks('', ret_all=True, ret_type=ret_type)
			if not isinstance(rows, list):
				return
			bm_map = {}
			for r in rows:
				if not isinstance(r, dict): continue
				prog = r.get('progress')
				if prog is None: continue
				if ret_type == 'movies':
					imdb = str(r.get('imdb') or '')
					tmdb = str(r.get('tmdb') or '')
					if imdb and tmdb: bm_map[('m_it', imdb, tmdb)] = prog
					if imdb: bm_map[('m_i', imdb)] = prog
				else:
					imdb = str(r.get('imdb') or '')
					tvdb = str(r.get('tvdb') or '')
					s = self._norm_se_key(r.get('season'))
					e = self._norm_se_key(r.get('episode'))
					if imdb and tvdb: bm_map[('e_it', imdb, tvdb, s, e)] = prog
					if tvdb: bm_map[('e_t', tvdb, s, e)] = prog
			self._trakt_bm_map = bm_map
		except Exception:
			self._trakt_bm_map = None

	def _lookup_preloaded_trakt_bookmark(self, imdb, tmdb, tvdb, season, episode):
		bm = self._trakt_bm_map
		if bm is None:
			return None
		is_episode = (episode is not None and str(episode) != '')
		if not is_episode:
			imdb_s, tmdb_s = str(imdb or ''), str(tmdb or '')
			if imdb_s and tmdb_s and ('m_it', imdb_s, tmdb_s) in bm:
				return bm[('m_it', imdb_s, tmdb_s)]
			if imdb_s and ('m_i', imdb_s) in bm:
				return bm[('m_i', imdb_s)]
			return '0'
		if tmdb:
			try:
				from resources.lib.modules import episode_mapping
				if episode_mapping.supported(tmdb):
					return None # fall back to fetch_bookmarks for anthology/mapped episode translation
			except Exception:
				pass
		imdb_s, tvdb_s = str(imdb or ''), str(tvdb or '')
		s_s, e_s = self._norm_se_key(season), self._norm_se_key(episode)
		if imdb_s and tvdb_s and ('e_it', imdb_s, tvdb_s, s_s, e_s) in bm:
			return bm[('e_it', imdb_s, tvdb_s, s_s, e_s)]
		if tvdb_s and ('e_t', tvdb_s, s_s, e_s) in bm:
			return bm[('e_t', tvdb_s, s_s, e_s)]
		return '0'

	@staticmethod
	def _runtime_seconds(runtime):
		"""Runtime in seconds as a float, or None when it is missing or not a number.

		Callers pass ints, floats, numeric strings ('6120', '6120.0') or None/'None'
		(TMDb sometimes returns None as a string)."""
		try:
			value = float(runtime)
			return value if value > 0 else None
		except (TypeError, ValueError):
			return None

	def _percent_offset(self, progress, runtime_s, ck, name):
		"""Turn a percent resume point into (offset, display_offset).

		runtime_s is only an estimate: playback recomputes the position from
		resume_percent and the file's real length (see Player._seek_resume), so a
		missing runtime must not drop the resume point. Lists (ck=True) divide the
		result by their own runtime, so without one there is nothing to return."""
		self.resume_percent = progress
		if runtime_s: return (progress / 100) * runtime_s, (progress / 100) * runtime_s
		from resources.lib.modules import log_utils
		log_utils.log('Bookmarks: no runtime for %s; resuming at %.1f%% using the file length' % (name, progress), level=log_utils.LOGDEBUG)
		if ck: return None, None
		return _RESUME_BY_PERCENT, None

	def get(self, name, imdb=None, tmdb=None, tvdb=None, season=None, episode=None, year='0', runtime=None, ck=False, kodi_resume=None):
		self.trakt_resume_percent = None
		self.mdblist_resume_percent = None
		self.resume_percent = None
		markwatched_percentage = int(getSetting('markwatched.percent')) or 85
		offset = '0'
		display_offset = None
		progress = None
		scrobbble = 'Local Bookmark'
		punchplay_paused_at = None
		if getSetting('bookmarks') != 'true': return offset
		runtime_s = self._runtime_seconds(runtime)
		resume_source = getSetting('scrobble.source')
		if self.traktCredentials and resume_source == '1':
			scrobbble = 'Trakt Resume Point'
			try:
				preloaded = self._lookup_preloaded_trakt_bookmark(imdb, tmdb, tvdb, season, episode) if self._trakt_bm_map is not None else None
				if preloaded is not None:
					progress = float(preloaded)
				else:
					progress = float(traktsync.fetch_bookmarks(imdb, tmdb, tvdb, season, episode))
				seekable = (2 <= progress <= int(markwatched_percentage))
				if not seekable: return '0'
				# runtime vs. media_length can differ resulting in 10-30sec difference using Trakt scrobble, meta providers report runtime in full minutes
				offset, display_offset = self._percent_offset(progress, runtime_s, ck, name)
				if offset is None: return '0'
				self.trakt_resume_percent = progress
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
				return '0'
		elif self.simklCredentials and resume_source == '2':
			scrobbble = 'Simkl Resume Point'
			try:
				progress = float(simklsync.fetch_bookmarks(imdb, tmdb, tvdb, season, episode))
				seekable = (2 <= progress <= int(markwatched_percentage))
				if not seekable: return '0'
				offset, display_offset = self._percent_offset(progress, runtime_s, ck, name)
				if offset is None: return '0'
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
				return '0'
		elif self.mdblistCredentials and resume_source == '3':
			scrobbble = 'MDBList Resume Point'
			try:
				from resources.lib.database import mdbsync
				progress = float(mdbsync.fetch_bookmarks(imdb, tmdb, tvdb, season, episode))
				seekable = (2 <= progress <= int(markwatched_percentage))
				if not seekable: return '0'
				offset, display_offset = self._percent_offset(progress, runtime_s, ck, name)
				if offset is None: return '0'
				self.mdblist_resume_percent = progress
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
				return '0'
		elif self.customCredentials and resume_source == '4':
			scrobbble = '%s Resume Point' % customtrakt.getCustomServiceName()
			try:
				from resources.lib.database import customtraktsync
				if episode and customtraktsync.is_watched_episode(imdb, tmdb, tvdb, season, episode):
					# Clear progress from the completed watch and start a distinct rewatch cycle.
					customtraktsync.delete_bookmark(imdb, tvdb or '', season, episode, tmdb=tmdb)
					self.custom_rewatch = True
					return '0'
				progress = float(customtraktsync.fetch_bookmarks(imdb, tmdb, tvdb, season, episode))
				# A custom-server rewatch may be stopped very early. Any real progress
				# belongs to the new watch cycle and must remain resumable.
				seekable = (_MIN_SCROBBLE_PERCENT <= progress < int(markwatched_percentage))
				if not seekable: return '0'
				offset, display_offset = self._percent_offset(progress, runtime_s, ck, name)
				if offset is None: return '0'
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
				return '0'
		elif self.floppyCredentials and resume_source == '5':
			scrobbble = 'Floppy Resume Point'
			try:
				from resources.lib.database import floppysync
				progress = float(floppysync.fetch_bookmarks(imdb, tmdb, tvdb, season, episode))
				seekable = (2 <= progress <= int(markwatched_percentage))
				if not seekable: return '0'
				offset, display_offset = self._percent_offset(progress, runtime_s, ck, name)
				if offset is None: return '0'
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
				return '0'
		elif self.scrobCredentials and resume_source == '6':
			scrobbble = 'Scrob Resume Point'
			try:
				from resources.lib.database import scrobsync
				progress = float(scrobsync.fetch_bookmarks(imdb, tmdb, tvdb, season, episode))
				if progress <= 0:
					progress = float(scrob.get_resume_percent(tmdb, season=season, episode=episode) or 0)
				seekable = (2 <= progress <= int(markwatched_percentage))
				if not seekable: return '0'
				offset, display_offset = self._percent_offset(progress, runtime_s, ck, name)
				if offset is None: return '0'
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
				return '0'
		elif self.punchplayCredentials and resume_source == '7':
			scrobbble = 'PunchPlay Resume Point'
			try:
				item = punchplay.get_resume_item(tmdb, season, episode)
				if not item: return '0'
				progress = item['progress_percent'] * 100
				punchplay_paused_at = item.get('watched_at')
				display_offset = item['position_seconds']
				offset = display_offset
				seekable = (2 <= progress <= int(markwatched_percentage))
				if not seekable: return '0'
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
				return '0'
		else:
			dbcon = None
			dbcur = None
			try:
				dbcon = database.connect(control.bookmarksFile)
				dbcur = dbcon.cursor()
				dbcur.execute('''CREATE TABLE IF NOT EXISTS bookmark (idFile TEXT, timeInSeconds TEXT, Name TEXT, year TEXT, UNIQUE(idFile));''')
				if not year or year == 'None': return offset
				years = [str(year), str(int(year)+1), str(int(year)-1)]
				_ph = ','.join('?' * len(years))
				match = dbcur.execute('SELECT * FROM bookmark WHERE Name=? AND year IN (%s)' % _ph, [name] + years).fetchone() # helps fix random cases where trakt and imdb, or tvdb, differ by a year for eps
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
				return offset
			finally:
				try:
					if dbcur: dbcur.close()
				except: pass
				try:
					if dbcon: dbcon.close()
				except: pass
			if not match: return offset
			#offset = str(match[1])
			#changed to correct issue with resumes.
			offset = float(match[1])
			display_offset = offset
		if offset not in ('0', 0) and self._resume_superseded(resume_source, imdb, tmdb, tvdb, season, episode, punchplay_paused_at):
			# Watched (on any service) after this pause: the item was finished, so there is
			# nothing to resume and no progress to show.
			return '0'
		if ck: return offset
		# resume:true is an explicit request to resume (PlayMedia(url,resume),
		# Player.Open with resume). resume:false carries no choice: Kodi sends it for
		# every normal click, widgets, info dialogs and skin helpers (verified on
		# Kodi 21.3 even after "Resume" in Kodi's own menu), so Umbrella's own
		# auto-resume/prompt setting decides. The prompt is the only one shown
		# because list items give Kodi no resume point (see control.set_info).
		if kodi_resume is True: return offset
		if display_offset is None: # runtime unknown: show the saved percentage instead of a guessed time
			label = '%d%%' % round(progress)
		else:
			minutes, seconds = divmod(display_offset, 60)
			hours, minutes = divmod(minutes, 60)
			label = '%02d:%02d:%02d' % (hours, minutes, seconds)
		label = getLS(32502) % label
		if getSetting('bookmarks.auto') == 'false':
			select = control.yesnocustomDialog(label, scrobbble, '', str(name), 'Cancel Playback', getLS(32503), getLS(32501))
			if select == 1: offset = '0'
			elif select == -1 or select == 2: offset = '-1'
		return offset

	def _resume_superseded(self, resume_source, imdb, tmdb, tvdb, season, episode, punchplay_paused_at=None):
		try:
			from resources.lib.modules import resume_superseded
			if resume_source == '7':
				return resume_superseded.superseded(punchplay_paused_at, imdb, tmdb, tvdb, season, episode)
			db_path = {'1': control.traktSyncFile, '2': control.simKLSyncFile, '3': control.mdbSyncFile, '4': control.customTraktSyncFile,
				'5': control.floppySyncFile, '6': control.scrobSyncFile}.get(resume_source)
			return bool(db_path) and resume_superseded.bookmark_superseded(db_path, imdb, tmdb, tvdb, season, episode)
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
			return False

	def reset(self, current_time, media_length, name, year='0'):
		try:
			from resources.lib.database.cache import clear_local_bookmarks
			markwatched_percentage = int(getSetting('markwatched.percent')) or 85
			clear_local_bookmarks() # clear all umbrella bookmarks from kodi database
			if getSetting('bookmarks') != 'true' or media_length == 0 or current_time == 0: return
			timeInSeconds = str(current_time)
			seekable = (int(current_time) > 180 and (current_time / media_length) < (abs(float(markwatched_percentage) / 100)))
			idFile = md5()
			try: [idFile.update(str(i)) for i in name]
			except: [idFile.update(str(i).encode('utf-8')) for i in name]
			try: [idFile.update(str(i)) for i in year]
			except: [idFile.update(str(i).encode('utf-8')) for i in year]
			idFile = str(idFile.hexdigest())
			control.makeFile(control.dataPath)
			dbcon = database.connect(control.bookmarksFile)
			dbcur = dbcon.cursor()
			try:
				dbcur.execute('''CREATE TABLE IF NOT EXISTS bookmark (idFile TEXT, timeInSeconds TEXT, Name TEXT, year TEXT, UNIQUE(idFile));''')
				years = [str(year), str(int(year) + 1), str(int(year) - 1)]
				_ph = ','.join('?' * len(years))
				dbcur.execute('DELETE FROM bookmark WHERE Name=? AND year IN (%s)' % _ph, [name] + years) #helps fix random cases where trakt and imdb, or tvdb, differ by a year for eps
				if seekable:
					dbcur.execute('''INSERT INTO bookmark Values (?, ?, ?, ?)''', (idFile, timeInSeconds, name, year))
					minutes, seconds = divmod(float(timeInSeconds), 60)
					hours, minutes = divmod(minutes, 60)
					label = ('%02d:%02d:%02d' % (hours, minutes, seconds))
					message = getLS(32660)
					if getSetting('localnotify') == 'true':
						control.notification(title=name, message=message + '(' + label + ')')
				dbcur.connection.commit()
			finally:
				try: dbcur.close()
				except: pass
				try: dbcon.close()
				except: pass
		except:
			from resources.lib.modules import log_utils
			log_utils.error()

	def set_scrobble(self, current_time, media_length, media_type, imdb='', tmdb='', tvdb='', season='', episode='', service='trakt', title='', tvshowtitle='', year='0', already_watched=False, completed=False):
		# Ensure season and episode are not None
		season = season if season is not None else ''
		episode = episode if episode is not None else ''
		try:
			from resources.lib.modules import log_utils
			markwatched_percentage = int(getSetting('markwatched.percent')) or 85
			# Closing the remote session must also work before Kodi reports a duration.
			percent = float(current_time / media_length) * 100 if media_length > 0 else 0
			seekable = (int(current_time) > 180 and (percent < int(markwatched_percentage)))
			# Always close active sessions, even below the local three-minute bookmark threshold.
			# Skip scrobble API call if item was already marked watched during playback (avoids duplicate submission)
			skip_scrobble = already_watched and percent >= int(markwatched_percentage)
			# Stopped right after starting: close the session but never leave a resume point.
			too_early = percent < _MIN_SCROBBLE_PERCENT and not completed
			if too_early and getSetting('debug.level') == '1':
				log_utils.log('set_scrobble: %s stopped at %.2f%% (below %s%%), no resume point saved' % (service, percent, _MIN_SCROBBLE_PERCENT), level=log_utils.LOGDEBUG)
			if service == 'simkl':
				if not skip_scrobble and not too_early:
					simkl.scrobbleMovie(title, year, imdb, tmdb, percent) if media_type == 'movie' else simkl.scrobbleEpisode(tvshowtitle or title, year, imdb, tmdb, tvdb, season, episode, percent)
				if percent >= int(markwatched_percentage):
					# Capture the local ID before the remote delete. Completion remains
					# authoritative when Simkl already removed the playback entry.
					resume_info = simklsync.fetch_bookmarks(imdb, tmdb, tvdb, season, episode, ret_type='resume_info')
					simkl.scrobbleReset(imdb, tmdb, tvdb, season, episode, refresh=False)
					if resume_info != '0': simklsync.delete_bookmark(resume_info[1])
			elif service == 'mdblist':
				# Do not create a new pause bookmark immediately before clearing a
				# completed item. If the subsequent clear is delayed or fails, that
				# final pause point is synced back and leaves the episode in progress.
				if too_early:
					# MDBList keeps the started session open and later saves it as paused progress.
					mdblist._clear_scrobble_session('movie' if media_type == 'movie' else 'episode', imdb, tmdb, tvdb, season, episode)
					from resources.lib.database import mdbsync
					if media_type == 'movie': mdbsync.delete_bookmark(imdb, '', '', '', tmdb=tmdb)
					else: mdbsync.delete_bookmark(imdb, str(tvdb or ''), season, episode, tmdb=tmdb)
				elif not skip_scrobble and percent < markwatched_percentage:
					mdblist.scrobbleMovie(title, year, imdb, tmdb, percent) if media_type == 'movie' else mdblist.scrobbleEpisode(tvshowtitle or title, year, imdb, tmdb, tvdb, season, episode, percent)
				if percent >= int(markwatched_percentage): mdblist.scrobbleReset(imdb, tmdb, tvdb, season, episode, refresh=False, already_watched=skip_scrobble, completed=True)
			elif service == 'custom':
				if not skip_scrobble and not too_early:
					customtrakt.scrobbleMovie(imdb, tmdb, percent) if media_type == 'movie' else customtrakt.scrobbleEpisode(imdb, tmdb, tvdb, season, episode, percent)
				if percent >= int(markwatched_percentage):
					customtrakt.scrobbleReset(imdb, tmdb, tvdb, season, episode, refresh=False)
			elif service == 'floppy':
				completed = bool(completed) or percent >= 90
				if getSetting('debug.level') == '1':
					log_utils.log('FLOPPY: set_scrobble stop gate — percent=%.2f current_time=%s media_length=%s seekable=%s completed=%s skip_scrobble=%s' % (percent, current_time, media_length, seekable, completed, skip_scrobble), level=log_utils.LOGDEBUG)
				floppy.scrobbleStopMovie(imdb, tmdb, percent, completed=completed, current_time=current_time, total_time=media_length, already_watched=skip_scrobble) if media_type == 'movie' else floppy.scrobbleStopEpisode(imdb, tmdb, tvdb, season, episode, percent, completed=completed, current_time=current_time, total_time=media_length, already_watched=skip_scrobble)
				if completed:
					floppy.scrobbleReset(imdb, tmdb, tvdb, season, episode, refresh=False, remote=False)
				elif percent < _MIN_SCROBBLE_PERCENT:
					# The stop closes the live session; drop the near-zero position it stored.
					floppy.removePlaybackProgress(imdb, tmdb, tvdb, season, episode)
					floppy.scrobbleReset(imdb, tmdb, tvdb, season, episode, refresh=False, remote=False)
			elif service == 'scrob':
				completed = percent >= int(markwatched_percentage)
				if getSetting('debug.level') == '1':
					log_utils.log('SCROB: set_scrobble stop gate — percent=%.2f current_time=%s media_length=%s seekable=%s completed=%s skip_scrobble=%s' % (percent, current_time, media_length, seekable, completed, skip_scrobble), level=log_utils.LOGDEBUG)
				scrob.scrobbleStopMovie(imdb, tmdb, percent, completed=completed, current_time=current_time, total_time=media_length, already_watched=skip_scrobble) if media_type == 'movie' else scrob.scrobbleStopEpisode(imdb, tmdb, tvdb, season, episode, percent, completed=completed, current_time=current_time, total_time=media_length, already_watched=skip_scrobble)
				if percent >= int(markwatched_percentage):
					scrob.scrobbleReset(imdb, tmdb, tvdb, season, episode, refresh=False, remote=False)
				elif too_early:
					scrob.removePlaybackProgress(imdb, tmdb, tvdb, season, episode)
					scrob.scrobbleReset(imdb, tmdb, tvdb, season, episode, refresh=False, remote=False)
			elif service == 'punchplay':
				completed = percent >= int(markwatched_percentage)
				if media_type == 'movie':
					punchplay.scrobbleStopMovie(imdb, tmdb, percent, completed=completed, current_time=current_time, total_time=media_length)
				else:
					punchplay.scrobbleStopEpisode(imdb, tmdb, tvdb, season, episode, percent, completed=completed, current_time=current_time, total_time=media_length)
				if not completed and percent < _MIN_SCROBBLE_PERCENT:
					punchplay.scrobbleReset(imdb, tmdb, tvdb, None if media_type == 'movie' else season, None if media_type == 'movie' else episode, refresh=False)
			else:
				if percent >= int(markwatched_percentage):
					if not already_watched:
						ok = bool(
							trakt.markMovieAsWatched(imdb) if media_type == 'movie'
							else trakt.markEpisodeAsWatched(imdb, tvdb, season, episode)
						)
						if ok:
							if media_type == 'movie': trakt.update_syncMovies(imdb)
							else: trakt.cachesyncTV(imdb, tvdb)
						else:
							if media_type == 'movie': trakt.update_syncMovies(imdb)
							else: trakt.optimistic_patch_tv('episode', imdb, tvdb, season=season, episode=episode, watched=True)
							from resources.lib.database import trakt_queue as _tq
							_tq.enqueue(
								'watch', media_type, imdb=imdb, tvdb=tvdb, tmdb=tmdb,
								season=season if media_type == 'episode' else None,
								episode=episode if media_type == 'episode' else None,
								progress=percent, name=title, notify=False
							)
					trakt.scrobbleReset(imdb, tmdb, tvdb, season, episode, refresh=False)
					# Completion is authoritative even if Trakt already removed the remote
					# playback entry and DELETE therefore did not return 204. Never retain
					# a stale local resume point for a completed item.
					if media_type == 'movie':
						item = {'type': 'movie', 'movie': {'ids': {'imdb': imdb}}}
					else:
						item = {'type': 'episode', 'episode': {'season': season, 'number': episode},
								'show': {'ids': {'imdb': imdb, 'tvdb': tvdb, 'tmdb': tmdb}}}
					traktsync.delete_bookmark([item])
				elif not skip_scrobble and not too_early:
					ok = bool(
						trakt.scrobbleMovie(imdb, tmdb, percent) if media_type == 'movie'
						else trakt.scrobbleEpisode(imdb, tmdb, tvdb, season, episode, percent)
					)
					if not ok:
						from resources.lib.database import trakt_queue as _tq
						_tq.enqueue(
							'scrobble_pause', media_type, imdb=imdb, tvdb=tvdb, tmdb=tmdb,
							season=season if media_type == 'episode' else None,
							episode=episode if media_type == 'episode' else None,
							progress=percent, name=title, notify=False
						)
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
