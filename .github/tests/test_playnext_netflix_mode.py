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

	parent_pkgs = {}
	for fullname, mod_obj in (
		('resources.lib.modules.control', control),
		('resources.lib.modules.log_utils', log_utils),
		('resources.lib.modules.tools', tools),
		('resources.lib.windows.base', base_mod),
		('resources.lib.modules.player', player_mod),
	):
		parent_name, attr_name = fullname.rsplit('.', 1)
		parent_mod = sys.modules.get(parent_name)
		if parent_mod is not None:
			parent_pkgs[(parent_name, attr_name)] = (parent_mod, getattr(parent_mod, attr_name, _NO_ATTR))
			setattr(parent_mod, attr_name, mod_obj)

	return {
		'props': props,
		'settings': settings,
		'playlist_state': playlist_state,
		'player_state': player_state,
		'executed': executed,
		'player_mod': player_mod,
		'control': control,
		'parent_pkgs': parent_pkgs,
	}


_NO_ATTR = object()


def _restore_parent_pkgs(parent_pkgs):
	for (_, attr_name), (parent_mod, old_val) in (parent_pkgs or {}).items():
		if old_val is _NO_ATTR:
			try: delattr(parent_mod, attr_name)
			except AttributeError: pass
		else:
			setattr(parent_mod, attr_name, old_val)


class TestPlayNextNetflixMode(unittest.TestCase):
	def setUp(self):
		self._saved_modules = dict(sys.modules)
		for mod in list(sys.modules.keys()):
			if mod.startswith('resources.lib.windows.playnext'):
				sys.modules.pop(mod, None)
		self.env = _install_kodi_stubs()

	def tearDown(self):
		_restore_parent_pkgs(self.env.get('parent_pkgs'))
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


class TestPlayerBingeAndTrigger(unittest.TestCase):
	def setUp(self):
		self._saved_modules = dict(sys.modules)
		for mod in list(sys.modules.keys()):
			if mod.startswith('resources.lib.modules.player') or mod.startswith('resources.lib.windows.playnext'):
				sys.modules.pop(mod, None)
		self.env = _install_kodi_stubs()
		# Remove stubbed player so we can import the real resources.lib.modules.player
		sys.modules.pop('resources.lib.modules.player', None)
		if 'resources.lib.modules' in sys.modules and hasattr(sys.modules['resources.lib.modules'], 'player'):
			delattr(sys.modules['resources.lib.modules'], 'player')
		for mod_name in (
			'resources.lib.modules.playcount',
			'resources.lib.modules.trakt',
			'resources.lib.modules.subtitles',
			'resources.lib.database.cache',
			'resources.lib.database.metacache',
			'resources.lib.database.traktsync',
			'resources.lib.modules.library',
			'resources.lib.modules.sources',
		):
			if mod_name not in sys.modules:
				m = types.ModuleType(mod_name)
				m.Bookmarks = MagicMock()
				m.clear_local_bookmarks = lambda *a, **kw: None
				m.fetch = lambda *a, **kw: None
				m.fetch_bookmarks = lambda *a, **kw: None
				sys.modules[mod_name] = m
		# Ensure control has everything player.py imports at top level
		ctrl = sys.modules['resources.lib.modules.control']
		ctrl.homeWindow = self.env['control'].homeWindow
		ctrl.playerWindow = self.env['control'].playerWindow
		ctrl.existsPath = lambda p: False
		ctrl.dataPath = '/tmp'
		ctrl.makeFile = lambda p: None
		ctrl.traktSyncFile = '/tmp/traktsync.db'
		ctrl.joinPath = os.path.join
		ctrl.transPath = lambda p: p
		ctrl.addonInfo = lambda k: ''
		ctrl.sleep = lambda ms: None
		ctrl.condVisibility = lambda c: True
		ctrl.jsonrpc = lambda *a, **kw: '{}'
		ctrl.getUmbrellaVersion = lambda: '6.8.06'
		ctrl.lang = lambda *a, **kw: ''

	def tearDown(self):
		_restore_parent_pkgs(self.env.get('parent_pkgs'))
		sys.modules.clear()
		sys.modules.update(self._saved_modules)

	def _make_player(self):
		from resources.lib.modules import player as player_mod
		player_mod.playerWindow = self.env['control'].playerWindow
		player_mod.getSetting = self.env['control'].setting
		player_mod.control.playlist = self.env['control'].playlist
		player_mod.xbmc = sys.modules['xbmc']
		p = object.__new__(player_mod.Player)
		p.stillwatching_count = 3
		p.offset = '0'
		p.custom_rewatch = False
		p.traktCredentials = False
		p.simklCredentials = False
		p.mdblistCredentials = False
		p.customCredentials = False
		p.floppyCredentials = False
		p.scrobCredentials = False
		p.punchplayCredentials = False
		p.debuglog = False
		p.play_next_triggered = False
		p.watched_during_playback = False
		p.media_length = 1320.0
		p.current_time = 1260.0
		p.segment_credits = 1250.0
		p.segment_credits_segments = [(1250.0, 1320.0)]
		p.segment_post_credits = None
		p._programmatic_seek_until = 0.0
		p.getTotalTime = lambda: p.media_length
		p.getTime = lambda: p.current_time
		return player_mod, p

	def test_isStill_watching_requires_both_count_and_min_minutes(self):
		player_mod, _ = self._make_player()
		pn = object.__new__(player_mod.PlayNext)
		pn.stillwatching_count = 3
		now = 100000.0
		orig_mono = time.monotonic
		time.monotonic = lambda: now
		try:
			# 3 episodes x 22m = 66m (< 90m) -> False
			self.env['settings']['stillwatching.min.minutes'] = '90'
			self.env['props']['umbrella.binge.episodes'] = '3'
			self.env['props']['umbrella.binge.start_ts'] = str(now - 66 * 60)
			self.assertFalse(pn.isStill_watching())

			# 5 episodes x 22m = 110m (>= 90m) -> True
			self.env['props']['umbrella.binge.episodes'] = '5'
			self.env['props']['umbrella.binge.start_ts'] = str(now - 110 * 60)
			self.assertTrue(pn.isStill_watching())

			# 3 episodes x 45m = 135m (>= 90m) -> True
			self.env['props']['umbrella.binge.episodes'] = '3'
			self.env['props']['umbrella.binge.start_ts'] = str(now - 135 * 60)
			self.assertTrue(pn.isStill_watching())

			# min_minutes = 0 -> episode count only
			self.env['settings']['stillwatching.min.minutes'] = '0'
			self.env['props']['umbrella.binge.episodes'] = '3'
			self.env['props']['umbrella.binge.start_ts'] = str(now - 60)
			self.assertTrue(pn.isStill_watching())
		finally:
			time.monotonic = orig_mono

	def test_post_credits_guard_clears_vs_sets_online_credits_trigger(self):
		player_mod, _ = self._make_player()

		# No post-credits -> action == 'credits' -> sets online_credits
		_, action, _ = player_mod._resolve_credit_skip(
			1250.0, 1320.0, None, 1320.0
		)
		self.assertEqual(action, 'credits')

		# With post-credits -> action == 'post_credits' -> not 'credits'
		_, action_pc, _ = player_mod._resolve_credit_skip(
			1200.0, 1260.0, (1260.0, 1320.0), 1320.0
		)
		self.assertEqual(action_pc, 'post_credits')

	def test_manual_seek_chapter_and_pause_reset_binge_while_programmatic_seek_does_not(self):
		_, p = self._make_player()

		# Programmatic seek within window does NOT reset
		self.env['props']['umbrella.binge.episodes'] = '4'
		p._programmatic_seek_until = time.monotonic() + 5.0
		p.onPlayBackSeek(100000, 1000)
		self.assertEqual(self.env['props']['umbrella.binge.episodes'], '4')

		# Manual seek outside window DOES reset
		p._programmatic_seek_until = 0.0
		p.onPlayBackSeek(100000, 1000)
		self.assertEqual(self.env['props']['umbrella.binge.episodes'], '0')

		# Chapter seek DOES reset
		self.env['props']['umbrella.binge.episodes'] = '4'
		p.onPlayBackSeekChapter(2)
		self.assertEqual(self.env['props']['umbrella.binge.episodes'], '0')

		# Manual pause DOES reset even when watched_during_playback=True
		self.env['props']['umbrella.binge.episodes'] = '4'
		p.watched_during_playback = True
		p.play_next_triggered = False
		p.onPlayBackPaused()
		self.assertEqual(self.env['props']['umbrella.binge.episodes'], '0')

	def test_onAVStarted_preserves_segment_lookup_on_fresh_player(self):
		_, p = self._make_player()
		p.av_started_ran = False
		p.media_type = 'episode'
		p._playback_path = None
		p._playback_generation = 1
		p.segment_credits = 1646.23
		p.segment_lookup_complete = True
		p.skip_intro_lookup_started = True
		p.preScrape_triggered = True
		p.isPlayback = lambda: False
		p.onPlayBackStopped_ran = True  # exit early after state init
		p.getPlayingFile = lambda: 'plugin://plugin.video.umbrella/?ep=1'

		p.onAVStarted()

		self.assertEqual(p.segment_credits, 1646.23)
		self.assertTrue(p.segment_lookup_complete)
		self.assertTrue(p.skip_intro_lookup_started)
		self.assertTrue(p.preScrape_triggered)
		self.assertEqual(p._playback_generation, 1)

	def test_onAVStarted_resets_segment_lookup_on_episode_transition(self):
		_, p = self._make_player()
		p.av_started_ran = False
		p.media_type = 'episode'
		p._playback_path = 'plugin://plugin.video.umbrella/?ep=1'
		p._playback_generation = 1
		p.segment_credits = 1646.23
		p.segment_lookup_complete = True
		p.skip_intro_lookup_started = True
		p.preScrape_triggered = True
		p.isPlayback = lambda: False
		p.onPlayBackStopped_ran = True  # exit early after state init
		p.getPlayingFile = lambda: 'plugin://plugin.video.umbrella/?ep=2'

		p.onAVStarted()

		self.assertIsNone(p.segment_credits)
		self.assertFalse(p.segment_lookup_complete)
		self.assertFalse(p.skip_intro_lookup_started)
		self.assertFalse(p.preScrape_triggered)
		self.assertEqual(p._playback_generation, 2)

	def test_aura_xmls_have_exclusive_label_and_visible_circle(self):
		import re
		base = os.path.join(ADDON_ROOT, 'resources', 'skins', 'Default', '1080i')
		for name in (
			'auraplaynext.xml',
			'auraplaynext2.xml',
			'auraplaynext_stillwatching.xml',
			'auraplaynext_stillwatching2.xml',
		):
			with open(os.path.join(base, name), 'r', encoding='utf-8') as f:
				text = f.read()
			label_blocks = re.findall(
				r'<control type="label">(?:(?!</control>).)*?Player\.TimeRemaining\(ss\)(?:(?!</control>).)*?</control>',
				text,
				re.DOTALL,
			)
			self.assertTrue(label_blocks, f'No Player.TimeRemaining(ss) label in {name}')
			for blk in label_blocks:
				self.assertIn('String.IsEmpty(Window().Property(countdown_seconds)) +', blk)
				self.assertNotIn('!String.IsEmpty(Window().Property(countdown_seconds)) |', blk)
			self.assertIn('!String.IsEmpty(Window().Property(countdown_seconds)) |', text)

	def test_sendFinishedItemState_promotes_credits_skipped_path(self):
		player_mod, p = self._make_player()
		p._playback_path = 'plugin://plugin.video.umbrella/?ep=1'
		p.media_length = 1800.0
		p.current_time = 1500.0  # 83% < 90%
		p.name = 'Show S01E01'
		p.year = '2026'
		p.media_type = 'episode'
		p.imdb = 'tt1234567'
		p.tmdb = '123'
		p.tvdb = '456'
		p.season = '1'
		p.episode = '1'
		p.markwatched_percentage = 90
		p.DBID = None
		player_mod.playerWindow.setProperty('umbrella.credits_skipped_path', p._playback_path)

		p._sendFinishedItemState()

		self.assertEqual(p.current_time, 1800.0)
		self.assertEqual(player_mod.playerWindow.getProperty('umbrella.credits_skipped_path'), '')

	def test_stillwatching_default_action_pause_resets_binge_streak(self):
		self.env['props']['umbrella.playnext.trigger'] = 'online_credits'
		self.env['props']['umbrella.binge.episodes'] = '3'
		self.env['settings']['playnext.countdown'] = '1'
		self.env['settings']['stillwatching.default.action'] = '2'  # Pause

		from resources.lib.windows.playnext_stillwatching import StillWatchingXML
		dlg = StillWatchingXML()

		times = iter([200.0, 201.5])
		orig_mono = time.monotonic
		time.monotonic = lambda: next(times, 205.0)
		try:
			dlg.background_tasks()
		finally:
			time.monotonic = orig_mono

		self.assertEqual(self.env['player_state']['paused_calls'], 1)
		self.assertEqual(self.env['props'].get('umbrella.binge.episodes'), '0')

	def test_display_xml_does_not_increment_binge_when_not_fullscreen(self):
		player_mod, _ = self._make_player()
		pn = object.__new__(player_mod.PlayNext)
		pn.stillwatching_count = 3
		pn.enable_playnext = True
		pn.getPlayingFile = lambda: 'plugin://plugin.video.umbrella/?ep=1'
		pn.isPlayingVideo = lambda: True
		pn.getNext_meta = lambda: {'title': 'Next'}
		self.env['props']['umbrella.binge.episodes'] = '2'
		self.env['props']['umbrella.playnext.trigger'] = 'online_credits'

		orig_vis = sys.modules['xbmc'].getCondVisibility
		sys.modules['xbmc'].getCondVisibility = lambda c: False if c == 'Window.IsVisible(fullscreenvideo)' else True
		try:
			pn.display_xml()
		finally:
			sys.modules['xbmc'].getCondVisibility = orig_vis

		self.assertEqual(self.env['props'].get('umbrella.binge.episodes'), '2')
		self.assertEqual(self.env['props'].get('umbrella.playnext.trigger', ''), '')

	def test_guess_video_mimetype_and_manifest_skip(self):
		player_mod, _ = self._make_player()
		self.assertEqual(
			player_mod._guess_video_mimetype('https://cdn.example.com/file.mkv?token=1|User-Agent=Kodi'),
			'video/x-matroska',
		)
		self.assertEqual(
			player_mod._guess_video_mimetype('https://cdn.example.com/file.MP4|Referer=x'),
			'video/mp4',
		)
		self.assertIsNone(player_mod._guess_video_mimetype('https://cdn.example.com/master.m3u8'))
		self.assertIsNone(player_mod._guess_video_mimetype('https://cdn.example.com/manifest.mpd'))

	def test_post_credits_defers_playnext_until_past_credit_target(self):
		player_mod, p = self._make_player()
		p.media_length = 1860.0
		p.segment_credits = 1795.63
		p.segment_credits_segments = [(1795.63, 1840.0)]
		p.segment_post_credits = (1845.0, 1858.0)

		# Before credit_target (1845.0): defers without launching Play Next
		p.current_time = 1800.0
		p.play_next_triggered = False
		self.env['executed'].clear()
		self.assertTrue(p._evaluate_playnext_online_credits(60.0))
		self.assertFalse(p.play_next_triggered)
		self.assertEqual(self.env['executed'], [])

		# Past credit_target (1845.0) and dialog closed: fires EOF-wait Play Next
		p.current_time = 1846.0
		player_mod.playerWindow.clearProperty('umbrella.skipintro.dialog')
		self.assertTrue(p._evaluate_playnext_online_credits(14.0))
		self.assertTrue(p.play_next_triggered)
		self.assertEqual(player_mod.playerWindow.getProperty('umbrella.playnext.trigger'), '')
		self.assertEqual(
			self.env['executed'],
			['RunPlugin(plugin://plugin.video.umbrella/?action=play_nextWindowXML)'],
		)

		# Mid-credits scene with a later credits segment: defers even past first segment
		p.segment_credits = 1700.0
		p.segment_credits_segments = [(1700.0, 1730.0), (1780.0, 1855.0)]
		p.segment_post_credits = None
		p.current_time = 1732.0
		p.play_next_triggered = False
		self.env['executed'].clear()
		self.assertTrue(p._evaluate_playnext_online_credits(128.0))
		self.assertFalse(p.play_next_triggered)
		self.assertEqual(self.env['executed'], [])

	def test_playnext_empty_playing_file_bails_without_advancing(self):
		self.env['player_state']['playing'] = False
		self.env['props']['umbrella.playnext.trigger'] = 'online_credits'
		from resources.lib.windows.playnext import PlayNextXML
		dlg = PlayNextXML()
		self.assertEqual(dlg.playing_file, '')
		dlg.background_tasks()
		self.assertTrue(dlg.closed)
		self.assertEqual(self.env['player_mod'].advance_calls, [])
		self.assertEqual(self.env['player_state']['paused_calls'], 0)

	def test_sendFinishedItemState_uses_live_false_ignoring_next_episode_getTime(self):
		player_mod, p = self._make_player()
		p._playback_path = 'plugin://plugin.video.umbrella/?ep=1'
		p.media_length = 1800.0
		p.current_time = 1800.0
		p.isPlayback = lambda: True
		p.getTime = lambda: 0.5  # simulates next episode already started!
		p.getTotalTime = lambda: 1800.0
		p.name = 'Show S01E01'
		p.year = '2026'
		p.media_type = 'episode'
		p.imdb = 'tt1234567'
		p.tmdb = '123'
		p.tvdb = '456'
		p.season = '1'
		p.episode = '1'
		p.markwatched_percentage = 90
		p.DBID = None
		self.env['settings']['scrobble.source'] = '0'

		playcount_mod = sys.modules['resources.lib.modules.playcount']
		playcount_mod.markEpisodeDuringPlayback = MagicMock()
		wc_mod = types.ModuleType('resources.lib.database.watchedcache')
		wc_mod.delete_progress = MagicMock()
		orig_wc = sys.modules.get('resources.lib.database.watchedcache')
		sys.modules['resources.lib.database.watchedcache'] = wc_mod
		try:
			p._sendFinishedItemState()
		finally:
			if orig_wc is None:
				sys.modules.pop('resources.lib.database.watchedcache', None)
			else:
				sys.modules['resources.lib.database.watchedcache'] = orig_wc

		self.assertEqual(p.current_time, 1800.0)
		self.assertTrue(p.watched_during_playback)
		playcount_mod.markEpisodeDuringPlayback.assert_called_once()
		wc_mod.delete_progress.assert_called_once()

	def test_post_credits_long_scene_defers_playnext_until_within_playnext_time(self):
		player_mod, p = self._make_player()
		p.media_length = 1860.0
		p.playnext_time = 60
		p.segment_credits = 1700.0
		p.segment_credits_segments = [(1700.0, 1730.0)]
		p.segment_post_credits = (1735.0, 1855.0)
		player_mod.playerWindow.clearProperty('umbrella.skipintro.dialog')

		# Long post-credits scene (120s left > 60s playnext_time): defer overlay
		p.current_time = 1740.0
		p.play_next_triggered = False
		self.env['executed'].clear()
		self.assertTrue(p._evaluate_playnext_online_credits(120.0))
		self.assertFalse(p.play_next_triggered)
		self.assertEqual(self.env['executed'], [])

		# Within playnext_time (45s left <= 60s): trigger Play Next
		p.current_time = 1815.0
		self.assertTrue(p._evaluate_playnext_online_credits(45.0))
		self.assertTrue(p.play_next_triggered)
		self.assertEqual(
			self.env['executed'],
			['RunPlugin(plugin://plugin.video.umbrella/?action=play_nextWindowXML)'],
		)


if __name__ == '__main__':
	unittest.main()
