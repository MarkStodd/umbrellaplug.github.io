# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""

from json import dumps as jsdumps, loads as jsloads
import os.path
import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs
from threading import Thread
from urllib.parse import unquote_plus
from re import sub as re_sub

# Kodi JSON-RPC API endpoint
api_url = 'http://localhost:8080/jsonrpc'
addon = xbmcaddon.Addon
AddonID = xbmcaddon.Addon().getAddonInfo('id')
addonInfo = xbmcaddon.Addon().getAddonInfo
ADDON_PATH = addonInfo('path')
ADDON_VERSION = addonInfo('version')
addonName = addonInfo('name')
addonVersion = addonInfo('version')
getLangString = xbmcaddon.Addon().getLocalizedString


dialog = xbmcgui.Dialog()
numeric_input = xbmcgui.INPUT_NUMERIC
alpha_input = xbmcgui.INPUT_ALPHANUM
getCurrentDialogId = xbmcgui.getCurrentWindowDialogId()
getCurrentWindowId = xbmcgui.getCurrentWindowId()
homeWindow = xbmcgui.Window(10000)
playerWindow = xbmcgui.Window(12005)
infoWindow = xbmcgui.Window(12003)
item = xbmcgui.ListItem
progressDialog = xbmcgui.DialogProgress()
progressDialogBG = xbmcgui.DialogProgressBG()
progress_line = '%s[CR]%s'
progress_line2 = '%s[CR]%s[CR]%s'

addItem = xbmcplugin.addDirectoryItem
addItems = xbmcplugin.addDirectoryItems
content = xbmcplugin.setContent
directory = xbmcplugin.endOfDirectory
property = xbmcplugin.setProperty
resolve = xbmcplugin.setResolvedUrl
sortMethod = xbmcplugin.addSortMethod

condVisibility = xbmc.getCondVisibility
execute = xbmc.executebuiltin
infoLabel = xbmc.getInfoLabel
jsonrpc = xbmc.executeJSONRPC
keyboard = xbmc.Keyboard
log = xbmc.log
monitor_class = xbmc.Monitor
monitor = monitor_class()
player = xbmc.Player()
player2 = xbmc.Player
playlist = xbmc.PlayList(xbmc.PLAYLIST_VIDEO)
playlistM = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
skin = xbmc.getSkinDir()

deleteDir = xbmcvfs.rmdir
deleteFile = xbmcvfs.delete
existsPath = xbmcvfs.exists
legalFilename = xbmcvfs.makeLegalFilename
listDir = xbmcvfs.listdir
makeFile = xbmcvfs.mkdir
makeDirs = xbmcvfs.mkdirs
openFile = xbmcvfs.File
transPath = xbmcvfs.translatePath

joinPath = os.path.join
isfilePath = os.path.isfile
absPath = os.path.abspath

SETTINGS_PATH = transPath(joinPath(addonInfo('path'), 'resources', 'settings.xml'))
try: dataPath = transPath(addonInfo('profile')).decode('utf-8')
except: dataPath = transPath(addonInfo('profile'))
settingsFile = joinPath(dataPath, 'settings.xml')
viewsFile = joinPath(dataPath, 'views.db')
artworkFile = joinPath(dataPath, 'artwork.db')
bookmarksFile = joinPath(dataPath, 'bookmarks.db')
providercacheFile = joinPath(dataPath, 'providers.db')
metacacheFile = joinPath(dataPath, 'metadata.db')
searchFile = joinPath(dataPath, 'search.db')
libcacheFile = joinPath(dataPath, 'library.db')
libCacheSimilar = joinPath(dataPath, 'librarymoviescache.db')
cacheFile = joinPath(dataPath, 'cache.db')
traktSyncFile = joinPath(dataPath, 'traktSync.db')
mdbSyncFile = joinPath(dataPath, 'mdbSync.db')
simKLSyncFile = joinPath(dataPath, 'simKLSync.db')
customTraktSyncFile = joinPath(dataPath, 'customTraktSync.db')
floppySyncFile = joinPath(dataPath, 'floppySync.db')
scrobSyncFile = joinPath(dataPath, 'scrobSync.db')
punchplaySyncFile = joinPath(dataPath, 'punchplaySync.db')
subsFile = joinPath(dataPath, 'substitute.db')
fanarttvCacheFile = joinPath(dataPath, 'fanarttv.db')
metaInternalCacheFile = joinPath(dataPath, 'video_cache.db')
favouritesFile = joinPath(dataPath, 'favourites.db')
plexSharesFile = joinPath(dataPath, 'plexshares.db')
trailer = 'plugin://plugin.video.youtube/play/?video_id=%s'
subtitlesPath = joinPath(dataPath, 'subtitles')
watchedcacheFile = joinPath(dataPath, 'watched.db')
scraperHealthFile = joinPath(dataPath, 'scraper_health.db')

def getKodiVersion(full=False):
	# The build cannot change during a Kodi process. Avoid a GUI info-label query
	# for every ListItem and metadata worker in the same Python invocation.
	version = getattr(getKodiVersion, '_build_version', None)
	if version is None:
		version = xbmc.getInfoLabel("System.BuildVersion")
		if version[:2].isdigit(): getKodiVersion._build_version = version
	if full: return version
	return int(version[:2])

def setContainerName(value):
	try:
		if value:
			value = unquote_plus(value)
		else:
			value = ''
		import sys
		xbmcplugin.setPluginCategory(int(sys.argv[1]), value)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def setHomeWindowProperty(propertyname, property):
	win = xbmcgui.Window(10000)
	win.setProperty(str(propertyname), property)
####################################################
# --- Custom Dialogs
####################################################
def getProgressWindow(heading='', icon=None, qr=0, artwork=0):
	if icon == None:
		icon = addonIcon()
	from resources.lib.windows.umbrella_dialogs import ProgressUmbrella
	window = ProgressUmbrella('progress_umbrella.xml', addonPath(addonId()), heading=heading, icon=icon, qr=qr, artwork=artwork)
	Thread(target=window.run).start()
	return window

from threading import RLock as _Lock
_UNSET = object()
_settings_cache = _UNSET
_settings_cache_raw = None
_settings_lock = _Lock()

_shared_settings_checked = False

def current_skin():
	try: return xbmc.getSkinDir()
	except Exception: return skin

def clear_settings_cache_properties():
	global _settings_cache, _settings_cache_raw
	homeWindow.clearProperty('umbrella_settings_ver')
	homeWindow.clearProperty('umbrella_settings')
	with _settings_lock:
		_settings_cache, _settings_cache_raw = _UNSET, None


def migrate_service_settings():
	global _shared_settings_checked
	if _shared_settings_checked: return
	_shared_settings_checked = True
	try:
		from resources.lib.modules.service_settings import migrate
		if migrate(addon(), dataPath):
			clear_settings_cache_properties()
	except Exception:
		_shared_settings_checked = False

def setting(id, fallback=None):
	global _settings_cache, _settings_cache_raw
	if id.startswith('services.'): migrate_service_settings()
	ver = homeWindow.getProperty('umbrella_settings_ver')
	with _settings_lock:
		if ver and ver == _settings_cache_raw and _settings_cache is not _UNSET:
			settings_dict = _settings_cache
		else:
			raw = homeWindow.getProperty('umbrella_settings')
			if not ver and raw and raw == _settings_cache_raw:
				settings_dict = _settings_cache
			else:
				try: settings_dict = jsloads(raw) if raw else None
				except Exception: settings_dict = None
				if settings_dict is None:
					# make_settings_dict() itself may legitimately return None (parse failure) — only
					# retry it once per process (on the first-ever miss), never on every single call.
					settings_dict = make_settings_dict() if _settings_cache is _UNSET else _settings_cache
					ver = homeWindow.getProperty('umbrella_settings_ver')
				_settings_cache, _settings_cache_raw = settings_dict, (ver if ver else raw)
	if settings_dict is None: settings_dict = settings_fallback(id)
	value = settings_dict.get(id, '')
	if value == '' and id.startswith('services.'):
		value = xbmcaddon.Addon().getSetting(id)
	if fallback is None: return value
	if value == '': return fallback
	return value

def settings_fallback(id):
	try:
		return {id: xbmcaddon.Addon().getSetting(id)}
	except:
		return {id: ''}

def setSetting(id, value):
	global _settings_cache, _settings_cache_raw
	str_val = str(value)
	xbmcaddon.Addon().setSetting(id, str_val)
	with _settings_lock:
		base_dict = _settings_cache if isinstance(_settings_cache, dict) else None
		if base_dict is None:
			try:
				raw = homeWindow.getProperty('umbrella_settings')
				loaded = jsloads(raw) if raw else None
				if isinstance(loaded, dict):
					base_dict = loaded
			except Exception:
				base_dict = None
		if base_dict is not None:
			updated = dict(base_dict)
			updated[id] = str_val
			_settings_cache = updated
			try:
				if homeWindow.getProperty('umbrella.updateSettings') != 'false':
					import time as _time
					homeWindow.clearProperty('umbrella_settings_ver')
					homeWindow.setProperty('umbrella_settings', jsdumps(updated))
					new_ver = str(_time.time_ns() if hasattr(_time, 'time_ns') else _time.time())
					homeWindow.setProperty('umbrella_settings_ver', new_ver)
					_settings_cache_raw = new_ver
			except Exception:
				pass

def make_settings_dict(): # service runs upon a setting change
	from xml.dom.minidom import parse as mdParse # ET.parse() is unreliable on Apple platforms (tvOS/iOS); minidom is not, see clean_settings.py
	settings_dict = None
	for attempt in range(2):
		try:
			root = mdParse(settingsFile)
			settings_dict = {}
			for item in root.getElementsByTagName('setting'):
				setting_id = item.getAttribute('id')
				try: setting_value = item.firstChild.data
				except Exception: setting_value = ''
				settings_dict[setting_id] = setting_value
			break
		except:
			if attempt < 1: xbmc.sleep(1000)
	if settings_dict is None: return None
	try:
		import time as _time
		homeWindow.clearProperty('umbrella_settings_ver')
		homeWindow.setProperty('umbrella_settings', jsdumps(settings_dict))
		homeWindow.setProperty('umbrella_settings_ver', str(_time.time_ns() if hasattr(_time, 'time_ns') else _time.time()))
		refresh_playAction()
		refresh_libPath()
	except: pass
	return settings_dict

def openSettings(query=None, id=addonInfo('id')):
	try:
		hide()
		execute('Addon.OpenSettings(%s)' % id)
		if not query: return
		c, f = query.split('.')
		if getKodiVersion() > 20.0:
			execute('SetFocus(%i)' % (int(c) - 200))
			execute('SetFocus(%i)' % (int(f) - 180))
		else:
			execute('SetFocus(%i)' % (int(c) - 100))
			execute('SetFocus(%i)' % (int(f) - 80))
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def lang(language_id):
	return str(getLangString(language_id))

def sleep(time):  # Modified `sleep`(in milli secs) that honors a user exit request
	while time > 0 and not monitor.abortRequested():
		xbmc.sleep(min(100, time))
		time = time - 100

def getCurrentViewId():
	win = xbmcgui.Window(xbmcgui.getCurrentWindowId())
	return str(win.getFocusId())

def getUmbrellaVersion():
	return ADDON_VERSION

def addonVersion(addon):
	return xbmcaddon.Addon(addon).getAddonInfo('version')

def addonId():
	return addonInfo('id')

def addonName():
	return addonInfo('name')

def addonPath(addon):
	# Kodi can briefly unregister the add-on while replacing an update. The
	# running process already knows its own location; don't look it up again.
	if addon == 'plugin.video.umbrella': return transPath(ADDON_PATH)
	try: addonID = xbmcaddon.Addon(addon)
	except: addonID = None
	if addonID is None: return ''
	else:
		try: return transPath(addonID.getAddonInfo('path').decode('utf-8'))
		except: return transPath(addonID.getAddonInfo('path'))

def addonInstalled(addon_id):
	return condVisibility('System.HasAddon(%s)' % addon_id)

def artPath():
	theme = appearance()
	user_path = joinPath(userIconFolders(), theme)
	if os.path.isdir(user_path):
		return user_path
	return joinPath(ADDON_PATH, 'resources', 'artwork', theme)

def themedIcon(filename):
	path = joinPath(artPath(), filename)
	if existsPath(path): return path
	return joinPath(iconFolders(), 'umbrella', filename)

def genreIconPath():
	theme = appearance()
	user_path = joinPath(userIconFolders(), theme, 'genre_media', 'icons')
	if os.path.isdir(user_path):
		return user_path
	return joinPath(ADDON_PATH, 'resources', 'artwork', theme, 'genre_media', 'icons')

def genrePosterPath():
	theme = appearance()
	user_path = joinPath(userIconFolders(), theme, 'genre_media', 'posters')
	if os.path.isdir(user_path):
		return user_path
	return joinPath(ADDON_PATH, 'resources', 'artwork', theme, 'genre_media', 'posters')

def appearance():
	theme = setting('skinpackicons').lower()
	return theme

def iconFolders():
	return joinPath(ADDON_PATH, 'resources', 'artwork')

def userIconFolders():
	return joinPath(dataPath, 'icon_packs')

def addonIcon():
	theme = appearance()
	art = artPath()
	if not (art is None and theme in ('-', '')): return joinPath(art, 'icon.png')
	return addonInfo('icon')

def addonThumb():
	theme = appearance()
	art = artPath()
	if not (art is None and theme in ('-', '')): return joinPath(art, 'poster.png')
	elif theme == '-': return 'DefaultFolder.png'
	return addonInfo('icon')

def addonPoster():
	theme = appearance()
	art = artPath()
	if not (art is None and theme in ('-', '')): return joinPath(art, 'poster.png')
	return 'DefaultVideo.png'

def addonFanart():
	custom_bg = setting('custombg')
	if custom_bg:
		if custom_bg is None or custom_bg == '': pass
		else: return custom_bg
	theme = appearance()
	art = artPath()
	if not (art is None and theme in ('-', '')): return joinPath(art, 'fanart.jpg')
	return addonInfo('fanart')

def addonBanner():
	theme = appearance()
	art = artPath()
	if not (art is None and theme in ('-', '')): return joinPath(art, 'banner.png')
	return 'DefaultVideo.png'

def addonNext():
	theme = appearance()
	art = artPath()
	if not (art is None and theme in ('-', '')): return joinPath(art, 'next.png')
	return 'DefaultVideo.png'

def skin_location():
	return transPath('special://home/addons/plugin.video.umbrella')

####################################################
# --- Dialogs
####################################################
def notification(title=None, message=None, icon=None, time=3000, sound=None):
	if sound is None: sound = (setting('notification.sound') == 'true')
	if title == 'default' or title is None: title = addonName()
	if isinstance(title, int): heading = lang(title)
	else: heading = str(title)
	if isinstance(message, int): body = lang(message)
	else: body = str(message)
	if not icon or icon == 'default': icon = addonIcon()
	elif icon == 'INFO': icon = xbmcgui.NOTIFICATION_INFO
	elif icon == 'WARNING': icon = xbmcgui.NOTIFICATION_WARNING
	elif icon == 'ERROR': icon = xbmcgui.NOTIFICATION_ERROR
	return dialog.notification(heading, body, icon, time, sound)

def yesnoDialog(line1, line2, line3, heading=addonInfo('name'), nolabel='', yeslabel='', icon=None):
	message = '%s[CR]%s[CR]%s' % (line1, line2, line3)
	if setting('dialogs.useumbrelladialog') == 'true':
		from resources.lib.windows.umbrella_dialogs import Confirm
		if yeslabel == '':
			myyes = lang(32179)
		else:
			myyes = yeslabel
		if nolabel == '':
			myno = lang(32180)
		else:
			myno = nolabel
		window = Confirm('confirm.xml', addonPath(addonId()), heading=heading, text=message, ok_label=myyes, cancel_label=myno, default_control=11, icon=icon)
		confirmWin = window.run()
		del window
		return confirmWin
	else:
		return dialog.yesno(heading, message, nolabel, yeslabel)

def yesnocustomDialog(line1, line2, line3, heading=addonInfo('name'), customlabel='', nolabel='', yeslabel=''):
	message = '%s[CR]%s[CR]%s' % (line1, line2, line3)
	return dialog.yesnocustom(heading, message, customlabel, nolabel, yeslabel)

def selectDialog(list, heading=addonInfo('name'), useDetails=False, preselect=-1):
	if useDetails:
		return dialog.select(heading, list, useDetails=True, preselect=preselect)
	else: return dialog.select(heading, list, preselect=preselect)

def okDialog(title=None, message=None, icon=None):
	if title == 'default' or title is None: title = addonName()
	if isinstance(title, int): heading = lang(title)
	else: heading = str(title)
	if isinstance(message, int): body = lang(message)
	else: body = str(message)
	if setting('dialogs.useumbrelladialog') == 'true':
		if icon == None:
			icon = addonIcon()
		from resources.lib.windows.umbrella_dialogs import OK
		window = OK('ok.xml', addonPath(addonId()), heading=heading, text=body, ok_label=lang(32179), icon=icon)
		okayWin = window.run()
		del window
		return okayWin
	else:
		return dialog.ok(heading, body)

def context(items=None, labels=None):
	if items:
		labels = [i[0] for i in items]
		choice = dialog.contextmenu(labels)
		if choice >= 0: return items[choice][1]()
		else: return False
	else: return dialog.contextmenu(labels)

def multiSelect(title=None, items=None, preselect=None):
    if items:
        labels = [i for i in items]
        if preselect == None:
            return dialog.multiselect(title, labels)
        else:
            return dialog.multiselect(title, labels, preselect=preselect)
    else: return

####################################################
# --- Built-in
####################################################
def busy():
	return execute('ActivateWindow(busydialognocancel)')

def hide():
	execute('Dialog.Close(busydialog)')
	execute('Dialog.Close(busydialognocancel)')

def closeAll():
	return execute('Dialog.Close(all,true)')

def closeOk():
	return execute('Dialog.Close(okdialog,true)')



def refresh():
	try:
		from resources.lib.modules import trakt_activities
		trakt_activities.invalidate()
	except Exception: pass
	return execute('Container.Refresh')

def folderPath():
    return infoLabel('Container.FolderPath')

def queueItem():
	return execute('Action(Queue)') # seems broken in 19 for show and season level, works fine in 18

def clear_idle_playlist():
	"""Directory reloads must not discard a playing or resolving episode chain."""
	if player.isPlaying() or playerWindow.getProperty('umbrella.playnext.transition') == 'true':
		return False
	next_url = playerWindow.getProperty('umbrella.standalone.next')
	if next_url and any(playlist[index].getPath() == next_url for index in range(playlist.size())):
		return False
	playlist.clear()
	return True


def refreshRepos():
	return execute('UpdateAddonRepos')
########################

def cancelPlayback():
	from sys import argv
	playlist.clear()
	resolve(int(argv[1]), False, item(offscreen=True))
	closeOk()
	homeWindow.clearProperty('umbrella.window_keep_alive')

def apiLanguage(ret_name=None):
	langDict = {'Arabic Saudi Arabia': 'ar-SA', 'Bulgarian': 'bg', 'Chinese': 'zh', 'Croatian': 'hr', 'Czech': 'cs', 'Danish': 'da', 'Dutch': 'nl', 'English': 'en', 'Finnish': 'fi',
					'French': 'fr', 'German': 'de', 'Greek': 'el', 'Hebrew': 'he', 'Hungarian': 'hu', 'Italian': 'it', 'Japanese': 'ja', 'Korean': 'ko',
					'Norwegian': 'no', 'Polish': 'pl', 'Portuguese': 'pt', 'Romanian': 'ro', 'Russian': 'ru', 'Serbian': 'sr', 'Slovak': 'sk',
					'Slovenian': 'sl', 'Spanish': 'es', 'Swedish': 'sv', 'Thai': 'th', 'Turkish': 'tr', 'Ukrainian': 'uk'}
	trakt = ('bg', 'cs', 'da', 'de', 'el', 'en', 'es', 'fi', 'fr', 'he', 'hr', 'hu', 'it', 'ja', 'ko', 'nl', 'no', 'pl', 'pt', 'ro', 'ru', 'sk', 'sl', 'sr', 'sv', 'th', 'tr', 'uk', 'zh')
	tvdb = ('en', 'sv', 'no', 'da', 'fi', 'nl', 'de', 'it', 'es', 'fr', 'pl', 'hu', 'el', 'tr', 'ru', 'he', 'ja', 'pt', 'zh', 'cs', 'sl', 'hr', 'ko')
	youtube = ('gv', 'gu', 'gd', 'ga', 'gn', 'gl', 'ty', 'tw', 'tt', 'tr', 'ts', 'tn', 'to', 'tl', 'tk', 'th', 'ti', 'tg', 'te', 'ta', 'de', 'da', 'dz', 'dv', 'qu', 'zh', 'za', 'zu',
					'wa', 'wo', 'jv', 'ja', 'ch', 'co', 'ca', 'ce', 'cy', 'cs', 'cr', 'cv', 'cu', 'ps', 'pt', 'pa', 'pi', 'pl', 'mg', 'ml', 'mn', 'mi', 'mh', 'mk', 'mt', 'ms',
					'mr', 'my', 've', 'vi', 'is', 'iu', 'it', 'vo', 'ii', 'ik', 'io', 'ia', 'ie', 'id', 'ig', 'fr', 'fy', 'fa', 'ff', 'fi', 'fj', 'fo', 'ss', 'sr', 'sq', 'sw', 'sv', 'su', 'st', 'sk',
					'si', 'so', 'sn', 'sm', 'sl', 'sc', 'sa', 'sg', 'se', 'sd', 'lg', 'lb', 'la', 'ln', 'lo', 'li', 'lv', 'lt', 'lu', 'yi', 'yo', 'el', 'eo', 'en', 'ee', 'eu', 'et', 'es', 'ru',
					'rw', 'rm', 'rn', 'ro', 'be', 'bg', 'ba', 'bm', 'bn', 'bo', 'bh', 'bi', 'br', 'bs', 'om', 'oj', 'oc', 'os', 'or', 'xh', 'hz', 'hy', 'hr', 'ht', 'hu', 'hi', 'ho',
					'ha', 'he', 'uz', 'ur', 'uk', 'ug', 'aa', 'ab', 'ae', 'af', 'ak', 'am', 'an', 'as', 'ar', 'av', 'ay', 'az', 'nl', 'nn', 'no', 'na', 'nb', 'nd', 'ne', 'ng',
					'ny', 'nr', 'nv', 'ka', 'kg', 'kk', 'kj', 'ki', 'ko', 'kn', 'km', 'kl', 'ks', 'kr', 'kw', 'kv', 'ku', 'ky')
	tmdb = ('ar-SA','bg', 'cs', 'da', 'de', 'el', 'en', 'es', 'fi', 'fr', 'he', 'hr', 'hu', 'it', 'ja', 'ko', 'nl', 'no', 'pl', 'pt', 'ro', 'ru', 'sk', 'sl', 'sr', 'sv', 'th', 'tr', 'uk', 'zh')
	name = None
	name = setting('api.language')
	if not name: name = 'AUTO'
	if name[-1].isupper():
		try: name = xbmc.getLanguage(xbmc.ENGLISH_NAME).split(' ')[0]
		except: pass
	try: name = langDict[name]
	except: name = 'en'
	lang = {'trakt': name} if name in trakt else {'trakt': 'en'}
	lang['tvdb'] = name if name in tvdb else 'en'
	lang['youtube'] = name if name in youtube else 'en'
	lang['tmdb'] = name if name in tmdb else 'en'
	if ret_name:
		lang['trakt'] = [i[0] for i in iter(langDict.items()) if i[1] == lang['trakt']][0]
		lang['tvdb'] = [i[0] for i in iter(langDict.items()) if i[1] == lang['tvdb']][0]
		lang['youtube'] = [i[0] for i in iter(langDict.items()) if i[1] == lang['youtube']][0]
		lang['tmdb'] = [i[0] for i in iter(langDict.items()) if i[1] == lang['tmdb']][0]
	return lang

def mpaCountry():
# Countries with Content Rating System
	countryDict = {'Australia': 'AU', 'Austria': 'AT', 'Brazil': 'BR', 'Bulgaria': 'BG', 'Canada': 'CA', 'China': 'CN', 'Denmark': 'DK', 'Estonia': 'EE',
						'Finland': 'FI', 'France': 'FR', 'Germany': 'DE', 'Greece': 'GR', 'Hungary': 'HU', 'Hong Kong SAR China': 'HK', 'India': 'IN',
						'Indonesia': 'ID', 'Ireland': 'IE', 'Italy': 'IT', 'Japan': 'JP', 'Kazakhstan': 'KZ', 'Latvia': 'LV', 'Lithuania': 'LT', 'Malaysia': 'MY',
						'Mexico': 'MX', 'Netherlands': 'NL', 'New Zealand': 'NZ', 'Norway': 'NO', 'Philippines': 'PH', 'Poland': 'PL', 'Portugal': 'PT',
						'Romania': 'RO', 'Russia': 'RU', 'Saudi Arabia': 'SA', 'Singapore': 'SG', 'Slovakia': 'SK', 'South Africa': 'ZA', 'South Korea': 'KR',
						'Spain': 'ES', 'Sweden': 'SE', 'Switzerland': 'CH', 'Taiwan': 'TW', 'Thailand': 'TH', 'Turkey': 'TR', 'Ukraine': 'UA',
						'United Arab Emirates': 'AE', 'United Kingdom': 'GB', 'United States': 'US', 'Vietnam': 'VN'}
	return countryDict[setting('mpa.country')]

def autoTraktSubscription(tvshowtitle, year, imdb, tvdb): #---start adding TMDb to params
	from resources.lib.modules import library
	library.libtvshows().add(tvshowtitle, year, imdb, tvdb)


def getProviderHighlightColor(sourcename):
    #Real-Debrid
    #Premiumize.me
	sourcename = str(sourcename).lower()
	source = 'sources.'+sourcename+'.color'
	colorString = setting(source)
	return colorString

def getProviderColors():
	return {
		'useproviders': True if setting('sources.highlightmethod') == '1' else False,
		'defaultcolor': setting('sources.highlight.color'),
		'realdebrid': getProviderHighlightColor('real-debrid'),
		'alldebrid': getProviderHighlightColor('alldebrid'),
		'premiumize': getProviderHighlightColor('premiumize.me'),
		'easynews': getProviderHighlightColor('easynews'),
		'plexshare': getProviderHighlightColor('plexshare'),
		'gdrive': getProviderHighlightColor('gdrive'),
		'filepursuit': getProviderHighlightColor('filepursuit'),
		'easydebrid': getProviderHighlightColor('easydebrid'),
		'offcloud': getProviderHighlightColor('offcloud'),
		'torbox': getProviderHighlightColor('torbox')
	}

def getColorPicker(params):
	#will need to open a window here.
	from resources.lib.windows.colorpick import ColorPick
	window = ColorPick('colorpick.xml', addonPath(addonId()), current_setting=params.get('current_setting'), current_value=params.get('current_value'))
	colorPick = window.run()
	del window
	return colorPick

def showColorPicker(current_setting):
	current_value = setting(current_setting)
	chosen_color = getColorPicker({'current_setting': current_setting, 'current_value': current_value})
	if chosen_color:
		homeWindow.setProperty('umbrella.updateSettings', 'false')
		setSetting(current_setting+'.display', str('[COLOR%s]%s[/COLOR]' % (chosen_color, chosen_color)))
		homeWindow.setProperty('umbrella.updateSettings', 'true')
		setSetting(current_setting, str('%s' % (chosen_color)))

def getMenuEnabled(menu_title):
	is_enabled = setting(menu_title).strip()
	if (is_enabled == '' or is_enabled == 'false'): return False
	return True

from threading import Lock as _Lock
_bg_worker_lock = _Lock()
_bg_gate_last_log = {}


def is_ui_busy_or_settling(settle_sec=30, idle_sec=10, nav_grace_sec=8):
	"""Return (is_busy: bool, reason: str) without blocking."""
	import time
	try:
		if (player.isPlaying()
				or condVisibility('Player.HasVideo')
				or condVisibility('Window.IsActive(fullscreenvideo)')):
			return True, 'playback_active'
		if (homeWindow.getProperty('umbrella.playback_cleanup') == 'true'
				or homeWindow.getProperty('umbrella.player.keepalive_active') == 'true'
				or playerWindow.getProperty('umbrella.playnext.transition') == 'true'):
			return True, 'playback_transition'
		if (condVisibility('Window.IsActive(busydialog)')
				or condVisibility('Window.IsActive(busydialognocancel)')
				or condVisibility('System.HasModalDialog')
				or condVisibility('Container.IsUpdating')):
			return True, 'gui_updating'
		now = time.time()
		try: ended_at = float(homeWindow.getProperty('umbrella.playback_ended_at') or 0)
		except (TypeError, ValueError): ended_at = 0.0
		if 0 <= (now - ended_at) < settle_sec:
			return True, 'post_playback_settle'
		try: nav_at = float(homeWindow.getProperty('umbrella.ui_nav_at') or 0)
		except (TypeError, ValueError): nav_at = 0.0
		if 0 <= (now - nav_at) < nav_grace_sec:
			return True, 'recent_nav'
		if idle_sec > 0 and xbmc.getGlobalIdleTime() < idle_sec:
			return True, 'user_active_idle=%ss' % xbmc.getGlobalIdleTime()
	except Exception:
		pass
	return False, ''


def acquire_bg_gate(owner, max_wait=30, poll_sec=2, ttl_sec=90, settle_sec=30, idle_sec=10):
	"""
	Wait up to max_wait seconds for UI idle + exclusive background worker lock.
	Returns True if acquired (caller MUST call release_bg_gate(owner)).
	On timeout, logs a clear fail-gate warning and returns False.
	"""
	import time
	deadline = time.monotonic() + max_wait
	last_reason = 'unknown'
	while not monitor.abortRequested():
		busy, reason = is_ui_busy_or_settling(settle_sec=settle_sec, idle_sec=idle_sec)
		if busy:
			if reason == 'playback_active':
				return False
			last_reason = reason
		else:
			if _bg_worker_lock.acquire(blocking=False):
				now = time.time()
				lease_raw = homeWindow.getProperty('umbrella.bg_gate.lease') or ''
				stale_or_free = True
				if ':' in lease_raw:
					l_owner, l_ts = lease_raw.rsplit(':', 1)
					try:
						if (now - float(l_ts)) < ttl_sec and l_owner != owner:
							stale_or_free = False
							last_reason = 'held_by=%s' % l_owner
					except (TypeError, ValueError):
						pass
				if stale_or_free:
					homeWindow.setProperty('umbrella.bg_gate.lease', '%s:%s' % (owner, now))
					return True
				_bg_worker_lock.release()
			else:
				last_reason = 'lock_held'
		if time.monotonic() >= deadline:
			now_mono = time.monotonic()
			log_key = (owner, last_reason.split('=', 1)[0])
			if now_mono - _bg_gate_last_log.get(log_key, -120.0) >= 120.0:
				_bg_gate_last_log[log_key] = now_mono
				log('[ plugin.video.umbrella ] [bg-gate] %s deferred after %ss fail-gate (%s)' % (owner, max_wait, last_reason), 2)
			return False
		if monitor.waitForAbort(poll_sec):
			return False
	return False


def release_bg_gate(owner):
	try:
		lease_raw = homeWindow.getProperty('umbrella.bg_gate.lease') or ''
		if lease_raw.startswith('%s:' % owner):
			homeWindow.clearProperty('umbrella.bg_gate.lease')
	except Exception:
		pass
	try:
		_bg_worker_lock.release()
	except RuntimeError:
		pass


def safe_container_refresh():
	"""Execute Container.Refresh only when Kodi is idle (no playback, transition, or busy dialog)."""
	import time
	try:
		if (player.isPlaying()
				or condVisibility('Player.HasVideo')
				or condVisibility('Window.IsActive(fullscreenvideo)')
				or condVisibility('Window.IsActive(busydialog)')
				or condVisibility('Window.IsActive(busydialognocancel)')
				or condVisibility('System.HasModalDialog')
				or condVisibility('Container.IsUpdating')
				or homeWindow.getProperty('umbrella.playback_cleanup') == 'true'
				or homeWindow.getProperty('umbrella.player.keepalive_active') == 'true'
				or playerWindow.getProperty('umbrella.playnext.transition') == 'true'):
			return False
		try: ended_at = float(homeWindow.getProperty('umbrella.playback_ended_at') or 0)
		except: ended_at = 0
		if 0 <= time.time() - ended_at < 10:
			return False
		execute('Container.Refresh')
		return True
	except Exception:
		return False


def trigger_widget_refresh(update_library=True, force=False):
	import time
	# Provider callbacks and background syncs can request this while Kodi still
	# owns the video/player window. UpdateLibrary during that transition can race
	# Container.Refresh and leave the underlying episode directory empty or doubled.
	try:
		busy, reason = is_ui_busy_or_settling(settle_sec=30, idle_sec=0 if force else 10)
		if busy and (not force or reason in ('playback_active', 'playback_transition', 'gui_updating')):
			homeWindow.setProperty('umbrella.widget_refresh_pending', 'true')
			return
	except: pass
	now = time.time()
	try: last_refresh = float(homeWindow.getProperty('umbrella.widget_refresh_at') or 0)
	except: last_refresh = 0
	if not force and now - last_refresh < 2:
		return
	homeWindow.setProperty('umbrella.widget_refresh_at', str(now))
	homeWindow.clearProperty('umbrella.widget_refresh_pending')
	timestr = time.strftime("%Y%m%d%H%M%S", time.gmtime())
	homeWindow.setProperty('widgetreload', timestr)
	homeWindow.setProperty('widgetreload-episodes', timestr)
	homeWindow.setProperty('widgetreload-movies', timestr)
	# Arctic Fuse 3 and Arctic Zephyr Mod reload every home widget on UpdateLibrary (one after another),
	# so background syncs skip it there. Explicit user actions (force=True) still need it.
	_skip_bg_update_skins = ('skin.arctic.fuse.3', 'skin.arctic.zephyr.mod')
	if update_library and (force or xbmc.getSkinDir() not in _skip_bg_update_skins):
		# Several enabled account services can finish one after another. Each one
		# updates the widget properties above, but using UpdateLibrary for every
		# completion makes Kodi visibly reload the home container several times per
		# sync pass. Coalesce only the expensive/global Kodi refresh; callers using
		# force=True (explicit user actions) still refresh immediately.
		try: last_library_refresh = float(homeWindow.getProperty('umbrella.widget_library_refresh_at') or 0)
		except: last_library_refresh = 0
		if not force and now - last_library_refresh < 300:
			return
		homeWindow.setProperty('umbrella.widget_library_refresh_at', str(now))
		execute('UpdateLibrary(video,/fake/path/to/force/refresh/on/home)')

def refresh_playAction(): # for umbrella global CM play actions
	autoPlayTV = 'true' if setting('play.mode.tv') == '1' else '0'
	homeWindow.setProperty('umbrella.autoPlaytv.enabled', autoPlayTV)
	autoPlayMovie = 'true' if setting('play.mode.movie') == '1' else '0'
	homeWindow.setProperty('umbrella.autoPlayMovie.enabled', autoPlayMovie)

def refresh_libPath(): # for umbrella global CM library actions
	homeWindow.setProperty('umbrella.movieLib.path', transPath(setting('library.movie')))
	homeWindow.setProperty('umbrella.tvLib.path', transPath(setting('library.tv')))

def refresh_debugReversed(): # called from service "onSettingsChanged" to clear umbrella.log if setting to reverse has been changed
	if homeWindow.getProperty('umbrella.debug.reversed') != setting('debug.reversed'):
		homeWindow.setProperty('umbrella.debug.reversed', setting('debug.reversed'))
		execute('RunPlugin(plugin://plugin.video.umbrella/?action=tools_clearLogFile)')

def refresh_contextProperties():
	for prop in (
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
		'context.umbrella.browseEpisodes'
	): homeWindow.setProperty(prop, setting(prop, 'false'))
	highlight_color = setting('highlight.color')
	if setting('context.useUmbrellaContext') != 'true': prefix = ''
	else: prefix = '[B][COLOR %s]Umbrella[/COLOR][/B] - ' % highlight_color
	homeWindow.setProperty('context.umbrella.showUmbrella', prefix)
	homeWindow.setProperty('context.umbrella.highlightcolor', highlight_color)

def metadataClean(metadata):
	if not metadata: return metadata
	allowed = ('genre', 'country', 'year', 'episode', 'season', 'sortepisode', 'sortseason', 'episodeguide', 'showlink',
					'top250', 'setid', 'tracknumber', 'rating', 'userrating', 'watched', 'playcount', 'overlay', 'cast', 'castandrole',
					'director', 'mpaa', 'plot', 'plotoutline', 'title', 'originaltitle', 'sorttitle', 'duration', 'studio', 'tagline', 'writer',
					'tvshowtitle', 'premiered', 'status', 'set', 'setoverview', 'tag', 'imdbnumber', 'code', 'aired', 'credits', 'lastplayed',
					'album', 'artist', 'votes', 'path', 'trailer', 'dateadded', 'mediatype', 'dbid')
	return {k: v for k, v in iter(metadata.items()) if k in allowed}

_set_info_kodi_ver = None


def set_info(item, meta, setUniqueIDs=None, resumetime='', fileNameandPath=None, is_widget=False):
	global _set_info_kodi_ver
	# Resume progress is exposed to skins only through the WatchedProgress property
	# (Nimbus, Arctic Fuse and FENtastic-style skins draw their progress from it).
	# Umbrella deliberately gives Kodi no resume point (no setResumePoint and no
	# ResumeTime/TotalTime): with one, Kodi shows its own Resume/Play from beginning
	# menu, then calls Umbrella with resume:false whatever was chosen (Kodi 21/22,
	# widgets and folders alike), so the choice was lost and Umbrella had to ask
	# again. Without it, Umbrella's single prompt (or auto-resume) decides.
	if resumetime:
		try:
			total_time = float(meta.get('duration') or 2700)
			resume_time = float(resumetime)
			item.setProperty('WatchedProgress', str(int((resume_time / total_time) * 100)) if total_time > 0 else '0')
		except:
			pass
	if _set_info_kodi_ver is None:
		_set_info_kodi_ver = getKodiVersion()
	if _set_info_kodi_ver >= 20:
		try:
			meta_get = meta.get
			info_tag = item.getVideoInfoTag()
			mediatype = meta_get('mediatype')
			if mediatype:
				info_tag.setMediaType(mediatype)
			if setUniqueIDs:
				info_tag.setUniqueIDs(setUniqueIDs)
			if fileNameandPath:
				info_tag.setPath(fileNameandPath)
				info_tag.setFilenameAndPath(fileNameandPath)
			val = meta_get('title')
			info_title = item.getLabel() if val is None else val
			if info_title:
				info_tag.setTitle(info_title)
			val = meta_get('sorttitle')
			if val:
				info_tag.setSortTitle(val)
			val = meta_get('originaltitle')
			if val:
				info_tag.setOriginalTitle(val)
			val = meta_get('plot')
			if val:
				info_tag.setPlot(val)
				info_tag.setPlotOutline(val)
			val = meta_get('dateadded')
			if val:
				info_tag.setDateAdded(val)
			val = meta_get('premiered')
			if val:
				info_tag.setPremiered(val)
			val = meta_get('year')
			if val:
				val = convert_type(int, val)
				if val:
					info_tag.setYear(val)
			val = meta_get('rating')
			if val:
				val = convert_type(float, val)
				if val:
					info_tag.setRating(val)
			val = meta_get('mpaa')
			if val:
				info_tag.setMpaa(val)
			val = meta_get('duration')
			if val:
				info_tag.setDuration(val)
			val = meta_get('playcount')
			if val:
				val = convert_type(int, val)
				if val:
					info_tag.setPlaycount(val)
			meta_votes = meta_get('votes')
			if meta_votes:
				if isinstance(meta_votes, str):
					meta_votes = meta_votes.replace(",", "")
				if meta_votes:
					val = convert_type(int, meta_votes)
					if val:
						info_tag.setVotes(val)
			val = meta_get('lastplayed')
			if val:
				info_tag.setLastPlayed(val)
			val = meta_get('album')
			if val:
				info_tag.setAlbum(val)
			val = meta_get('genre')
			if val:
				info_tag.setGenres(to_list(val))
			val = meta_get('country')
			if val:
				info_tag.setCountries(to_list(val))
			val = meta_get('tag')
			if val:
				info_tag.setTags(val)
			val = meta_get('trailer')
			if val:
				info_tag.setTrailer(val)
			val = meta_get('tagline')
			if val:
				info_tag.setTagLine(val)
			val = meta_get('studio')
			if val:
				info_tag.setStudios(to_list(val))
			val = meta_get('writer')
			if val:
				info_tag.setWriters(to_list(val))
			val = meta_get('director')
			if val:
				info_tag.setDirectors(to_list(val))
			if setUniqueIDs:
				imdb_num = setUniqueIDs.get('imdb')
				if imdb_num:
					info_tag.setIMDBNumber(imdb_num)
			if mediatype in ('tvshow', 'season'):
				val = meta_get('tvshowtitle')
				if val:
					info_tag.setTvShowTitle(val)
				val = meta_get('status')
				if val:
					info_tag.setTvShowStatus(val)
			elif mediatype in ('episodes', 'episode'):
				val = meta_get('tvshowtitle')
				if val:
					info_tag.setTvShowTitle(val)
				val = meta_get('episode')
				if val is not None and val != '':
					val = convert_type(int, val)
					if val is not None:
						info_tag.setEpisode(val)
				val = meta_get('season')
				if val is not None and val != '':
					val = convert_type(int, val)
					if val is not None:
						info_tag.setSeason(val)
			if not is_widget:
				cast = meta_get('castandart')
				if cast:
					info_tag.setCast([xbmc.Actor(name=a.get('name') or '', role=a.get('role') or '', thumbnail=a.get('thumbnail') or '') for a in cast[:25]])
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
	else:
		if setUniqueIDs:
			item.setUniqueIDs(setUniqueIDs)
		if not is_widget:
			cast = (meta.get('castandart') or [])[:25] + (meta.get('guest_stars') or [])[:15]
			if cast:
				item.setCast(cast)
		meta = metadataClean(meta)
		try: meta.pop('cast')
		except: pass
		item.setInfo('video', meta)
	return item

def convert_type(_type, _value):
	try:
		return _type(_value)
	except Exception as Err:
		from resources.lib.modules import log_utils
		log_utils.log("conversion error: %s"% Err, 1)

def to_list(item_str):
	if not isinstance(item_str, list): 
		item_str = [item_str]
	return item_str

def isDarkColor(hex):
	if len(hex) == 8: hex = hex[2:]
	r, g, b = tuple(int(hex[i:i+2], 16) for i in (0, 2, 4))
	hsp = (0.299 * (r * r) + 0.587 * (g * g) + 0.114 * (b * b)) ** 0.5
	return False if (hsp > 127.5) else True

def reload_addon():
    disable_enable_addon()
    update_local_addon()

def disable_enable_addon():
    #attempting to fix Crashy Crasherson
    jsonrpc('{"jsonrpc": "2.0", "id":1, "method": "Addons.SetAddonEnabled", "params": {"addonid": "plugin.video.umbrella", "enabled": false }}')
    xbmc.log('[ plugin.video.umbrella ] umbrella disabled', 1)
    jsonrpc('{"jsonrpc": "2.0", "id":1, "method": "Addons.SetAddonEnabled", "params": {"addonid": "plugin.video.umbrella", "enabled": true }}')
    xbmc.log('[ plugin.video.umbrella ] umbrella re-enabled', 1)

def addonEnabled(addon_id):
	return condVisibility('System.AddonIsEnabled(%s)' % addon_id)

def update_local_addon():
    execute('UpdateLocalAddons')

def jsonrpc_get_addons():
	try:
		results = jsonrpc('{"jsonrpc": "2.0", "id":1, "method": "Addons.GetAddons", "params": {"type": "xbmc.python.module", "properties": ["thumbnail", "name"] }}')
		results = jsloads(results)['result']['addons']
	except:
		results = []
	return results
    
def jsondate_to_datetime(jsondate_object, resformat, remove_time=False):
	import _strptime  # fix bug in python import
	from datetime import datetime
	import time
	if remove_time:
		try: datetime_object = datetime.strptime(jsondate_object, resformat).date()
		except TypeError: datetime_object = datetime(*(time.strptime(jsondate_object, resformat)[0:6])).date()
	else:
		try: datetime_object = datetime.strptime(jsondate_object, resformat)
		except TypeError: datetime_object = datetime(*(time.strptime(jsondate_object, resformat)[0:6]))
	return datetime_object

def syncAccounts():
	try:
		if setting('umbrella.colorSecond') == 'false':
			homeWindow.setProperty('umbrella.updateSettings', 'false')
			setSetting('simkltoken', '')
			setSetting('highlight.color', 'FFFFFF33')
			setSetting('highlight.color.display', '[COLOR=FFFFFF33]FFFFFF33[/COLOR]')
			setSetting('movie.unaired.identify', 'FF5CFF34')
			setSetting('movie.unaired.identify.display', '[COLOR=FF5CFF34]FF5CFF34[/COLOR]')
			setSetting('dialogs.customcolor', 'FF00B8E6')
			setSetting('dialogs.customcolor.display', '[COLOR=FF00B8E6]FF00B8E6[/COLOR]')
			setSetting('dialogs.titlebar.color', 'FF00B8E6')
			setSetting('dialogs.titlebar.color.display', '[COLOR=FF00B8E6]FF00B8E6[/COLOR]')
			setSetting('dialogs.button.color', 'FF00B8E6')
			setSetting('dialogs.button.color.display', '[COLOR=FF00B8E6]FF00B8E6[/COLOR]')
			setSetting('unaired.identify', 'FF34FF33')
			setSetting('unaired.identify.display', '[COLOR=FF34FF33]FF34FF33[/COLOR]')
			setSetting('playnext.background.color', 'FF000000')
			setSetting('playnext.background.color.display', '[COLOR=FF000000]FF000000[/COLOR]')
			setSetting('scraper.dialog.color', 'FFFFFF33')
			setSetting('scraper.dialog.color.display', '[COLOR=FFFFFF33]FFFFFF33[/COLOR]')
			setSetting('sources.highlight.color', 'FF4DFFFF')
			setSetting('sources.highlight.color.display', '[COLOR=FF4DFFFF]FF4DFFFF[/COLOR]')
			setSetting('sources.real-debrid.color', 'FFFF3334')
			setSetting('sources.real-debrid.color.display', '[COLOR=FFFF3334]FFFF3334[/COLOR]')
			setSetting('sources.alldebrid.color', 'FFFFB84E')
			setSetting('sources.alldebrid.color.display', '[COLOR=FFFFB84E]FFFFB84E[/COLOR]')
			setSetting('sources.premiumize.me.color', 'FF4700B4')
			setSetting('sources.premiumize.me.color.display', '[COLOR=FF4700B4]FF4700B4[/COLOR]')
			setSetting('sources.easynews.color', 'FF24B301')
			setSetting('sources.easynews.color.display', '[COLOR=FF24B301]FF24B301[/COLOR]')
			setSetting('sources.plexshare.color', 'FFAD34FF')
			setSetting('sources.plexshare.color.display', '[COLOR=FFAD34FF]FFAD34FF[/COLOR]')
			setSetting('sources.gdrive.color', 'FFFF4DFF')
			setSetting('sources.gdrive.color.display', '[COLOR=FFFF4DFF]FFFF4DFF[/COLOR]')
			setSetting('sources.filepursuit.color', 'FF00CC29')
			setSetting('sources.filepursuit.color.display', '[COLOR=FF00CC29]FF00CC29[/COLOR]')
			homeWindow.setProperty('umbrella.updateSettings', 'true')
			setSetting('umbrella.colorSecond', 'true')
			notification('Umbrella', 'Reloading addon due to new settings added.')
		if setting('umbrella.externalWarning') != 'true':
			setSetting('umbrella.externalWarning', 'true')
			from resources.help import help
			help.get('externalProviders')
		if setting('context.useUmbrellaContext') == 'true':
			homeWindow.setProperty('context.umbrella.showUmbrella', '[B][COLOR '+setting('highlight.color')+']Umbrella[/COLOR][/B] - ')
		else:
			homeWindow.setProperty('context.umbrella.showUmbrella', '')
		homeWindow.setProperty('context.umbrella.highlightcolor', setting('highlight.color'))
	except:
		from resources.lib.modules import log_utils
		log_utils.error()


def checkPlayNextEpisodes(): #no longer being called due to not really needing this setting set.
	try:
		if setting('enable.playnext') == 'true': #we have to check for the episodes settings now
			nextEpisode = jsloads(jsonrpc('{"jsonrpc":"2.0", "method":"Settings.GetSettingValue", "params":{"setting":"videoplayer.autoplaynextitem"}, "id":1}'))
			#selectAction = jsloads(jsonrpc('{"jsonrpc":"2.0", "method":"Settings.GetSettingValue", "params":{"setting":"myvideos.selectaction"}, "id":1}'))
			try:
				nextEpisodeSetting = nextEpisode.get('result')['value'][0]
			except:
				nextEpisodeSetting = 0
			if nextEpisodeSetting != 2:
				jsonrpc('{"jsonrpc":"2.0", "method":"Settings.SetSettingValue", "params":{"setting":"videoplayer.autoplaynextitem", "value":[2]}, "id":1}')
			if not xbmc.getCondVisibility('Window.IsActive(settings)'):
				if setting('play.mode.tv') != '1':
					setSetting('play.mode.tv', '1')
		else:pass
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def removeCorruptSettings():
    #added 12-18 to attempt to correct corrupted settings.xml files.
	try:
		if not yesnoDialog('Delete settings file to try to fix blank settings?', 'You will need to re-authenticate services.','' , '[B]Confirm Clear[/B]', 'Cancel', 'Yes') == 1: return
		deleteFile(settingsFile)
		current_profile = infoLabel('system.profilename')
		execute('LoadProfile(%s)' % current_profile)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def setSettingsDict(update_dict):
	if not isinstance(update_dict, dict): return
	len_items = len(update_dict)
	if len_items > 1: homeWindow.setProperty('umbrella.updateSettings', 'false')
	for idx, (key, val) in enumerate(update_dict.items(), 1):
		if idx == len_items: homeWindow.setProperty('umbrella.updateSettings', 'true')
		try: setSetting(key, val)
		except: pass

def setContextColors():
	#tell me i cannot do some shit again.
	try:
		homeWindow.setProperty('context.umbrella.highlightcolor', setting('highlight.color'))
	except:
		from resources.lib.modules import log_utils
		log_utils.error()

def checkModules():
	if setting('provider.external.enabled') == 'false':
		setSetting('external_provider.name', '')
		setSetting('external_provider.module', '')

def backToMain(folder):
	if folder == 'movies':
		url = 'plugin://plugin.video.umbrella/?action=movieNavigator&folderName=Discover%20Movies'
	elif folder =='tvshows':
		url = 'plugin://plugin.video.umbrella/?action=tvNavigator&folderName=Discover%20TV%20Shows'
	else:
		url = None
	if url: execute('Container.Refresh(%s)'% url)

def timeFunction(function, *args):
	from timeit import default_timer as timer
	from datetime import timedelta
	start = timer()
	try:
		exeFunction = function(*args)
	except:
		from resources.lib.modules import log_utils
		log_utils.error()
	stop = timer()
	from resources.lib.modules import log_utils
	log_utils.log('Function Timer: %s Time: %s' %(_get_function_name(function), timedelta(seconds=stop-start)),1)
	return exeFunction

def _get_function_name(function_instance):
	return re_sub(r'.+\smethod\s|.+function\s|\sat\s.+|\sof\s.+', '', repr(function_instance))
