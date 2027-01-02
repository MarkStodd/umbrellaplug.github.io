# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""

from resources.lib.modules import control, log_utils
control.migrate_service_settings()
from sys import version_info, platform as sys_platform
from threading import Thread
import time
from datetime import timedelta
window = control.homeWindow
pythonVersion = '{}.{}.{}'.format(version_info[0], version_info[1], version_info[2])
plugin = 'plugin://plugin.video.umbrella/'
LOGINFO = log_utils.LOGINFO
LOGDEBUG = log_utils.LOGDEBUG

properties = [
	'context.umbrella.settings',
	'context.umbrella.addtoLibrary',
	'context.umbrella.addtoFavourite',
	'context.umbrella.artworkCustomize',
	'context.umbrella.playTrailer',
	'context.umbrella.playTrailerSelect',
	'context.umbrella.traktManager',
	'context.umbrella.mdblistManager',
	'context.umbrella.simklManager',
	'context.umbrella.customManager',
	'context.umbrella.floppyManager',
	'context.umbrella.scrobManager',
	'context.umbrella.punchplayManager',
	'context.umbrella.tmdbListManager',
	'context.umbrella.tmdbWatchlist',
	'context.umbrella.clearProviders',
	'context.umbrella.clearBookmark',
	'context.umbrella.rescrape',
	'context.umbrella.playFromHere',
	'context.umbrella.autoPlay',
	'context.umbrella.sourceSelect',
	'context.umbrella.findSimilar',
	'context.umbrella.browseSeries',
	'context.umbrella.browseEpisodes',
	'context.umbrella.libMdblistManager',
	'context.umbrella.addLibtoFavourite']

class CheckSettingsFile:
	def run(self):
		try:
			control.log('[ plugin.video.umbrella ]  CheckSettingsFile Service Starting...', LOGINFO)
			profile_dir = control.dataPath
			if not control.existsPath(profile_dir):
				success = control.makeDirs(profile_dir)
				if success: control.log('%s : created successfully' % profile_dir, LOGINFO)
			else: control.log('%s : already exists' % profile_dir, LOGINFO)
			settings_xml = control.joinPath(profile_dir, 'settings.xml')
			if not control.existsPath(settings_xml):
				# Initialize both service selectors and their labels for a new profile.
				control.clear_settings_cache_properties()
				control.setSetting('indicators.alt', '0')
				control.setSetting('indicators', 'Local')
				control.setSetting('scrobble.source', '0')
				control.setSetting('scrobble', 'Local')
				control.setSetting('trakt.message2', '')
				control.log('%s : created successfully' % settings_xml, LOGINFO)
			else:
				control.log('%s : already exists' % settings_xml, LOGINFO)
				if not window.getProperty('umbrella_settings'):
					control.clear_settings_cache_properties()
			return control.log('[ plugin.video.umbrella ]  Finished CheckSettingsFile Service', LOGINFO)
		except Exception:
			log_utils.error()

class SettingsMonitor(control.monitor_class):
	def __init__ (self):
		control.monitor_class.__init__(self)
		control.refresh_playAction()
		control.refresh_libPath()
		window.setProperty('umbrella.debug.reversed', str(control.setting('debug.reversed')))
		window.setProperty('umbrella.updateSettings', 'true')
		for id in properties:
			if control.setting(id) == 'true':
				window.setProperty(id, 'true')
				#xbmc.log('[ plugin.video.umbrella.context ]  menu item enabled: {0}'.format(id), LOGINFO)
			else:
				window.clearProperty(id)
		control.log('[ plugin.video.umbrella ]  Settings Monitor Service Starting...', LOGINFO)

	def onSettingsChanged(self):
		if window.getProperty('umbrella.updateSettings') != 'true':
			return control.log('[ plugin.video.umbrella ]  Settings Monitor is off.', LOGINFO)
		window.setProperty('umbrella.updateSettings','false')

		try:
			control.clear_settings_cache_properties() # Kodi callback when the addon settings are changed
		except Exception:
			control.log('[ plugin.video.umbrella ]  Exception clearing settings property...', LOGDEBUG)

		try:
			control.refresh_playAction()
		except Exception:
			control.log('[ plugin.video.umbrella ]  Exception making refreshing playAction...', LOGDEBUG)
		try:
			control.refresh_libPath()
		except Exception:
			control.log('[ plugin.video.umbrella ]  Exception refreshing libpath...', LOGDEBUG)
		#try:
			#control.checkPlayNextEpisodes()
		#except:
			#control.log('[ plugin.video.umbrella ]  Exception checking playnext episodes...', LOGDEBUG)
		try:
			control.refresh_debugReversed()
		except Exception:
			control.log('[ plugin.video.umbrella ]  Exception checking debug reversed', LOGDEBUG)
		try:
			control.setContextColors()
		except Exception:
			control.log('[ plugin.video.umbrella ]  Exception setting context colors...', LOGDEBUG)
		try:
			control.checkModules()
		except Exception:
			control.log('[ plugin.video.umbrella ]  Exception checking modules...', LOGDEBUG)
		try:
			control.sleep(50)
			control.make_settings_dict()
			window.setProperty('umbrella.updateSettings','true')
		except Exception:
			control.log('[ plugin.video.umbrella ]  Exception making settings dict...', LOGDEBUG)
		try:
			for id in properties:
				if control.setting(id) == 'true':
					window.setProperty(id, 'true')
				else:
					window.clearProperty(id)
					#xbmc.log('[ plugin.video.umbrella.context ]  menu item disabled: {0}'.format(id), LOGINFO)
		except Exception:
			log_utils.error()

class SyncMyAccounts:
	def run(self):
		control.log('[ plugin.video.umbrella ]  Sync Accounts with Scraper Starting...', LOGINFO)
		control.syncAccounts()
		return control.log('[ plugin.video.umbrella ]  Finished Sync with Scraper', LOGINFO)

class SyncMovieLibrary:
	def run(self):
		if control.setting('library.cachesimilar') == 'true':
			control.log('[ plugin.video.umbrella ]  Sync Library Movies with Umbrella...', LOGINFO)
			from resources.lib.modules import library
			library.lib_tools().cacheLibraryforSimilar() 
			return control.log('[ plugin.video.umbrella ]  Sync Library Movies with Umbrella Done', LOGINFO)
		else:
			return

class checkAutoStart:
	def run(self):
		control.log('[ plugin.video.umbrella ]  Checking for AutoStart....', LOGINFO)
		if control.setting('umbrella.autostart') == 'true': 
			control.execute('RunAddon(plugin.video.umbrella)')
		return control.log('[ plugin.video.umbrella ]  Finished AutoStart Check', LOGINFO)


class ReuseLanguageInvokerCheck:
	def run(self):
		control.log('[ plugin.video.umbrella ]  ReuseLanguageInvokerCheck Service Starting...', LOGINFO)
		try:
			import xml.etree.ElementTree as ET
			addon_xml = control.joinPath(control.addonPath('plugin.video.umbrella'), 'addon.xml')
			tree = ET.parse(addon_xml)
			root = tree.getroot()
			current_addon_setting = control.setting('reuse.languageinvoker')
			try: current_xml_setting = [str(i.text) for i in root.iter('reuselanguageinvoker')][0]
			except Exception: return control.log('[ plugin.video.umbrella ]  ReuseLanguageInvokerCheck failed to get settings.xml value', LOGINFO)
			if current_addon_setting == '':
				current_addon_setting = current_xml_setting
				control.setSetting('reuse.languageinvoker', current_addon_setting)
			if current_xml_setting == current_addon_setting:
				return control.log('[ plugin.video.umbrella ]  ReuseLanguageInvokerCheck Service Finished', LOGINFO)
			for item in root.iter('reuselanguageinvoker'):
				item.text = current_addon_setting
			# Updates replace the manifest. Restore the saved preference silently;
			# Kodi can pick it up on its next normal restart without a profile reload.
			tree.write(addon_xml, encoding='utf-8')
			control.log('[ plugin.video.umbrella ]  ReuseLanguageInvokerCheck restored saved preference: %s' % current_addon_setting, LOGINFO)
			return
		except Exception:
			log_utils.error()

class AddonCheckUpdate:
	def run(self):
		control.log('[ plugin.video.umbrella ]  Addon checking available updates', LOGINFO)
		try:
			import re
			import requests
			local_version = control.getUmbrellaVersion()
			repo_xml = requests.get('https://raw.githubusercontent.com/MarkStodd/umbrellaplug.github.io/master/zips/addons.xml', timeout=10)
			if not repo_xml.status_code == 200:
				return control.log('[ plugin.video.umbrella ]  Could not connect to remote repo XML: status code = %s' % repo_xml.status_code, LOGINFO)
			matches = re.findall(r'<addon\b[^>]*\bid="plugin\.video\.umbrella"[^>]*\bversion="([0-9]+(?:\.[0-9]+)*)"', repo_xml.text)
			if not matches:
				return control.log('[ plugin.video.umbrella ]  Could not parse plugin.video.umbrella version from remote repo XML', LOGINFO)
			repo_version = matches[0]
			def check_version_numbers(current, new): # Compares version numbers and return True if github version is newer
				cur_parts = [int(x) for x in str(current).split('.') if x.isdigit()]
				new_parts = [int(x) for x in str(new).split('.') if x.isdigit()]
				max_len = max(len(cur_parts), len(new_parts))
				cur_parts.extend([0] * (max_len - len(cur_parts)))
				new_parts.extend([0] * (max_len - len(new_parts)))
				return new_parts > cur_parts
			if check_version_numbers(local_version, repo_version):
				while control.condVisibility('Library.IsScanningVideo'):
					control.sleep(10000)
				control.log('[ plugin.video.umbrella ]  A newer version is available. Installed Version: v%s, Repo Version: v%s' % (local_version, repo_version), LOGINFO)
				control.notification(message=control.lang(35523) % repo_version)
			return control.log('[ plugin.video.umbrella ]  Addon update check complete', LOGINFO)
		except Exception:
			log_utils.error()

class VersionIsUpdateCheck:
	def run(self):
		try:
			from resources.lib.database import cache
			isUpdate = False
			oldVersion, isUpdate = cache.update_cache_version()

			if isUpdate:
				window.setProperty('umbrella.updated', 'true')
				curVersion = control.getUmbrellaVersion()
				clearDB_version = '6.7.68' # set to desired version to force any db clearing needed
				do_cacheClear = (int(oldVersion.replace('.', '')) < int(clearDB_version.replace('.', '')) <= int(curVersion.replace('.', '')))
				if do_cacheClear:
					clr_fanarttv = False
					cache.clrCache_version_update(clr_providers=True, clr_metacache=False, clr_cache=False, clr_search=False, clr_bookmarks=False)
					from resources.lib.database import traktsync
					clr_traktSync = {'bookmarks': False, 'hiddenProgress': True, 'liked_lists': False, 'movies_collection': False, 'movies_watchlist': False, 'popular_lists': False,
											'public_lists': False, 'shows_collection': False, 'shows_watchlist': False, 'trending_lists': False, 'user_lists': False, 'watched': False}
					cleared = traktsync.delete_tables(clr_traktSync)
					from resources.lib.database import simklsync
					clr_simklsync = {'movies_plantowatch': False, 'shows_plantowatch': False, 'shows_watching': False, 'shows_hold': False, 'movies_dropped': False, 'shows_dropped': False, 'watched': False, 'movies_completed': False, 'shows_completed': False}
					cleared2 = simklsync.delete_tables(clr_simklsync)
					if cleared:
						control.notification(message='Forced traktsync clear for version update complete.')
						control.log('[ plugin.video.umbrella ]  Forced traktsync clear for version update complete.', LOGINFO)
					if cleared2:
						control.notification(message='Forced simklsync clear for version update complete.')
						control.log('[ plugin.video.umbrella ]  Forced simklsync clear for version update complete.', LOGINFO)
					if clr_fanarttv:
						from resources.lib.database import fanarttv_cache
						cleared = fanarttv_cache.cache_clear()
						control.notification(message='Forced fanarttv.db clear for version update complete.')
						control.log('[ plugin.video.umbrella ]  Forced fanarttv.db clear for version update complete.', LOGINFO)
				control.setSetting('trakt.message2', '') # force a settings write for any added settings that may have been added in new version
				control.log('[ plugin.video.umbrella ]  Forced new User Data settings.xml saved', LOGINFO)
				control.log('[ plugin.video.umbrella ]  Plugin updated to v%s' % curVersion, LOGINFO)
		except Exception:
			log_utils.error()

class SyncTraktCollection:
	def run(self):
		control.log('[ plugin.video.umbrella ]  Trakt Collection Sync Import Disabled...', LOGINFO)
		#control.log('[ plugin.video.umbrella ]  Trakt Collection Sync Starting...', LOGINFO)
		#control.execute('RunPlugin(%s?action=library_tvshowsToLibrarySilent&url=traktcollection)' % plugin)
		#control.log('[ plugin.video.umbrella ]  Trakt Collection Sync TV Shows Complete', LOGINFO)
		#control.execute('RunPlugin(%s?action=library_moviesToLibrarySilent&url=traktcollection)' % plugin)
		#control.log('[ plugin.video.umbrella ]  Trakt Collection Sync Movies Complete', LOGINFO)
		#control.log('[ plugin.video.umbrella ]  Trakt Collection Sync Complete', LOGINFO)

class LibraryService:
	def run(self):
		try:
			library_hours = float(control.setting('library.import.hours'))
		except Exception:
			library_hours = int(6)
		control.log('[ plugin.video.umbrella ]  Library Update Service Starting (Runs Every %s Hours)...' % library_hours,  LOGINFO)
		from resources.lib.modules import library
		library.lib_tools().service() # method contains control.monitor().waitForAbort() while loop every 6hrs

class SyncServices:
	def run(self):
		service_syncInterval = control.setting('background.service.syncInterval') or '15'
		control.log('[ plugin.video.umbrella ]  Account Sync Service Starting (sync check every %s minutes)...' % service_syncInterval, LOGINFO)
		# Defer heavy tools/trakt/requests/pytz imports on boot so Home widgets
		# don't fight SyncServices for CPython's GIL during cold startup.
		if control.monitor.waitForAbort(10):
			return
		#from resources.lib.modules import trakt
		#trakt.trakt_service_sync() # method contains "control.monitor().waitForAbort()" while loop every "service_syncInterval" minutes
		from resources.lib.modules import tools
		tools.services_syncs()

class TraktQueueWorker:
	def run(self):
		control.log('[ plugin.video.umbrella ]  Trakt Write Queue Worker Starting...', LOGINFO)
		from resources.lib.database import trakt_queue
		if control.monitor.waitForAbort(5):
			return
		# On fresh Kodi startup, immediately recover any leftover checkpoint from a crash/power-off.
		try:
			if not control.condVisibility('Player.HasVideo'):
				trakt_queue.recover_playback_checkpoint(ignore_age=True)
		except Exception:
			log_utils.error()
		last_dirty = ''
		last_poll = -15.0
		while not control.monitor.abortRequested():
			try:
				mono_now = time.monotonic()
				dirty = window.getProperty('umbrella.trakt_queue.dirty')
				due_poll = (mono_now - last_poll) >= 15.0
				if dirty != last_dirty or due_poll:
					last_dirty = dirty
					if due_poll:
						last_poll = mono_now
					if not control.condVisibility('Player.HasVideo'):
						trakt_queue.recover_playback_checkpoint(ignore_age=False)
					if trakt_queue.pending_count() > 0 and getTraktCredentialsInfo():
						try:
							internets = control.condVisibility('System.InternetState')
							if internets == False:
								internets = control.condVisibility('System.HasNetwork')
						except Exception:
							internets = True
						if internets:
							trakt_queue.flush_pending(monitor=control.monitor)
			except Exception:
				log_utils.error()
			if control.monitor.waitForAbort(1.0):
				break
		control.log('[ plugin.video.umbrella ]  Trakt Write Queue Worker Stopping...', LOGINFO)


class ViewSwitchWorker:
	def run(self):
		control.log('[ plugin.video.umbrella ]  View Switch Worker Starting...', LOGINFO)
		from resources.lib.modules import views
		if control.monitor.waitForAbort(1):
			return
		while not control.monitor.abortRequested():
			wait_sec = 0.25
			try:
				if views.apply_pending_view():
					wait_sec = 0.05
			except Exception:
				log_utils.error()
			if control.monitor.waitForAbort(wait_sec):
				break
		control.log('[ plugin.video.umbrella ]  View Switch Worker Stopping...', LOGINFO)


def _maybe_run_weekly_db_maintenance():
	"""Quiet weekly pruning of expired cache rows + PRAGMA optimize when truly idle (5+ min) and not playing."""
	try:
		if control.condVisibility('Player.HasVideo'):
			return
		import os, xbmc
		try:
			if xbmc.getGlobalIdleTime() < 300:
				return
		except Exception:
			pass
		now = time.time()
		last_raw = window.getProperty('umbrella.db_maint.last')
		if last_raw:
			try:
				if (now - float(last_raw)) < (7 * 86400):
					return
			except (TypeError, ValueError):
				pass
		ts_file = os.path.join(control.dataPath, 'db_maint.ts') if control.dataPath else ''
		if ts_file and os.path.isfile(ts_file):
			try:
				with open(ts_file, 'r', encoding='utf-8') as fh:
					disk_ts = float(fh.read().strip() or 0)
				if (now - disk_ts) < (7 * 86400):
					window.setProperty('umbrella.db_maint.last', str(disk_ts))
					return
			except Exception:
				pass
		maint_ok = False
		try:
			from resources.lib.database import cache as _cache_mod
			_cache_mod._last_build_prune[0] = 0.0
			_cache_mod._prune_stale_build_files(max_age_sec=86400)
		except Exception:
			pass
		import sqlite3
		from datetime import datetime
		cutoff_30d = int(now - 30 * 86400)
		cutoff_rel_src = datetime.fromtimestamp(now - 14 * 86400).strftime('%Y-%m-%d %H:%M:%S')
		for db_path, table, col in (
			(control.cacheFile, 'cache', 'date'),
			(control.metacacheFile, 'meta', 'time'),
			(control.fanarttvCacheFile, 'cache', 'date'),
			(control.providercacheFile, 'cache', 'date'),
		):
			try:
				if not db_path or not os.path.isfile(db_path):
					continue
				con = sqlite3.connect(db_path, timeout=0.5)
				try:
					cur = con.cursor()
					if cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
						cur.execute('DELETE FROM %s WHERE CAST(%s AS INTEGER) < ?' % (table, col), (cutoff_30d,))
					if db_path == control.providercacheFile and cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rel_src'").fetchone():
						cur.execute('DELETE FROM rel_src WHERE added < ?', (cutoff_rel_src,))
					if db_path == control.providercacheFile and cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pack_cache'").fetchone():
						cur.execute('DELETE FROM pack_cache WHERE updated_at < ?', (now - 14 * 86400,))
					con.execute('PRAGMA optimize')
					con.commit()
					maint_ok = True
				finally:
					con.close()
			except Exception:
				pass
		if maint_ok:
			window.setProperty('umbrella.db_maint.last', str(now))
			if ts_file:
				try:
					if not control.existsPath(control.dataPath):
						control.makeDirs(control.dataPath)
					with open(ts_file, 'w', encoding='utf-8') as fh:
						fh.write(str(now))
				except Exception:
					pass
	except Exception:
		pass


class BackgroundRefreshWorker:
	def run(self):
		control.log('[ plugin.video.umbrella ]  Background Cache Refresh Worker Starting...', LOGINFO)
		from resources.lib.database import trakt_queue
		if control.monitor.waitForAbort(2):
			return
		last_dirty = ''
		last_poll = -30.0
		wake_grace_until = 0.0
		refresh_grace_until = 0.0
		def _select_boottime():
			if hasattr(time, 'CLOCK_BOOTTIME'):
				try:
					time.clock_gettime(time.CLOCK_BOOTTIME)
					return lambda: time.clock_gettime(time.CLOCK_BOOTTIME)
				except OSError:
					pass
			return time.time

		_boottime = _select_boottime()
		while not control.monitor.abortRequested():
			try:
				mono_now = time.monotonic()
				dirty = window.getProperty('umbrella.bg_refresh.dirty')
				due_poll = (mono_now - last_poll) >= 30.0
				if dirty != last_dirty or due_poll:
					if due_poll:
						last_poll = mono_now
					try:
						internets = control.condVisibility('System.InternetState')
						if internets == False:
							internets = control.condVisibility('System.HasNetwork')
					except Exception:
						internets = True
					if internets:
						if time.monotonic() >= refresh_grace_until:
							if control.acquire_bg_gate('BackgroundRefreshWorker', max_wait=20, settle_sec=30, idle_sec=10):
								try:
									last_dirty = dirty
									trakt_queue.run_pending_refreshes(monitor=control.monitor)
								finally:
									control.release_bg_gate('BackgroundRefreshWorker')
						if due_poll and time.monotonic() >= wake_grace_until and not control.monitor.abortRequested():
							busy, _ = control.is_ui_busy_or_settling(settle_sec=30, idle_sec=10)
							if not busy:
								from resources.lib.database import scraper_health
								scraper_health.run_background_probe_tick(monitor=control.monitor)
					_maybe_run_weekly_db_maintenance()
			except Exception:
				log_utils.error()
			t_before_wait = _boottime()
			if control.monitor.waitForAbort(0.5):
				break
			gap = _boottime() - t_before_wait
			if gap > 15.0:
				wake_grace_until = time.monotonic() + 60.0
				refresh_grace_until = time.monotonic() + 15.0
				control.log('[ plugin.video.umbrella ]  BackgroundRefreshWorker wake detected (gap=%.1fs); deferring scraper probes for 60s' % gap, LOGINFO)
		control.log('[ plugin.video.umbrella ]  Background Cache Refresh Worker Stopping...', LOGINFO)

try:
	testUmbrella = False
	if control.setting('indicators') == '0':
		control.setSetting('indicators', 'Local') #fix for making this setting a string.
	_alt_map = {'0': 'Local', '1': 'Trakt', '2': 'Simkl', '3': 'MDBList', '4': 'Custom', '5': 'Floppy', '6': 'Scrob', '7': 'PunchPlay'}
	_alt_val = control.setting('indicators.alt')
	_ind_val = control.setting('indicators')
	if _alt_val in _alt_map and _ind_val != _alt_map[_alt_val]:
		control.setSetting('indicators', _alt_map[_alt_val]) # sync display label with backing integer on upgrade
	_scrobble_map = {'0': 'Local', '1': 'Trakt', '2': 'Simkl', '3': 'MDBList', '4': 'Custom', '5': 'Floppy', '6': 'Scrob', '7': 'PunchPlay'}
	_scrobble_val = control.setting('scrobble.source')
	_scrobble_disp = control.setting('scrobble')
	if _scrobble_val in _scrobble_map and _scrobble_disp != _scrobble_map[_scrobble_val]:
		control.setSetting('scrobble', _scrobble_map[_scrobble_val]) # sync display label with backing integer on upgrade
	kodiVersion = control.getKodiVersion(full=True)
	addonVersion = control.getUmbrellaVersion()
	repoVersion = 'unknown'
	repoName = 'Unknown Repo'
	for _repo_id in ('repository.umbrella.markstodd', 'repository.umbrella', 'repository.umbrellakodi'):
		try:
			repoVersion = control.addon(_repo_id).getAddonInfo('version')
			repoName = _repo_id
			break
		except Exception:
			continue

	log_utils.log('########   CURRENT Umbrella VERSIONS REPORT   ########', level=LOGINFO)
	if testUmbrella == True:
		log_utils.log('########   TEST Umbrella Version   ########', level=LOGINFO)
	log_utils.log('##   Platform: %s' % str(sys_platform), level=LOGINFO)
	log_utils.log('##   Kodi Version: %s' % str(kodiVersion), level=LOGINFO)
	log_utils.log('##   python Version: %s' % pythonVersion, level=LOGINFO)
	log_utils.log('##   plugin.video.umbrella Version: %s' % str(addonVersion), level=LOGINFO)
	log_utils.log('##   %s Version: %s' % (str(repoName), str(repoVersion)), level=LOGINFO)
	log_utils.log('######   UMBRELLA SERVICE ENTERING KEEP ALIVE   #####', level=LOGINFO)
except Exception:
	log_utils.log('## ERROR GETTING Umbrella VERSION - Missing Repo or failed Install ', level=LOGINFO)

try:
	_custom_name = control.setting('custom.servicename').strip() or 'Custom'
	_ind_map = {'0': 'Local Only', '1': 'Trakt', '2': 'Simkl', '3': 'MDBList', '4': _custom_name, '5': 'Floppy', '6': 'Scrob', '7': 'PunchPlay'}
	_scr_map = {'0': 'Off', '1': 'Trakt', '2': 'Simkl', '3': 'MDBList', '4': _custom_name, '5': 'Floppy', '6': 'Scrob', '7': 'PunchPlay'}
	_ind = control.setting('indicators.alt')
	_scr = control.setting('scrobble.source')
	_trakt_authed = bool(control.setting('trakt.user.token') and control.setting('trakt.refreshtoken') and control.setting('trakt.user.name'))
	_simkl_authed = bool(control.setting('simkltoken'))
	_mdb_authed = bool(control.setting('mdblist.token'))
	_custom_authed = bool(control.setting('custom.user.token') and control.setting('custom.refreshtoken') and control.setting('custom.user.name'))
	_floppy_authed = bool(control.setting('floppy.baseurl') and control.setting('floppy.token'))
	_scrob_authed = bool(control.setting('scrob.baseurl') and (control.setting('scrob.refreshtoken') or control.setting('scrob.accesstoken') or control.setting('scrob.apikey')))
	_scrob_write = bool(_scrob_authed and (control.setting('scrob.refreshtoken') or control.setting('scrob.accesstoken') or (control.setting('scrob.username') and control.setting('scrob.password'))))
	_trakt_user = control.setting('trakt.user.name') or 'N/A'
	_trakt_custom_id = bool(control.setting('trakt.clientid'))
	_custom_user = control.setting('custom.user.name') or 'N/A'
	_custom_baseurl = control.setting('custom.baseurl') or 'N/A'
	_floppy_user = control.setting('floppy.user.name') or 'N/A'
	_floppy_baseurl = control.setting('floppy.baseurl') or 'N/A'
	_scrob_user = control.setting('scrob.username') or 'N/A'
	_scrob_baseurl = control.setting('scrob.baseurl') or 'N/A'
	log_utils.log('########   UMBRELLA SERVICE CONFIGURATION   ########', level=LOGINFO)
	log_utils.log('##   [Service Selection]', level=LOGINFO)
	log_utils.log('##   Primary Indicators/Watch History: %s' % _ind_map.get(_ind, _ind), level=LOGINFO)
	log_utils.log('##   Scrobble/Resume Source: %s' % _scr_map.get(_scr, _scr), level=LOGINFO)
	log_utils.log('##   Mark Watched Threshold: %s%%' % control.setting('markwatched.percent'), level=LOGINFO)
	log_utils.log('##   [Secondary Mark-Watched]', level=LOGINFO)
	log_utils.log('##   Trakt Mark-Watched: %s' % control.setting('trakt.markwatched'), level=LOGINFO)
	log_utils.log('##   Simkl Mark-Watched: %s' % control.setting('simkl.markwatched'), level=LOGINFO)
	log_utils.log('##   MDBList Mark-Watched: %s' % control.setting('mdblist.markwatched'), level=LOGINFO)
	log_utils.log('##   %s Mark-Watched: %s' % (_custom_name, control.setting('custom.markwatched')), level=LOGINFO)
	log_utils.log('##   Floppy Mark-Watched: %s' % control.setting('floppy.markwatched'), level=LOGINFO)
	log_utils.log('##   Scrob Mark-Watched: %s' % control.setting('scrob.markwatched'), level=LOGINFO)
	log_utils.log('##   [Credentials]', level=LOGINFO)
	log_utils.log('##   Trakt Authenticated: %s%s' % (_trakt_authed, ' (user: %s)' % _trakt_user if _trakt_authed else ''), level=LOGINFO)
	log_utils.log('##   Trakt Custom Client ID: %s' % _trakt_custom_id, level=LOGINFO)
	log_utils.log('##   Simkl Authenticated: %s' % _simkl_authed, level=LOGINFO)
	log_utils.log('##   MDBList Authenticated: %s' % _mdb_authed, level=LOGINFO)
	log_utils.log('##   %s Service Authenticated: %s%s (url: %s)' % (_custom_name, _custom_authed, ' (user: %s)' % _custom_user if _custom_authed else '', _custom_baseurl), level=LOGINFO)
	log_utils.log('##   Floppy Service Authenticated: %s%s (url: %s)' % (_floppy_authed, ' (user: %s)' % _floppy_user if _floppy_authed else '', _floppy_baseurl), level=LOGINFO)
	log_utils.log('##   Scrob Service Authenticated: %s (write-access: %s)%s (url: %s)' % (_scrob_authed, _scrob_write, ' (user: %s)' % _scrob_user if _scrob_write else '', _scrob_baseurl), level=LOGINFO)
	log_utils.log('##   [Sync Intervals]', level=LOGINFO)
	log_utils.log('##   Service Loop Interval: %s min' % control.setting('background.service.syncInterval'), level=LOGINFO)
	log_utils.log('##   Simkl Sync Interval: %s min' % control.setting('simkl.service.syncInterval'), level=LOGINFO)
	log_utils.log('##   MDBList Sync Interval: %s min' % control.setting('mdblist.service.syncInterval'), level=LOGINFO)
	log_utils.log('##   %s Sync Interval: %s min' % (_custom_name, control.setting('custom.service.syncInterval')), level=LOGINFO)
	log_utils.log('##   Floppy Sync Interval: %s min' % control.setting('floppy.service.syncInterval'), level=LOGINFO)
	log_utils.log('##   Scrob Sync Interval: %s min' % control.setting('scrob.service.syncInterval'), level=LOGINFO)
	log_utils.log('##   [Notifications]', level=LOGINFO)
	log_utils.log('##   Scrobble Notify: %s' % control.setting('scrobble.notify'), level=LOGINFO)
	log_utils.log('##   Trakt Notifications: %s' % control.setting('trakt.general.notifications'), level=LOGINFO)
	log_utils.log('##   Simkl Notifications: %s' % control.setting('simkl.general.notifications'), level=LOGINFO)
	log_utils.log('##   MDBList Notifications: %s' % control.setting('mdblist.general.notifications'), level=LOGINFO)
	log_utils.log('##   %s Notifications: %s' % (_custom_name, control.setting('custom.general.notifications')), level=LOGINFO)
	log_utils.log('##   Floppy Notifications: %s' % control.setting('floppy.general.notifications'), level=LOGINFO)
	log_utils.log('##   Scrob Notifications: %s' % control.setting('scrob.general.notifications'), level=LOGINFO)
	log_utils.log('####################################################', level=LOGINFO)
except Exception:
	log_utils.log('## ERROR logging service configuration', level=LOGINFO)

def getTraktCredentialsInfo():
	username = control.setting('trakt.user.name').strip()
	token = control.setting('trakt.user.token')
	refresh = control.setting('trakt.refreshtoken')
	if (username == '' or token == '' or refresh == ''): return False
	return True

class PremAccntNotification:
	def run(self):
		from datetime import datetime
		from resources.lib.debrid import alldebrid
		from resources.lib.debrid import premiumize
		from resources.lib.debrid import realdebrid
		control.log('[ plugin.video.umbrella ] Debrid Account Expiry Notification Service Starting...', LOGINFO)
		self.duration = [(15, 10), (11, 7), (8, 4), (5, 2), (3, 0)]
		if control.setting('alldebridusername') != '' and control.setting('alldebridexpirynotice') == 'true':
			try:
				account_info = alldebrid.AllDebrid().account_info()['user']
			except Exception:
				account_info = None
				from resources.lib.modules import log_utils
				log_utils.error()
			if account_info:
				if not account_info['isSubscribed']:
					# log_utils.log('AD account_info = %s' % account_info, log_utils.LOGINFO)
					try:
						expires = datetime.fromtimestamp(account_info['premiumUntil'])
					except Exception:
						expires = datetime.today()-timedelta(days=1)
						control.notification(message='AllDebrid Account has no expiration. Invalid or free account.', icon=control.joinPath(control.artPath(), 'alldebrid.png'))
					days_remaining = (expires - datetime.today()).days # int
					if days_remaining >= 0:
						if self.withinRangeCheck('alldebrid', days_remaining):
							control.notification(message='AllDebrid Account expires in %s days' % days_remaining, icon=control.joinPath(control.artPath(), 'alldebrid.png'))

		if control.setting('premiumizeusername') != '' and control.setting('premiumizeexpirynotice') == 'true':
			account_info = premiumize.Premiumize().account_info()
			if account_info:
				# log_utils.log('PM account_info = %s' % account_info, log_utils.LOGINFO)
				try: 
					expires = datetime.fromtimestamp(account_info['premium_until'])
				except Exception:
					expires = datetime.today()-timedelta(days=1)
					control.notification(message='Premiumize.me Account has no expiration. Invalid or free account.', icon=control.joinPath(control.artPath(), 'premiumize.png'))
				days_remaining = (expires - datetime.today()).days # int
				if days_remaining >= 0:
					if self.withinRangeCheck('premiumize', days_remaining):
						control.notification(message='Premiumize.me Account expires in %s days' % days_remaining, icon=control.joinPath(control.artPath(), 'premiumize.png'))

		if control.setting('realdebridusername') != '' and control.setting('realdebridexpirynotice') == 'true':
			account_info = realdebrid.RealDebrid().account_info()
			if account_info:
				# log_utils.log('RD account_info = %s' % account_info, log_utils.LOGINFO)
				FormatDateTime = "%Y-%m-%dT%H:%M:%S.%fZ"
				try: expires = datetime.strptime(account_info['expiration'], FormatDateTime)
				except Exception: 
					try: expires = datetime(*(time.strptime(account_info['expiration'], FormatDateTime)[0:6]))
					except Exception: 
						expires = datetime.today()-timedelta(days=1)
						control.notification(message='Real-Debrid Account has no expiration. Invalid or free account.', icon=control.joinPath(control.artPath(), 'realdebrid.png'))
				days_remaining = (expires - datetime.today()).days # int
				if days_remaining >= 0:
					if self.withinRangeCheck('realdebrid', days_remaining):
						control.notification(message='Real-Debrid Account expires in %s days' % days_remaining, icon=control.joinPath(control.artPath(), 'realdebrid.png'))

	def withinRangeCheck(self, debrid_provider, days_remaining):
		if days_remaining < 15:
			try: current_notification_range = int(control.setting('%s.notification.range' % debrid_provider))
			except Exception: current_notification_range = 5
			for index, day_range in enumerate(self.duration):
				if day_range[0] > days_remaining > day_range[1] and current_notification_range != index:
					control.setSetting('%s.notification.range' % debrid_provider, str(index))
					return True
			return False
		else:
			control.setSetting('%s.notification.range' % debrid_provider, '')
			return False

def _delayed_startup_checks():
	# Defer non-essential boot checks (scraper account sync, addon.xml RLI check,
	# debrid expiry, GitHub update check) so they do not contend with Home widgets
	# for CPython's GIL or block queue/refresh workers at startup.
	if control.monitor.waitForAbort(10):
		return
	try: SyncMyAccounts().run()
	except Exception: log_utils.error()
	if control.monitor.abortRequested():
		return
	try: ReuseLanguageInvokerCheck().run()
	except Exception: log_utils.error()
	if control.monitor.abortRequested():
		return
	try: PremAccntNotification().run()
	except Exception: log_utils.error()
	if control.monitor.abortRequested():
		return
	if control.setting('general.checkAddonUpdates') == 'true':
		try: AddonCheckUpdate().run()
		except Exception: log_utils.error()


def main():
	schedTrakt = None
	libraryService = None
	syncServices = None
	traktQueueWorker = None
	viewSwitchWorker = None
	bgRefreshWorker = None
	startupChecks = None
	while not control.monitor.abortRequested():
		control.log('[ plugin.video.umbrella ]  Service Started', LOGINFO)
		CheckSettingsFile().run()
		#SyncMovieLibrary().run()
		#control.checkPlayNextEpisodes()
		if control.setting('library.service.update') == 'true':
			libraryService = Thread(target=LibraryService().run, daemon=True)
			libraryService.start()
		VersionIsUpdateCheck().run()
		checkAutoStart().run()

		syncServices = Thread(target=SyncServices().run, daemon=True) # run service in case user auth's trakt later, sync will loop and do nothing without valid auth'd account
		syncServices.start()
		traktQueueWorker = Thread(target=TraktQueueWorker().run, daemon=True)
		traktQueueWorker.start()
		viewSwitchWorker = Thread(target=ViewSwitchWorker().run, daemon=True)
		viewSwitchWorker.start()
		bgRefreshWorker = Thread(target=BackgroundRefreshWorker().run, daemon=True)
		bgRefreshWorker.start()
		startupChecks = Thread(target=_delayed_startup_checks, daemon=True)
		startupChecks.start()
		# if getTraktCredentialsInfo():
		# 	if control.setting('autoTraktOnStart') == 'true':
		# 		SyncTraktCollection().run()
		# 	if int(control.setting('schedTraktTime')) > 0:
		# 		import threading
		# 		log_utils.log('#################### STARTING TRAKT SCHEDULING ################', level=LOGINFO)
		# 		log_utils.log('#################### SCHEDULED TIME FRAME '+ control.setting('schedTraktTime')  + ' HOURS ###############', level=LOGINFO)
		# 		timeout = 3600 * int(control.setting('schedTraktTime'))
		# 		schedTrakt = threading.Timer(timeout, SyncTraktCollection().run) # this only runs once at the designated interval time to wait...not repeating
		# 		schedTrakt.start()
		break
	SettingsMonitor().waitForAbort()
	# start monitoring settings changes events
	control.log('[ plugin.video.umbrella ]  Settings Monitor Service Stopping...', LOGINFO)
	if syncServices:
		syncServices.join(2)
	control.log('[ plugin.video.umbrella ]  Account Sync Service Stopping...', LOGINFO)
	if traktQueueWorker:
		try: traktQueueWorker.join(2)
		except Exception: pass
	if viewSwitchWorker:
		try: viewSwitchWorker.join(2)
		except Exception: pass
	if bgRefreshWorker:
		try: bgRefreshWorker.join(2)
		except Exception: pass
	if startupChecks:
		try: startupChecks.join(1)
		except Exception: pass
	if libraryService:
		libraryService.join(2)
		control.log('[ plugin.video.umbrella ]  Library Update Service Stopping...', LOGINFO)
	if schedTrakt:
		schedTrakt.cancel()
	control.log('[ plugin.video.umbrella ]  Service Stopped', LOGINFO)

main()
