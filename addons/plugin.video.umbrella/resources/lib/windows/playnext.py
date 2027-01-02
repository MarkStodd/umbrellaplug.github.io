# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""

import time
from datetime import datetime, timedelta
import xbmc
from resources.lib.modules.control import setting as getSetting, playerWindow
from json import dumps as jsdumps, loads as jsloads
from resources.lib.modules import tools
from resources.lib.windows.base import BaseDialog
from resources.lib.modules import control

monitor = control.monitor


class PlayNextXML(BaseDialog):
	def __init__(self, *args, **kwargs):
		BaseDialog.__init__(self, args)
		self.window_id = 3011
		self.meta = kwargs.get('meta')
		self.playing_file = self.getPlayingFile()
		self.duration = self.getTotalTime() - self.getTime()
		self.default_action = int(getSetting('playnext.default.action'))
		self.playNextBG = getSetting('playnext.background.color')
		self.source_color = getSetting('sources.highlight.color')
		self.is_online_credits = playerWindow.getProperty('umbrella.playnext.trigger') == 'online_credits'
		playerWindow.clearProperty('umbrella.playnext.trigger')
		self.countdown = int(getSetting('playnext.countdown') or 0)
		self.closed = False

	def onInit(self):
		playerWindow.setProperty('umbrella.playnextPlayPressed', str(0))
		self.set_properties()
		self.background_tasks()

	def run(self):
		self.doModal()
		self.clearProperties()

	def doClose(self):
		self.closed = True
		self.close()

	def onAction(self, action):
		if action in self.closing_actions or action in self.selection_actions:
			playerWindow.setProperty('umbrella.binge.episodes', '0')
			playerWindow.setProperty('umbrella.binge.start_ts', str(time.monotonic()))
			self.doClose()

	def onClick(self, control_id):
		if control_id == 3011: # Play Now
			playerWindow.setProperty('umbrella.playnextPlayPressed', str(1))
			playerWindow.setProperty('umbrella.binge.episodes', '0')
			playerWindow.setProperty('umbrella.binge.start_ts', str(time.monotonic()))
			if self.is_online_credits:
				playerWindow.setProperty('umbrella.credits_skipped_path', self.playing_file)
			from resources.lib.modules import log_utils
			log_utils.log('PlayNext Play Button! Playlist Position: %s Playlist Count: %s ' % (control.playlist.getposition(), control.playlist.size()), log_utils.LOGDEBUG)
			from resources.lib.modules.player import advance_playnext
			advance_playnext(self.playing_file)
			self.doClose()
		if control_id == 3012: # Stop playback
			playerWindow.clearProperty('umbrella.standalone.next')
			playerWindow.clearProperty('umbrella.playnext.transition')
			xbmc.executebuiltin('PlayerControl(Playlist.Clear)')
			xbmc.executebuiltin('PlayerControl(Stop)')
			playerWindow.clearProperty('umbrella.preResolved_nextUrl')
			self.doClose()
		if control_id == 3013: # Cancel/Close xml dialog
			playerWindow.setProperty('umbrella.binge.episodes', '0')
			playerWindow.setProperty('umbrella.binge.start_ts', str(time.monotonic()))
			self.doClose()

	def getTotalTime(self):
		if self.isPlaying():
			return xbmc.Player().getTotalTime() # total time of playing video
		else:
			return 0

	def getTime(self):
		if self.isPlaying():
			return xbmc.Player().getTime() # current position of playing video
		else:
			return 0

	def isPlaying(self):
		return xbmc.Player().isPlaying()

	def getPlayingFile(self):
		return xbmc.Player().getPlayingFile() if self.isPlaying() else ''

	def calculate_percent(self):
		return ((int(self.getTotalTime()) - int(self.getTime())) / max(1.0, float(self.duration))) * 100

	def background_tasks(self):
		try:
			if not self.playing_file:
				self.doClose()
				return
			try: progress_bar = self.getControlProgress(3014)
			except: progress_bar = None

			if self.is_online_credits and self.countdown > 0:
				effective_countdown = min(self.countdown, max(1, int(self.getTotalTime() - self.getTime()) - 2))
				self.setProperty('countdown_label', '%d:%02d' % divmod(effective_countdown, 60))
				self.setProperty('countdown_seconds', str(effective_countdown))
				self.setProperty('remaining', str(effective_countdown))
				if progress_bar is not None:
					progress_bar.setPercent(100.0)
				elapsed = 0.0
				prev = time.monotonic()
				while (
					elapsed < effective_countdown
					and not self.closed
					and self.playing_file == self.getPlayingFile()
					and int(self.getTotalTime()) - int(self.getTime()) > 2
					and not monitor.abortRequested()
				):
					xbmc.sleep(250)
					now = time.monotonic()
					dt = max(0.0, now - prev)
					prev = now
					if not xbmc.getCondVisibility('Player.Paused'):
						elapsed += dt
					rem_secs = max(0, int(effective_countdown - elapsed + 0.999))
					if progress_bar is not None:
						pct = max(0.0, ((effective_countdown - elapsed) / float(effective_countdown)) * 100.0)
						progress_bar.setPercent(pct)
					self.setProperty('countdown_label', '%d:%02d' % divmod(rem_secs, 60))
					self.setProperty('countdown_seconds', str(rem_secs))
					self.setProperty('remaining', str(rem_secs))

				if self.closed: return

				if self.default_action == 0 and self.playing_file == self.getPlayingFile():
					playerWindow.setProperty('umbrella.credits_skipped_path', self.playing_file)
					from resources.lib.modules.player import advance_playnext
					advance_playnext(self.playing_file)
			else:
				self.setProperty('countdown_label', '')
				self.setProperty('countdown_seconds', '')
				while (
					int(self.getTotalTime()) - int(self.getTime()) > 2
					and not self.closed
					and self.playing_file == self.getPlayingFile()
					and not monitor.abortRequested()
				):
					xbmc.sleep(500)
					if progress_bar is not None:
						progress_bar.setPercent(self.calculate_percent())
						self.setProperty('remaining', str(int(self.getTotalTime()) - int(self.getTime())))

				if self.closed: return

				# Continue at EOF through Kodi's playlist when attached. When detached
				# (getposition() == -1, e.g. setResolvedUrl / widget playback), Kodi has
				# no playlist to advance at EOF and would drop back to the episode list.
				if self.default_action == 0 and self.playing_file == self.getPlayingFile():
					if control.playlist.getposition() == -1:
						from resources.lib.modules.player import advance_playnext
						advance_playnext(self.playing_file)
					else:
						playerWindow.setProperty('umbrella.playnext.transition', 'true')

			if (self.default_action == 1 and self.playing_file == self.getPlayingFile()):
				playerWindow.clearProperty('umbrella.standalone.next')
				playerWindow.clearProperty('umbrella.playnext.transition')
				xbmc.executebuiltin('PlayerControl(Playlist.Clear)')
				xbmc.executebuiltin('PlayerControl(Stop)')

			if (self.default_action == 2 and self.playing_file == self.getPlayingFile()):
				xbmc.Player().pause()
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
		self.doClose()

	def set_properties(self):
		if self.meta is None: return
		try:
			self.setProperty('umbrella.highlight.color', self.source_color)
			self.setProperty('umbrella.tvshowtitle', self.meta.get('tvshowtitle'))
			self.setProperty('tvshowtitle', self.meta.get('tvshowtitle'))
			self.setProperty('title', self.meta.get('title'))
			self.setProperty('episode', str(self.meta.get('episode', '')))
			self.setProperty('season', str(self.meta.get('season', '')))
			self.setProperty('year', str(self.meta.get('year', '')))
			self.setProperty('rating', str(self.meta.get('rating', '')))
			self.setProperty('landscape', self.meta.get('landscape', ''))
			self.setProperty('fanart', self.meta.get('fanart', ''))
			self.setProperty('thumb', self.meta.get('thumb', ''))
			self.setProperty('umbrella.title', self.meta.get('title'))
			self.setProperty('umbrella.year', str(self.meta.get('year', '')))
			new_date = tools.convert_time(stringTime=str(self.meta.get('premiered', '')), formatInput='%Y-%m-%d', formatOutput='%m-%d-%Y', zoneFrom='utc', zoneTo='utc')
			self.setProperty('umbrella.premiered', new_date)
			self.setProperty('umbrella.season', str(self.meta.get('season', '')))
			self.setProperty('umbrella.episode', str(self.meta.get('episode', '')))
			self.setProperty('umbrella.rating', str(self.meta.get('rating', '')))
			self.setProperty('umbrella.landscape', self.meta.get('landscape', ''))
			self.setProperty('umbrella.fanart', self.meta.get('fanart', ''))
			self.setProperty('umbrella.thumb', self.meta.get('thumb', ''))
			self.setProperty('umbrella.episode_type', self.meta.get('episode_type'))
			try:
				next_duration = int(self.meta.get('duration')) if self.meta.get('duration') else ''
				self.setProperty('umbrella.duration', str(int(next_duration)))
				endtime = (datetime.now() + timedelta(seconds=next_duration)).strftime('%I:%M %p').lstrip('0') if next_duration else ''
				self.setProperty('umbrella.endtime', endtime)
			except:
				self.setProperty('umbrella.duration', '')
				self.setProperty('umbrella.endtime', '')
			self.setProperty('umbrella.playnext.background.color', self.playNextBG)
			if getSetting('playnext.hidebutton') == 'false':
				self.setProperty('umbrella.hidebutton','true')
			if getSetting('playnext.theme') == '1' or getSetting('playnext.theme') == '2' or getSetting('playnext.theme') == '3':
				myValue = ''
				try:
					myValue = jsloads(xbmc.executeJSONRPC('{"jsonrpc":"2.0", "method":"Settings.GetSkinSettingValue", "params":{"setting":"focuscolor.name"}, "id":1}'))['result']['value']
				except:
					myValue = ''
				cur_skin = getattr(control, 'current_skin', lambda: control.skin)()
				control.log('%s' % str(cur_skin),1)
				if cur_skin.startswith('skin.arctic.fuse'):
					gradientColor = xbmc.getInfoLabel('Skin.String(gradientcolor.name)') or 'ff00bfa5'
					if myValue != '':
						selectColor = myValue
					else:
						selectColor = 'ffff0099'
				elif cur_skin in ('skin.arctic.horizon.2',):
					gradientColor = xbmc.getInfoLabel('Skin.String(gradientcolor.name)') or 'ff00bfa5'
					if myValue != '':
						selectColor = myValue
					else:
						selectColor = 'ff0091ea'
				else:
					gradientColor = xbmc.getInfoLabel('Skin.String(gradientcolor.name)') or 'ff00bfa5'
					selectColor = xbmc.getInfoLabel('Skin.String(focuscolor.name)') or 'ff0091ea'
			else:
				gradientColor = xbmc.getInfoLabel('Skin.String(gradientcolor.name)') or 'ff00bfa5'
				selectColor = xbmc.getInfoLabel('Skin.String(focuscolor.name)') or 'ff0091ea'
			self.setProperty('skin.gradientColor', gradientColor)
			self.setProperty('skin.selectColor', selectColor)
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
