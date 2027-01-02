# -*- coding: utf-8 -*-
import os
import sys
import time
import types
import unittest
from unittest.mock import MagicMock

ADDON_ROOT = os.path.abspath(
	os.path.join(os.path.dirname(__file__), '..', '..', 'addons', 'plugin.video.umbrella')
)
LIB_ROOT = os.path.join(ADDON_ROOT, 'resources', 'lib')
if LIB_ROOT not in sys.path:
	sys.path.insert(0, LIB_ROOT)


def _install_kodi_stubs():
	"""Install minimal Kodi/Umbrella stubs so player & window modules import cleanly."""
	props = {}
	settings = {
		'playnext.countdown': '10',
		'playnext.default.action': '0',
		'stillwatching.default.action': '2',
		'stillwatching.count': '3',
		'stillwatching.min.minutes': '90',
		'playnext.background.color': 'FF000000',
		'sources.highlight.color': 'FFFFFFFF',
	}
	playlist_state = {'position': 0, 'size': 5}
	player_state = {
		'playing': True,
		'file': 'plugin://plugin.video.umbrella/?ep=1',
		'total_time': 1800.0,
		'time': 1600.0,
		'paused': False,
		'paused_calls': 0,
	}
	executed = []

	class FakeWindow:
		def __init__(self, *args, **kwargs):
			pass

		def getProperty(self, key):
			return props.get(key, '')

		def setProperty(self, key, val):
			props[key] = str(val)

		def clearProperty(self, key):
			props.pop(key, None)

	class FakePlaylist:
		def getposition(self):
			return playlist_state['position']

		def size(self):
			return playlist_state['size']

		def __getitem__(self, idx):
			item = MagicMock()
			item.getPath.return_value = 'plugin://plugin.video.umbrella/?ep=%d' % (idx + 1)
			return item

	class FakePlayer:
		def isPlaying(self):
			return player_state['playing']

		def isPlayingVideo(self):
			return player_state['playing']

		def getPlayingFile(self):
			return player_state['file']

		def getTotalTime(self):
			return player_state['total_time']

		def getTime(self):
			return player_state['time']

		def pause(self):
			player_state['paused_calls'] += 1

		def seekTime(self, t):
			player_state['time'] = t

	class FakeMonitor:
		def abortRequested(self):
			return False

		def waitForAbort(self, sec):
			return False

	xbmc = types.ModuleType('xbmc')
	xbmc.Player = FakePlayer
	xbmc.Monitor = FakeMonitor
	xbmc.sleep = lambda ms: None
	xbmc.executebuiltin = lambda cmd: executed.append(cmd)
	xbmc.getCondVisibility = lambda cond: player_state['paused'] if cond == 'Player.Paused' else True
	xbmc.getInfoLabel = lambda lbl: ''
	xbmc.LOGDEBUG = 0
	xbmc.LOGWARNING = 1
	xbmc.LOGERROR = 2

	xbmcgui = types.ModuleType('xbmcgui')
	xbmcgui.Window = FakeWindow
	xbmcgui.WindowXMLDialog = type('WindowXMLDialog', (), {'__init__': lambda self, *a, **kw: None})

	xbmcaddon = types.ModuleType('xbmcaddon')
	xbmcaddon.Addon = lambda *a, **kw: MagicMock()

	xbmcvfs = types.ModuleType('xbmcvfs')
	xbmcvfs.translatePath = lambda p: p

	sys.modules['xbmc'] = xbmc
	sys.modules['xbmcgui'] = xbmcgui
	sys.modules['xbmcaddon'] = xbmcaddon
	sys.modules['xbmcvfs'] = xbmcvfs

	# Stub resources.lib.modules.control
	control = types.ModuleType('resources.lib.modules.control')
	control.playerWindow = FakeWindow()
	control.homeWindow = FakeWindow()
	control.playlist = FakePlaylist()
	control.setting = lambda k: settings.get(k, '')
	control.skin = 'skin.estuary'
	control.log = lambda *a, **kw: None
	control.hide = lambda: None
	control.monitor = FakeMonitor()
	control.addonInstalled = lambda *a, **kw: False
	sys.modules['resources.lib.modules.control'] = control

	# Stub log_utils, tools, windows.base
	log_utils = types.ModuleType('resources.lib.modules.log_utils')
	log_utils.LOGDEBUG = 0
	log_utils.LOGWARNING = 1
	log_utils.log = lambda *a, **kw: None
	log_utils.error = lambda *a, **kw: None
	sys.modules['resources.lib.modules.log_utils'] = log_utils

	tools = types.ModuleType('resources.lib.modules.tools')
	tools.convert_time = lambda **kw: ''
	sys.modules['resources.lib.modules.tools'] = tools

	base_mod = types.ModuleType('resources.lib.windows.base')

	class FakeBaseDialog:
		closing_actions = [10]
		selection_actions = [7]

		def __init__(self, *args, **kwargs):
			self._props = {}
			self._progress = MagicMock()

		def setProperty(self, k, v):
			self._props[k] = str(v)

		def getProperty(self, k):
			return self._props.get(k, '')

		def getControlProgress(self, cid):
			return self._progress

		def close(self):
			pass

		def clearProperties(self):
			pass

	base_mod.BaseDialog = FakeBaseDialog
	sys.modules['resources.lib.windows.base'] = base_mod

	# Stub player module's advance_playnext
	player_mod = types.ModuleType('resources.lib.modules.player')
	player_mod.advance_calls = []

	def fake_advance(expected_path=None):
		player_mod.advance_calls.append(expected_path)
		return True

	player_mod.advance_playnext = fake_advance
	sys.modules['resources.lib.modules.player'] = player_mod

	return {
		'props': props,
		'settings': settings,
		'playlist_state': playlist_state,
		'player_state': player_state,
		'executed': executed,
		'player_mod': player_mod,
		'control': control,
	}


class TestPlayNextNetflixMode(unittest.TestCase):
	def setUp(self):
		self._saved_modules = dict(sys.modules)
		for mod in list(sys.modules.keys()):
			if mod.startswith('resources.lib.windows.playnext'):
				sys.modules.pop(mod, None)
		self.env = _install_kodi_stubs()

	def tearDown(self):
		sys.modules.clear()
		sys.modules.update(self._saved_modules)

	def test_playnext_online_credits_countdown_advances_attached_and_sets_credits_skipped(self):
		self.env['props']['umbrella.playnext.trigger'] = 'online_credits'
		self.env['settings']['playnext.countdown'] = '2'
		self.env['playlist_state']['position'] = 1  # attached playlist

		from resources.lib.windows.playnext import PlayNextXML
		dlg = PlayNextXML()
		self.assertTrue(dlg.is_online_credits)
		self.assertEqual(self.env['props'].get('umbrella.playnext.trigger', ''), '')

		# Simulate monotonic clock advancing past 2s
		times = iter([100.0, 100.5, 101.5, 102.5])
		orig_mono = time.monotonic
		time.monotonic = lambda: next(times, 105.0)
		try:
			dlg.background_tasks()
		finally:
			time.monotonic = orig_mono

		self.assertEqual(dlg.getProperty('countdown_label'), '0:00')
		self.assertEqual(
			self.env['props'].get('umbrella.credits_skipped_path'),
			self.env['player_state']['file'],
		)
		self.assertEqual(self.env['player_mod'].advance_calls, [self.env['player_state']['file']])

	def test_playnext_countdown_capped_to_remaining_video_minus_2(self):
		self.env['props']['umbrella.playnext.trigger'] = 'online_credits'
		self.env['settings']['playnext.countdown'] = '30'
		self.env['player_state']['total_time'] = 100.0
		self.env['player_state']['time'] = 95.0  # 5s left -> capped to 3s

		from resources.lib.windows.playnext import PlayNextXML
		dlg = PlayNextXML()
		# Abort immediately after first property set by closing on sleep
		orig_sleep = sys.modules['xbmc'].sleep
		sys.modules['xbmc'].sleep = lambda ms: setattr(dlg, 'closed', True)
		try:
			dlg.background_tasks()
		finally:
			sys.modules['xbmc'].sleep = orig_sleep

		self.assertEqual(dlg.getProperty('countdown_label'), '0:03')
		self.assertEqual(dlg.getProperty('countdown_seconds'), '3')

	def test_playnext_countdown_freezes_while_paused(self):
		self.env['props']['umbrella.playnext.trigger'] = 'online_credits'
		self.env['settings']['playnext.countdown'] = '5'
		self.env['player_state']['paused'] = True

		from resources.lib.windows.playnext import PlayNextXML
		dlg = PlayNextXML()

		ticks = {'n': 0}
		def fake_sleep(ms):
			ticks['n'] += 1
			if ticks['n'] >= 3:
				dlg.closed = True

		orig_sleep = sys.modules['xbmc'].sleep
		sys.modules['xbmc'].sleep = fake_sleep
		times = iter([10.0, 11.0, 12.0, 13.0])
		orig_mono = time.monotonic
		time.monotonic = lambda: next(times, 15.0)
		try:
			dlg.background_tasks()
		finally:
			sys.modules['xbmc'].sleep = orig_sleep
			time.monotonic = orig_mono

		# Elapsed stayed 0 while paused, so countdown remained at 0:05
		self.assertEqual(dlg.getProperty('countdown_label'), '0:05')
		self.assertEqual(self.env['player_mod'].advance_calls, [])

	def test_playnext_fallback_and_zero_countdown_use_legacy_eof_and_set_transition(self):
		# Fallback trigger (no umbrella.playnext.trigger) on attached playlist
		self.env['playlist_state']['position'] = 2
		self.env['player_state']['total_time'] = 100.0
		self.env['player_state']['time'] = 99.0  # <= 2s left, exits loop immediately

		from resources.lib.windows.playnext import PlayNextXML
		dlg = PlayNextXML()
		dlg.background_tasks()

		self.assertEqual(dlg.getProperty('countdown_label'), '')
		self.assertEqual(self.env['props'].get('umbrella.playnext.transition'), 'true')
		self.assertEqual(self.env['player_mod'].advance_calls, [])

	def test_playnext_cancel_closes_without_advancing(self):
		self.env['props']['umbrella.playnext.trigger'] = 'online_credits'
		from resources.lib.windows.playnext import PlayNextXML
		dlg = PlayNextXML()
		dlg.onClick(3013)
		self.assertTrue(dlg.closed)
		self.assertEqual(self.env['player_mod'].advance_calls, [])

	def test_stillwatching_default_action_stop_on_online_credits_countdown(self):
		self.env['props']['umbrella.playnext.trigger'] = 'online_credits'
		self.env['settings']['playnext.countdown'] = '1'
		self.env['settings']['stillwatching.default.action'] = '1'  # Stop

		from resources.lib.windows.playnext_stillwatching import StillWatchingXML
		dlg = StillWatchingXML()

		times = iter([200.0, 201.5])
		orig_mono = time.monotonic
		time.monotonic = lambda: next(times, 205.0)
		try:
			dlg.background_tasks()
		finally:
			time.monotonic = orig_mono

		self.assertIn('PlayerControl(Stop)', self.env['executed'])

	def test_stillwatching_dismiss_resets_binge_streak(self):
		self.env['props']['umbrella.binge.episodes'] = '4'
		self.env['props']['umbrella.binge.start_ts'] = '10.0'

		from resources.lib.windows.playnext_stillwatching import StillWatchingXML
		dlg = StillWatchingXML()
		dlg.onClick(3013)

		self.assertEqual(self.env['props'].get('umbrella.binge.episodes'), '0')
		self.assertTrue(dlg.closed)


if __name__ == '__main__':
	unittest.main()
