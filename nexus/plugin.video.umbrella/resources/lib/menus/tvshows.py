# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""


from datetime import datetime, timedelta
import time
from json import dumps as jsdumps, loads as jsloads
import re
import xbmc
from threading import Thread
from urllib.parse import quote_plus, urlencode, parse_qsl, urlparse, urlsplit
from resources.lib.database import cache
from resources.lib.modules import cleangenre, log_utils
from resources.lib.modules import control
from resources.lib.modules.playcount import getTVShowOverlay, getShowCount, getSeasonIndicators, bulk_get_trakt_season_indicators
from resources.lib.modules.lazy_modules import (
	metacache, fanarttv_cache, traktsync, simklsync, customtraktsync, floppysync, scrobsync, punchplaysync,
	tmdb_tvshows as tmdb_indexer, FanartTv,
	client, trakt, mdblist, simkl, customtrakt, floppy, scrob, punchplay, tmdb4,
)
from resources.lib.modules import views
from resources.lib.database import artwork as customArtwork

getLS = control.lang
getSetting = control.setting
LOGINFO = log_utils.LOGINFO
homeWindow = control.homeWindow

# Bump when the fields stored in a Custom show progress snapshot change, so older ones rebuild.
CUSTOM_PROGRESS_SNAPSHOT_FORMAT = 2


def _new_season_premiere(progress, show_seasons):
	"""Air date of the season the viewer starts next, when they finished the season before it.
	Mirrors Progress Episodes, which lists a new season's first episode at the top for a week."""
	try:
		seasons = {int(s.get('number', 0)): s for s in (progress or {}).get('seasons', []) if int(s.get('number', 0)) > 0}
		started = [n for n, s in seasons.items() if int(s.get('completed', 0)) > 0]
		if not started: return ''
		furthest = max(started)
		if int(seasons[furthest].get('completed', 0)) < int(seasons[furthest].get('aired', 0)): return ''
		upcoming = seasons.get(furthest + 1)
		if not upcoming or int(upcoming.get('aired', 0)) < 1 or int(upcoming.get('completed', 0)) > 0: return ''
		for item in (show_seasons or {}).get('seasons', []):
			if int(item.get('season_number', -1)) == furthest + 1: return str(item.get('air_date') or '')
	except (TypeError, ValueError, KeyError): pass
	return ''


class TVshows:
	def __init__(self, notifications=True):
		self.list = []
		self.page_limit = getSetting('page.item.limit')
		self.genre_limit = getSetting('limit.imdb.genres')
		self.search_page_limit = getSetting('search.page.limit')
		self.lang = control.apiLanguage()['tmdb']
		self.traktlang = control.apiLanguage()['trakt']
		self.notifications = notifications
		self.enable_fanarttv = getSetting('enable.fanarttv') == 'true'
		self.prefer_tmdbArt = getSetting('prefer.tmdbArt') == 'true'
		self.unairedcolor = getSetting('unaired.identify')
		self.showunaired = getSetting('showunaired') == 'true'
		self.tvshows_show_year = getSetting('tvshows.show.year') == 'true'
		self.highlight_color = control.setting('highlight.color')
		self.date_time = datetime.now()
		self.today_date = (self.date_time).strftime('%Y-%m-%d')
		self.tvdb_key = getSetting('tvdb.apikey')
		self.user = str(self.tvdb_key)
		self.useContainerTitles = getSetting('enable.containerTitles') == 'true'
		self.trakt_directProgressScrape = getSetting('services.directProgress.scrape') == 'true'
		self.trakt_progress_hours = int(getSetting('cache.traktprogress'))
		self.watched_progress = getSetting('tvshows.progress.watched') == 'true'
		if datetime.today().month > 6:
			traktyears='years='+str(datetime.today().year)
		else:
			traktyears='years='+str(int(datetime.today().year-1))+'-'+str(datetime.today().year)
		self.imdb_link = 'https://www.imdb.com'
		self.persons_link = 'https://www.imdb.com/search/name/?count=100&name='
		self.personlist_link = 'https://www.imdb.com/search/name/?count=100&gender=male,female'
		self.popular_link = 'https://www.imdb.com/search/title/?title_type=tv_series,tv_miniseries&num_votes=100,&release_date=,date[0]&sort=moviemeter,asc&count=%s&start=1' % self.genre_limit
		self.airing_link = 'https://www.imdb.com/search/title/?title_type=tv_episode&release_date=date[1],date[0]&sort=moviemeter,asc&count=%s&start=1' % self.genre_limit
		self.active_link = 'https://www.imdb.com/search/title/?title_type=tv_series,tv_miniseries&num_votes=10,&production_status=active&sort=moviemeter,asc&count=%s&start=1' % self.genre_limit
		self.premiere_link = 'https://www.imdb.com/search/title/?title_type=tv_series,tv_miniseries&languages=en&num_votes=10,&release_date=date[60],date[0]&sort=release_date,desc&count=%s&start=1' % self.genre_limit
		self.rating_link = 'https://www.imdb.com/search/title/?title_type=tv_series,tv_miniseries&num_votes=5000,&release_date=,date[0]&sort=user_rating,desc&count=%s&start=1' % self.genre_limit
		self.views_link = 'https://www.imdb.com/search/title/?title_type=tv_series,tv_miniseries&num_votes=100,&release_date=,date[0]&sort=num_votes,desc&count=%s&start=1' % self.genre_limit
		self.person_link = 'https://www.imdb.com/search/title/?title_type=tv_series,tv_miniseries&release_date=,date[0]&role=%s&sort=year,desc&count=%s&start=1' % ('%s', self.genre_limit)
		self.genre_link = 'https://www.imdb.com/search/title/?title_type=tv_series,tv_miniseries&num_votes=3000,&release_date=,date[0]&genres=%s&sort=%s&count=%s&start=1' % ('%s', self.imdb_sort(type='imdbshows'), self.genre_limit)
		self.keyword_link = 'https://www.imdb.com/search/title/?title_type=tv_series,tv_miniseries&release_date=,date[0]&keywords=%s&sort=%s&count=%s&start=1' % ('%s', self.imdb_sort(type='imdbshows'),self.genre_limit)
		self.language_link = 'https://www.imdb.com/search/title/?title_type=tv_series,tv_miniseries&num_votes=100,&production_status=released&primary_language=%s&sort=%s&count=%s&start=1' % ('%s', self.imdb_sort(type='imdbshows'), self.genre_limit)
		self.certification_link = 'https://www.imdb.com/search/title/?title_type=tv_series,tv_miniseries&release_date=,date[0]&certificates=%s&sort=%s&count=%s&start=1' % ('%s', self.imdb_sort(type='imdbshows'), self.genre_limit)
		self.year_link = 'https://www.imdb.com/search/title/?title_type=tv_series,tv_miniseries&num_votes=100,&production_status=released&year=%s,%s&sort=moviemeter,asc&count=%s&start=1' % ('%s', '%s', self.genre_limit)
		self.imdblist_link = 'https://www.imdb.com/list/%s/?view=detail&sort=%s&title_type=tvSeries,tvMiniSeries&start=1' % ('%s', self.imdb_sort())

		self.trakt_user = getSetting('trakt.user.name').strip()
		self.traktCredentials = trakt.getTraktCredentialsInfo()
		self.simklCredentials = simkl.getSimKLCredentialsInfo()
		self.trakt_link = 'https://api.trakt.tv'
		self.search_link = 'https://api.trakt.tv/search/show?limit=%s&page=1&query=' % self.search_page_limit
		self.traktlists_link = 'https://api.trakt.tv/users/me/lists'
		self.traktlikedlists_link = 'https://api.trakt.tv/users/likes/lists?limit=1000000' # used by library import only
		self.traktwatchlist_link = 'https://api.trakt.tv/users/me/watchlist/shows?limit=%s&page=1' % self.page_limit # this is now a dummy link for pagination to work
		self.simklwatchlist_link = 'https://api.simkl.com/watchlist/shows?limit=%s&page=1' % self.page_limit # this is now a dummy link for pagination to work
		self.simkldropped_link = 'https://api.simkl.com/dropped/shows?limit=%s&page=1' % self.page_limit
		self.simklhistory_link = 'https://api.simkl.com/history/shows?limit=%s&page=1' % self.page_limit
		self.simklonhold_link = 'https://api.simkl.com/onhold/shows?limit=%s&page=1' % self.page_limit
		self.simklwatching_link = 'https://api.simkl.com/watching/shows?limit=%s&page=1' % self.page_limit
		self.simklprogress_link = 'https://api.simkl.com/progress/shows?limit=%s&page=1' % self.page_limit
		self.traktcollection_link = 'https://api.trakt.tv/users/me/collection/shows?limit=%s&page=1' % self.page_limit # this is now a dummy link for pagination to work
		self.traktlist_link = 'https://api.trakt.tv/users/%s/lists/%s/items/shows?limit=%s&page=1' % ('%s', '%s', self.page_limit) # local pagination, limit and page used to advance, pulled from request
		self.progress_link = 'https://api.trakt.tv/sync/watched/shows?limit=250&page=1'
		self.progresstv_link = 'https://api.trakt.tv/users/me/watched/shows?extended=progress'
		self.trakt_genres = 'https://api.trakt.tv/genres/shows/'
		self.traktanticipated_link = 'https://api.trakt.tv/shows/anticipated?limit=%s&page=1' % self.page_limit 
		self.trakttrending_link = 'https://api.trakt.tv/shows/trending?limit=%s&page=1' % self.page_limit
		self.traktmostplayed_link = 'https://api.trakt.tv/shows/played/weekly?limit=%s&page=1' % self.page_limit
		self.traktmostwatched_link = 'https://api.trakt.tv/shows/watched/weekly?limit=%s&page=1' % self.page_limit
		if getSetting('trakt.useLanguage') == 'true':
			self.trakttrending_link = 'https://api.trakt.tv/shows/trending?page=1&limit=%s&languages=%s' % (self.page_limit, self.traktlang)
			self.trakttrending_recent_link = 'https://api.trakt.tv/shows/trending?page=1&limit=%s&%s&languages=%s' % (self.page_limit, traktyears, self.traktlang)
			self.traktpopular_link = 'https://api.trakt.tv/shows/popular?page=1&limit=%s&languages=%s' % (self.page_limit, self.traktlang)
			self.traktrecommendations_link = 'https://api.trakt.tv/recommendations/shows?limit=40&languages=%s' % self.traktlang
		else:
			self.trakttrending_link = 'https://api.trakt.tv/shows/trending?page=1&limit=%s' % self.page_limit
			self.trakttrending_recent_link = 'https://api.trakt.tv/shows/trending?page=1&limit=%s&%s' % (self.page_limit, traktyears)
			self.traktpopular_link = 'https://api.trakt.tv/shows/popular?page=1&limit=%s' % self.page_limit
			self.traktrecommendations_link = 'https://api.trakt.tv/recommendations/shows?limit=40'
		self.showspecials = getSetting('tv.specials') == 'true'
		self.trakt_popularLists_link = 'https://api.trakt.tv/lists/popular?limit=40&page=1' # use limit=40 due to filtering out Movie only lists
		self.trakt_trendingLists_link = 'https://api.trakt.tv/lists/trending?limit=40&page=1'
		

		self.tvmaze_link = 'https://www.tvmaze.com'
		self.tmdb_key = getSetting('tmdb.apikey')
		if self.tmdb_key == '' or self.tmdb_key is None:
			self.tmdb_key = 'edde6b5e41246ab79a2697cd125e1781'
		self.tmdb_session_id = getSetting('tmdb.sessionid')
		use_tmdb = getSetting('tmdb.baseaddress') == 'true'
		if use_tmdb:
			tmdb_base = "https://api.tmdb.org"
			self.tmdb_link = 'https://api.tmdb.org'
		else:
			tmdb_base = "https://api.themoviedb.org"
			self.tmdb_link = 'https://api.themoviedb.org'
		self.tmdb_similar = tmdb_base+'/3/tv/%s/similar?api_key=%s&language=en-US&region=US&page=1'
		self.tmdb_recentday = tmdb_base+'/3/trending/tv/day?api_key=%s&language=en-US&region=US&page=1'
		self.tmdb_recentweek = tmdb_base+'/3/trending/tv/week?api_key=%s&language=en-US&region=US&page=1'
		self.search_tmdb_link = tmdb_base+'/3/search/tv?api_key=%s&language=en-US&query=%s&region=US&page=1'% ('%s','%s')
		self.tmdb_userlists_link = tmdb_base+'/3/account/{account_id}/lists?api_key=%s&language=en-US&session_id=%s&page=1' % ('%s', self.tmdb_session_id) # used by library import only
		self.tmdb_popular_link = tmdb_base+'/3/tv/popular?api_key=%s&language=en-US&region=US&page=1'
		self.tmdb_toprated_link = tmdb_base+'/3/tv/top_rated?api_key=%s&language=en-US&region=US&page=1'
		self.tmdb_ontheair_link = tmdb_base+'/3/tv/on_the_air?api_key=%s&language=en-US&region=US&page=1'
		self.tmdb_airingtoday_link = tmdb_base+'/3/tv/airing_today?api_key=%s&language=en-US&region=US&page=1'
		self.tmdb_newshows = tmdb_base+'/3/discover/tv?api_key=%s&with_original_language=en&language=en-US&region=US&sort_by=popularity.desc&first_air_date.gte=%s&first_air_date.lte=%s&page=1' % ('%s', (self.date_time-timedelta(days=31)).strftime('%Y-%m-%d'), self.date_time.strftime('%Y-%m-%d'))
		self.tmdb_networks_link = tmdb_base+'/3/discover/tv?api_key=%s&with_networks=%s&sort_by=%s&page=1' % ('%s', '%s', self.tmdb_DiscoverSort())
		useLanguage = getSetting('useLanguageforOriginal') == 'true'
		useorigincountries = getSetting('useOriginCountries') == 'true'
		link_addon = ''
		if useLanguage: link_addon = '&with_original_language=%s' % self.lang
		if useorigincountries: link_addon + '&with_origin_country=%s' % (getSetting('originCountry', 'US'))
		self.tmdb_genre_link = tmdb_base+'/3/discover/tv?api_key=%s&with_genres=%s&include_null_first_air_dates=false&sort_by=%s&page=1' % ('%s', '%s', self.tmdb_DiscoverSort()) + link_addon
		self.anime_link = tmdb_base+'/3/discover/tv?api_key=%s&with_genres=16&with_original_language=ja&include_null_first_air_dates=false&sort_by=%s&page=1' % ('%s', self.tmdb_DiscoverSort())
		self.tmdb_year_link = tmdb_base+'/3/discover/tv?api_key=%s&language=en-US&include_null_first_air_dates=false&first_air_date_year=%s&sort_by=popularity.desc&vote_count.gte=20&page=1' % ('%s', '%s') + link_addon
		self.tmdb_recommendations = tmdb_base+'/3/tv/%s/recommendations?api_key=%s&language=en-US&region=US&page=1'
		self.tmdb_person_search = tmdb_base+'/3/search/person?api_key=%s&query=%s&language=en-US&page=1&include_adult=true' % ('%s','%s')
		self.mbdlist_list_items = 'https://api.mdblist.com/lists/%s/items?page=1'
		self.mbdlist_official_items = 'https://api.mdblist.com/lists/official/%s/items?mediatype=show&page=1'
		self.simkltrendingtoday_link = 'https://api.simkl.com/tv/trending/today?client_id=%s&extended=tmdb' % '%s'
		self.simkltrendingweek_link = 'https://api.simkl.com/tv/trending/week?client_id=%s&extended=tmdb' % '%s'
		self.simkltrendingmonth_link = 'https://api.simkl.com/tv/trending/month?client_id=%s&extended=tmdb'% '%s'
		self.imdblist_hours = 168
		self.trakt_hours = int(getSetting('cache.traktother'))
		self.traktpopular_hours = int(getSetting('cache.traktpopular'))
		self.trakttrending_hours = int(getSetting('cache.trakttrending'))
		self.traktuserlist_hours = int(getSetting('cache.traktuserlist'))
		self.tmdbrecentday_hours = int(getSetting('cache.tmdbrecentday'))
		self.tmdbrecentweek_hours = int(getSetting('cache.tmdbrecentweek'))
		self.simkl_hours = int(getSetting('cache.simkl'))
		self.mdblist_hours = int(getSetting('cache.mdblist'))
		# Ticket is in to add this feature but currently not available
		# self.tmdb_certification_link = 'https://api.themoviedb.org/3/discover/tv?api_key=%s&language=en-US&certification_country=US&certification=%s&sort_by=%s&page=1' % ('%s', '%s', self.tmdb_DiscoverSort())
		self.hide_watched_in_widget = getSetting('enable.umbrellahidewatched') == 'true'
		self.collection_hideWatched = getSetting('trakt.collection.hideWatched') == 'true'
		self.useFullContext = getSetting('enable.umbrellawidgetcontext') == 'true'
		self.showCounts = getSetting('tvshows.episodecount') == 'true'
		self.useContainerTitles = getSetting('enable.containerTitles') == 'true'
		self.is_widget = 'plugin' not in control.infoLabel('Container.PluginName')
		self.simkl_link = 'https://api.simkl.com'
		self.prefer_fanArt = getSetting('prefer.fanarttv') == 'true'
		self.mdblist_authed = getSetting('mdblist.token') != ''
		self.customCredentials = customtrakt.getCustomCredentialsInfo()
		self.floppyCredentials = floppy.getFloppyCredentialsInfo()
		self.scrobCredentials = scrob.getScrobCredentialsInfo()
		self.punchplayCredentials = punchplay.getPunchPlayCredentialsInfo()
		self.tmdbv4Credentials = tmdb4.getTMDbV4CredentialsInfo()

	def _fetch_trakt_trending_enriched(self, url, trakt_user='', idx=True):
		"""Fetch Trakt trending shows and enrich metadata in one cacheable unit."""
		saved = self.list
		try:
			items = self.trakt_list(url, trakt_user or self.trakt_user, '') or []
			if idx and items:
				self.list = items
				self.worker()
				items = self.list or []
			return items
		finally:
			self.list = saved

	def _get_trakt_trending_swr(self, url, idx=True, ttl_hours=None):
		"""Stale-while-revalidate for Trakt Show catalogs via shared helper."""
		from resources.lib.database import trakt_queue
		return trakt_queue.get_trakt_trending_swr(self, 'trakt_trending_shows', url, idx=idx, ttl_hours=ttl_hours)

	def _get_trakt_user_list_swr(self, url, idx=True):
		"""Stale-while-revalidate for /users/me/ Trakt Show lists."""
		from resources.lib.database import trakt_queue
		return trakt_queue.get_trakt_user_list_swr(self, 'trakt_user_list_shows', url, idx=idx)

	def get(self, url, idx=True, create_directory=True, folderName=''):
		self.list = []
		try:
			try: url = getattr(self, url + '_link')
			except: pass
			try: u = urlparse(url).netloc.lower()
			except: pass
			if url == 'favourites_tvshows':
				return self.favouriteTVShows(folderName=folderName)
			if url == 'traktbasedonrecent':
				return self.trakt_based_on_recent(folderName=folderName)
			elif url == 'traktbasedonsimilar':
				return self.trakt_based_on_similar(folderName=folderName)
			elif url == 'tmdbrecentday':
				return self.tmdb_trending_recentday(folderName=folderName)
			elif url == 'tmdbrecentweek':
				return self.tmdb_trending_recentweek(folderName=folderName)
			elif url == 'tmdb_newshows':
				return self.tmdb_new_shows(folderName=folderName)
			elif u in self.search_tmdb_link and url != 'tmdbrecentday' and url != 'tmdbrecentweek' and url != 'tmdb_newshows' and url != 'favourites_tvshows':
				return self.getTMDb(url, folderName=folderName)
			elif u in (self.simkltrendingweek_link or u in self.simkltrendingmonth_link or u in self.simkltrendingtoday_link) and url != 'favourites_tvshows':
				if 'watchlist' in url: return self.simklPlantowatch(url, folderName=folderName)
				if 'history' in url: return self.simklCompleted(url, folderName=folderName)
				if 'dropped' in url: return self.simklDropped(url, folderName=folderName)
				if 'onhold' in url: return self.simklOnhold(url, folderName=folderName)
				if 'watching' in url: return self.simklWatching(url, folderName=folderName)
				else: return self.getSimkl(url, folderName=folderName)
			if u in self.trakt_link and '/users/' in url:
				try:
					if '/users/me/' not in url: raise Exception()
					if '/collection/' in url: return self.traktCollection(url, folderName=folderName)
					if '/watchlist/' in url: return self.traktWatchlist(url, folderName=folderName)
					self.list = self._get_trakt_user_list_swr(url, idx=idx)
				except:
					self.list = self.trakt_userList(url, create_directory=False)
					if idx: self.worker()
				self.sort()
			elif u in self.trakt_link and self.search_link in url:
				self.list = cache.get(self.trakt_list, 0, url, self.trakt_user, folderName)
				if idx: self.worker()
			elif u in self.trakt_link and 'trending' in url:
				self.list = self._get_trakt_trending_swr(url, idx=idx)
			elif u in self.trakt_link:
				self.list = self._get_trakt_trending_swr(url, idx=idx, ttl_hours=self.trakt_hours)
			elif u in self.imdb_link and ('/user/' in url or '/list/' in url):
				isRatinglink=False
				self.list = cache.get(self.imdb_list, 0, url, isRatinglink, folderName)
				if idx: self.worker()
				# self.sort() # switched to request sorting for imdb
			elif u in self.imdb_link:
				self.list = cache.get(self.imdb_genre_list, self.imdblist_hours, url, folderName)
				if idx: self.worker()
			elif u in self.mbdlist_list_items:
				self.list = self.mdb_list_items(url, create_directory=False, folderName=folderName)
				if idx: self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32002, message=33049)
	def getMBDTopLists(self, create_directory=True, folderName=''):
		self.list = []
		try:
			self.list = cache.get(self.mbd_top_lists, self.mdblist_hours)
			if self.list is None: self.list = []
			if create_directory: self.addDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()
	def getMDBOfficialLists(self, create_directory=True, folderName=''):
		self.list = []
		try:
			self.list = cache.get(self.mbd_official_lists, self.mdblist_hours)
			if self.list is None: self.list = []
			if create_directory: self.addDirectory(self.list, folderName=folderName)
			return self.list
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
	def mbd_official_lists(self):
		try:
			listType = 'show'
			items = mdblist.getMDBOfficialLists(self, listType)
			next = ''
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
		for item in items:
			try:
				list_name = item.get('params', {}).get('list_name', '')
				slug = item.get('unique_ids', {}).get('slug', '')
				list_count = item.get('params', {}).get('list_count', '')
				list_url = self.mbdlist_official_items % slug
				label = '%s - (%s)' % (list_name, list_count)
				self.list.append({'name': label, 'url': list_url, 'list_name': list_name, 'list_id': slug, 'context': list_url, 'next': next, 'image': 'mdblist.png', 'icon': 'mdblist.png', 'action': 'tvshows&folderName=%s' % quote_plus(list_name)})
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
		return self.list
	def getTMDb(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try: url = getattr(self, url + '_link')
			except: pass
			try: u = urlparse(url).netloc.lower()
			except: pass
			is_collection_url = '/list/' in url or '/account/' in url
			if u in self.tmdb_link and is_collection_url:
				if getSetting('tmdb.paginate.lists') != 'true':
					all_items = []
					current_url = url
					while current_url:
						page_items = tmdb_indexer().tmdb_collections_list(current_url) or []
						if not page_items: break
						next_url = page_items[0].get('next', '')
						for item in page_items: item['next'] = ''
						all_items.extend(page_items)
						if not next_url: break
						current_url = next_url
					self.list = all_items
				else:
					self.list = cache.get(tmdb_indexer().tmdb_collections_list, 0, url)
			elif u in self.tmdb_link and not is_collection_url:
				self.list = tmdb_indexer().tmdb_list(url) # caching handled in list indexer
			if self.list is None: self.list = []
			# Only re-sort locally for curated list/account URLs, which have no inherent
			# order of their own. Discover-style URLs (Networks, Genres, Originals, etc.)
			# already come back sorted by tmdb_DiscoverSort()'s sort_by param, and a local
			# re-sort here (defaulting to alphabetical) was silently clobbering that order.
			if create_directory and is_collection_url: self.sort(type='shows.tmdblist')
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName, isCollection=is_collection_url)
			return self.list
		except:
			
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32002, message=33049)
    
	def getSimkl(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try: url = getattr(self, url + '_link')
			except: pass
			try: u = urlparse(url).netloc.lower()
			except: pass
			if u in self.simkltrendingweek_link or u in self.simkltrendingmonth_link or u in self.simkltrendingtoday_link:
				self.list = cache.get(simkl.simkl_list, self.simkl_hours, url)
			if self.list is None: self.list = []
			next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32002, message=33049)

	def getAnime(self, folderName=''):
		self.list = []
		try:
			self.list = cache.get(simkl.simkl_anime_list, self.simkl_hours, 'anime')
			if self.list is None: self.list = []
			self.worker()
			self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32002, message=33049)

	def getTVmaze(self, url, idx=True, folderName=''):
		from resources.lib.indexers import tvmaze
		self.list = []
		try:
			try: url = getattr(self, url + '_link')
			except: pass
			self.list = cache.get(tvmaze.TVshows().tvmaze_list, 168, url)
			# if idx: self.worker() ## TVMaze has it's own full list builder.
			if self.list is None: self.list = []
			if idx: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications: control.notification(title=32002, message=33049)

	def getTraktPublicLists(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try: url = getattr(self, url + '_link')
			except: pass
			if '/popular' in url:
				self.list = cache.get(self.trakt_public_list, self.traktpopular_hours, url)
			elif '/trending' in url:
				
				log_utils.log('TraktPublicLists Hours Used: %s' % str(self.trakttrending_hours), log_utils.LOGDEBUG)
				self.list = cache.get(self.trakt_public_list, self.trakttrending_hours, url)
			else:
				self.list = cache.get(self.trakt_public_list, self.trakt_hours, url) #trakt other
			if self.list is None: self.list = []
			if create_directory: self.addDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()
	
	def trakt_based_on_recent(self, create_directory=True, folderName=''):
		self.list = []
		try:
			historyurl = 'https://api.trakt.tv/users/me/history/shows?limit=20&page=1'
			randomItems = self.trakt_list(historyurl, self.trakt_user, folderName)
			if not randomItems: return
			import random
			item = randomItems[random.randint(0, len(randomItems) - 1)]
			url = self.tmdb_recommendations % (item.get('tmdb'), '%s')
			self.list = tmdb_indexer().tmdb_list(url)
			if self.useContainerTitles:
				try: 
					folderName=getLS(40257)+' '+item.get('title')
					control.setHomeWindowProperty('umbrella.tvrecent', str(getLS(40257)+' '+item.get('title')))
				except: pass
			next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()
			return

	def trakt_based_on_similar(self, create_directory=True, folderName=''):
		self.list = []
		try:
			historyurl = 'https://api.trakt.tv/users/me/history/shows?limit=20&page=1'
			randomItems = self.trakt_list(historyurl, self.trakt_user, folderName)
			if not randomItems: return
			import random
			item = randomItems[random.randint(0, len(randomItems) - 1)]
			url = self.tmdb_similar % (item.get('tmdb'), '%s')
			self.list = tmdb_indexer().tmdb_list(url)
			if self.useContainerTitles:
				try: 
					folderName=getLS(40259)+' '+item.get('title')
					control.setHomeWindowProperty('umbrella.tvsimilar', str(getLS(40257)+' '+item.get('title')))
				except: pass
			next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()
			return self.list

	def tmdb_trending_recentday(self, create_directory=True, folderName=''):
		self.list = []
		try:
			url = self.tmdb_recentday
			#self.list = tmdb_indexer().tmdb_list(url)
			self.list = cache.get(tmdb_indexer().tmdb_list,self.tmdbrecentday_hours, url)
			next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()
			return

	def tmdb_trending_recentweek(self, create_directory=True, folderName=''):
		self.list = []
		try:
			url = self.tmdb_recentweek
			#self.list = tmdb_indexer().tmdb_list(url)
			self.list = cache.get(tmdb_indexer().tmdb_list,self.tmdbrecentweek_hours, url)
			next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()
			return

	def tmdb_new_shows(self, create_directory=True, folderName=''):
		self.list = []
		try:
			url = self.tmdb_newshows
			self.list = cache.get(tmdb_indexer().tmdb_list, self.tmdbrecentday_hours, url)
			next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()
			return

	def traktHiddenManager(self, idx=True):
		control.busy()
		folderName = ''
		try:
			if trakt.getProgressActivity() > cache.timeout(self.trakt_list, self.progress_link, self.trakt_user, folderName): raise Exception()
			self.list = cache.get(self.trakt_list, 24, self.progress_link, self.trakt_user, folderName)
		except: self.list = cache.get(self.trakt_list, 0, self.progress_link, self.trakt_user, folderName)

		if self.list is None: self.list = []
		indicators_cache = bulk_get_trakt_season_indicators(self.list) if self.list else {}
		for i in self.list:
			imdb, tvdb = i.get('imdb'), i.get('tvdb')
			cache_key = (str(imdb or ''), str(tvdb or ''))
			if cache_key in indicators_cache:
				indicators = indicators_cache[cache_key]
			else:
				try: indicators = getSeasonIndicators(imdb, tvdb, tmdb=i.get('tmdb', ''), allow_live_refresh=False)
				except: indicators = None
			count = getShowCount(indicators[1], imdb, tvdb) if indicators else None
			i.update({'watched_count': count})
		try:
			hidden = traktsync.fetch_hidden_progress()
			hidden = [str(i['tvdb']) for i in hidden]
			for i in self.list: i.update({'isHidden': 'true'}) if i['tvdb'] in hidden else i.update({'isHidden': ''})
			if idx: self.worker()
			self.list = sorted(self.list, key=lambda k: re.sub(r'(^the |^a |^an )', '', k['tvshowtitle'].lower()), reverse=False)
			self.list = sorted(self.list, key=lambda k: k['isHidden'], reverse=True)
			control.hide()
			from resources.lib.windows.trakthidden_manager import TraktHiddenManagerXML
			window = TraktHiddenManagerXML('trakthidden_manager.xml', control.addonPath(control.addonId()), results=self.list)
			chosen_hide, chosen_unhide = window.run()
			del window
			if chosen_unhide:
				success = trakt.unHideItems(chosen_unhide)
				if success: control.notification(title='Trakt Hidden Progress Manager', message='Successfully Unhid %s Item%s' % (len(chosen_unhide), 's' if len(chosen_unhide) >1 else ''))
			if chosen_hide:
				success = trakt.hideItems(chosen_hide)
				if success: control.notification(title='Trakt Hidden Progress Manager', message='Successfully Hid %s Item%s' % (len(chosen_hide), 's' if len(chosen_hide) >1 else ''))
		except:
			
			log_utils.error()
			control.hide()

	def collectionManager(self):
		try:
			control.busy()
			self.list = traktsync.fetch_collection('shows_collection')
			self.worker()
			self.sort()
			# self.list = sorted(self.list, key=lambda k: re.sub(r'(^the |^a |^an )', '', k['tvshowtitle'].lower()), reverse=False)
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				# refresh = 'plugin.video.umbrella' in control.infoLabel('Container.PluginName')
				trakt.removeCollectionItems('shows', selected_items)
		except:
			
			log_utils.error()
			control.hide()

	def watchlistManager(self):
		try:
			control.busy()
			self.list = traktsync.fetch_watch_list('shows_watchlist')
			self.worker()
			self.sort(type='shows.watchlist')
			# self.list = sorted(self.list, key=lambda k: re.sub(r'(^the |^a |^an )', '', k['tvshowtitle'].lower()), reverse=False)
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				# refresh = 'plugin.video.umbrella' in control.infoLabel('Container.PluginName')
				trakt.removeWatchlistItems('shows', selected_items)
		except:
			
			log_utils.error()
			control.hide()

	def mdblistWatchlistManager(self):
		try:
			from resources.lib.modules import mdblist
			from resources.lib.database import mdbsync as _mdbsync
			control.busy()
			self.list = _mdbsync.fetch_watch_list('shows_watchlist')
			for item in self.list:
				item['trakt'] = item.get('imdb', '')
			self.worker()
			self.sort(type='shows.watchlist')
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				mdblist.removeWatchlistItems('shows', selected_items)
		except:
			log_utils.error()
			control.hide()

	def mdblistCollectionManager(self):
		try:
			from resources.lib.modules import mdblist
			from resources.lib.database import mdbsync as _mdbsync
			control.busy()
			self.list = _mdbsync.fetch_collection('shows_collection')
			for item in self.list:
				item['trakt'] = item.get('imdb', '')
			self.worker()
			self.sort(type='shows.watchlist')
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				mdblist.removeCollectionItems('shows', selected_items)
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
			control.hide()

	def mdblistDroppedManager(self):
		try:
			from resources.lib.modules import mdblist
			from resources.lib.database import mdbsync as _mdbsync
			control.busy()
			self.list = _mdbsync.fetch_dropped('shows_dropped')
			if not self.list:
				self.list = mdblist.get_user_dropped() or []
				if self.list: _mdbsync.insert_dropped(self.list, 'shows_dropped')
			for item in self.list:
				item['trakt'] = item.get('imdb', '')
			self.worker()
			self.sort(type='shows.watchlist')
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				mdblist.removeDroppedItems(selected_items)
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
			control.hide()

	def scrobDroppedManager(self):
		try:
			from resources.lib.modules import scrob
			control.busy()
			self.list = scrob.get_dropped('shows')
			for item in self.list: item['trakt'] = item.get('tmdb', '')
			self.worker()
			self.sort(type='shows.watchlist')
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				scrob.remove_dropped_items(selected_items, 'shows')
				control.trigger_widget_refresh()
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
			control.hide()

	def punchplayDroppedManager(self):
		try:
			from resources.lib.modules import punchplay
			control.busy()
			self.list = punchplay.get_dropped('shows')
			for item in self.list: item['trakt'] = item.get('tmdb', '')
			self.worker()
			self.sort(type='shows.watchlist')
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				punchplay.remove_dropped_items(selected_items, 'shows')
				control.trigger_widget_refresh()
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
			control.hide()

	def sort(self, type='shows'):
		try:
			if not self.list: return
			attribute = int(getSetting('sort.%s.type' % type) or '0')
			reverse = int(getSetting('sort.%s.order' % type) or '0') == 1
			if attribute == 0: 
				if type == 'progress':
					reverse = True
					attribute = 6
				else:
					reverse = False # Sorting Order is not enabled when sort method is "Default"
			if attribute > 0:
				if attribute == 1:
					try: self.list = sorted(self.list, key=lambda k: re.sub(r'(^the |^a |^an )', '', k['tvshowtitle'].lower()), reverse=reverse)
					except: self.list = sorted(self.list, key=lambda k: re.sub(r'(^the |^a |^an )', '', k['title'].lower()), reverse=reverse)
				elif attribute == 2: self.list = sorted(self.list, key=lambda k: float(k['rating']), reverse=reverse)
				elif attribute == 3: self.list = sorted(self.list, key=lambda k: int(str(k['votes']).replace(',', '')), reverse=reverse)
				elif attribute == 4:
					for i in range(len(self.list)):
						if 'premiered' not in self.list[i]: self.list[i]['premiered'] = ''
					self.list = sorted(self.list, key=lambda k: k['premiered'], reverse=reverse)
				elif attribute == 5:
					for i in range(len(self.list)):
						if 'added' not in self.list[i]: self.list[i]['added'] = ''
					self.list = sorted(self.list, key=lambda k: k['added'], reverse=reverse)
				elif attribute == 6:
					nolastPlayed = []
					for i in range(len(self.list)):
						if 'lastplayed' not in self.list[i]:
							self.list[i]['lastplayed'] = ''
							log_utils.log('TVShow Last Played Blank Title: %s' % self.list[i].get('title', ''), 1)
					#self.list = sorted(self.list, key=lambda k: k['lastplayed'], reverse=reverse)
					if self.list:
						_iso_re = re.compile(r'^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})')
						def _parse_lastplayed(k):
							lp = k.get('lastplayed')
							if not lp:
								return ''
							# Some providers' raw timestamps don't match either expected
							# format (e.g. an unexpected double-fraction like
							# "...25.000.000Z") or omit trailing "Z" (Scrob's raw
							# datetime.isoformat() shape) — matching the YYYY-MM-DDTHH:MM:SS
							# prefix handles all of them without 200+ strptime() calls.
							m = _iso_re.match(lp)
							if m:
								return m.group(1)
							for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
								try: return time.strftime('%Y-%m-%dT%H:%M:%S', time.strptime(lp, fmt))
								except ValueError: continue
							return ''
						self.list = sorted(self.list, key=_parse_lastplayed, reverse=reverse)
			elif reverse:
				self.list = list(reversed(self.list))
		except:

			log_utils.error()

	def imdb_sort(self, type='shows'):
		sort = int(getSetting('sort.%s.type' % type) or '0')
		imdb_sort = 'list_order' if type == 'shows.watchlist' else 'moviemeter'
		if sort == 1: imdb_sort = 'alpha'
		elif sort == 2: imdb_sort = 'user_rating'
		elif sort == 3: imdb_sort = 'num_votes'
		elif sort == 4: imdb_sort = 'release_date'
		elif sort in (5, 6): imdb_sort = 'date_added'
		imdb_sort_order = ',asc' if (int(getSetting('sort.%s.order' % type) or '0') == 0 or sort == 0) else ',desc'
		sort_string = imdb_sort + imdb_sort_order
		return sort_string

	def tmdb_DiscoverSort(self):
		sort = int(getSetting('sort.shows.type'))
		tmdb_sort = 'popularity' # default sort=0
		if sort == 1: tmdb_sort = 'title'
		elif sort == 2: tmdb_sort = 'vote_average'
		elif sort == 3: tmdb_sort = 'vote_count'
		elif sort in (4, 5, 6): tmdb_sort = 'primary_release_date'
		if sort == 0:
			# "Default" is meant to mean popularity, and its order control is disabled
			# in settings (no user could have consciously chosen Ascending here) — always
			# show most-popular-first rather than trusting sort.shows.order's raw stored
			# value, which a settings.xml default fix alone didn't reliably propagate to
			# already-installed users.
			tmdb_sort_order = '.desc'
		else:
			tmdb_sort_order = '.asc' if (int(getSetting('sort.shows.order')) == 0) else '.desc'
		sort_string = tmdb_sort + tmdb_sort_order
		if sort == 2: sort_string = sort_string + '&vote_count.gte=500'
		return sort_string

	def search(self, folderName=''):
		from resources.lib.menus import navigator
		from resources.lib.modules import search_history
		navigator.Navigator().addDirectoryItem(getLS(32603) % self.highlight_color, 'tvSearchnew', 'search.png', 'DefaultAddonsSearch.png', isFolder=False)
		if self.useContainerTitles: control.setContainerName(folderName)
		from sqlite3 import dbapi2 as database
		dbcon = dbcur = None
		delete_option = False
		try:
			if not control.existsPath(control.dataPath): control.makeFile(control.dataPath)
			dbcon = database.connect(control.searchFile)
			dbcur = dbcon.cursor()
			sort_mode = getSetting('search.history.sort') or '0'
			date_headers = (str(sort_mode) == '1' and getSetting('search.history.dateheaders') == 'true')
			entries = search_history.fetch_display_entries(dbcur, 'tvshow', sort_mode=sort_mode, date_headers=date_headers)
			dbcon.commit()
			for kind, label, term in entries:
				if kind == 'header':
					navigator.Navigator().addDirectoryItem('[B][COLOR %s]%s[/COLOR][/B]' % (self.highlight_color, label), 'noop', 'search.png', 'DefaultFolder.png', isFolder=False) # non-clickable date header (unknown action exits instantly, no back-stack push)
				else:
					delete_option = True
					navigator.Navigator().addDirectoryItem(term, 'tvSearchterm&name=%s' % quote_plus(term), 'search.png', 'DefaultAddonsSearch.png', isSearch=True, table='tvshow')
		except:
			log_utils.error()
		finally:
			if dbcur: dbcur.close()
			if dbcon: dbcon.close()
		if delete_option: navigator.Navigator().addDirectoryItem(32605, 'cache_clearSearch', 'tools.png', 'DefaultAddonService.png', isFolder=False)
		navigator.Navigator().endDirectory()

	def search_new(self):
		k = control.keyboard('', getLS(32010))
		k.doModal()
		q = k.getText() if k.isConfirmed() else None
		if not q: return control.closeAll()
		from sqlite3 import dbapi2 as database
		from resources.lib.modules import search_history
		dbcon = dbcur = None
		try:
			if not control.existsPath(control.dataPath): control.makeFile(control.dataPath)
			dbcon = database.connect(control.searchFile)
			dbcur = dbcon.cursor()
			search_history.upsert_term(dbcur, 'tvshow', q)
			dbcon.commit()
		except:
			log_utils.error()
		finally:
			if dbcur: dbcur.close()
			if dbcon: dbcon.close()
		if self.traktCredentials:
			if getSetting('searchtv.indexer')== '1':
				url = self.search_link + quote_plus(q)
			else:
				url = self.search_tmdb_link % ('%s', quote_plus(q))
		else:
			url = self.search_tmdb_link % ('%s', quote_plus(q))
		control.closeAll()
		control.execute('ActivateWindow(Videos,plugin://plugin.video.umbrella/?action=tvshows&url=%s,return)' % (quote_plus(url)))

	def search_term(self, name):
		if name:
			from sqlite3 import dbapi2 as database
			from resources.lib.modules import search_history
			dbcon = dbcur = None
			try:
				if not control.existsPath(control.dataPath): control.makeFile(control.dataPath)
				dbcon = database.connect(control.searchFile)
				dbcur = dbcon.cursor()
				search_history.upsert_term(dbcur, 'tvshow', name)
				dbcon.commit()
			except:
				pass
			finally:
				if dbcur: dbcur.close()
				if dbcon: dbcon.close()
			if self.traktCredentials:
				if getSetting('searchtv.indexer')== '1':
					url = self.search_link + quote_plus(name)
				else:
					url = self.search_tmdb_link % ('%s', quote_plus(name))
			else:
				url = self.search_tmdb_link % ('%s', quote_plus(name))
			self.get(url)
		else:
			return

	def person(self, folderName=''):
		k = control.keyboard('', getLS(32010))
		k.doModal()
		q = k.getText().strip() if k.isConfirmed() else None
		if not q: return control.closeAll()
		#url = self.persons_link + quote_plus(q)
		url = self.tmdb_person_search % ('%s', quote_plus(q))
		control.closeAll()
		control.execute('ActivateWindow(Videos,plugin://plugin.video.umbrella/?action=tvPersons&url=%s,return)' % (quote_plus(url)))

	def persons(self, url, folderName=''):
		if url is None: self.list = cache.get(self.imdb_person_list, 24, self.personlist_link)
		else: self.list = cache.get(self.imdb_person_list, 1, url)
		if self.list is None: self.list = []
		if self.list:
			for i in range(0, len(self.list)): self.list[i].update({'content': 'actors', 'icon': 'DefaultActor.png', 'action': 'tvshows&folderName=%s' % quote_plus(self.list[i]['name'])})
		self.addDirectory(self.list, folderName=folderName)
		return self.list

	def persons_tmdb(self, url, folderName=''):
		if url is None: return None
		from resources.lib.indexers import tmdb
		self.list = tmdb.TVshows().actorSearch(url)
		if self.list:
			for i in range(0, len(self.list)): self.list[i].update({'content': 'actors', 'icon': 'DefaultActor.png', 'action': 'tvshows&folderName=%s' % quote_plus(self.list[i]['name'])})
		self.addDirectory(self.list, folderName=folderName)
		return self.list

	def genres(self, url, folderName=''):
		try: url = getattr(self, url + '_link')
		except: pass
		genres = [
			('Action', 'action', True, '10759'), ('Adventure', 'adventure', True), ('Animation', 'animation', True, '16'), ('Anime', 'anime', False),
			('Biography', 'biography', True), ('Comedy', 'comedy', True, '35'), ('Crime', 'crime', True, '80'), ('Drama', 'drama', True, '18'),
			('Family', 'family', True, '10751'), ('Fantasy', 'fantasy', True), ('Game-Show', 'game_show', True), ('History', 'history', True),
			('Horror', 'horror', True), ('Music', 'music', True), ('Musical', 'musical', True), ('Mystery', 'mystery', True, '9648'),
			('News', 'news', True, '10763'), ('Romance', 'romance', True), ('Science Fiction', 'sci_fi', True, '10765'),
			('Sport', 'sport', True), ('Talk-Show', 'talk_show', True, '10767'), ('Thriller', 'thriller', True), ('War', 'war', True, '10768'), ('Western', 'western', True, '37')]
		if 'trakt_tvshow_genre' in url:
				titems = cache.get_lazy('getTraktAsJson', lambda: trakt.getTraktAsJson, 720, self.trakt_genres) or []
				for l in titems:
					if isinstance(l, dict) and l.get('name') and l.get('name') != 'None':
						self.list.append({'content': 'genres', 'name': l.get('name'), 'url':l.get('slug'), 'image': l.get('name') + '.jpg', 'icon': l.get('name') + '.png', 'action': 'trakt_tvshow_genre&mediatype=TVShows&genre=%s&folderName=%s' % (l.get('name'),cleangenre.lang(l.get('name'), self.lang))})
		else:	
			for i in genres:
				if self.imdb_link in url: self.list.append({'content': 'genres', 'name': cleangenre.lang(i[0], self.lang), 'url': url % i[1] if i[2] else self.keyword_link % i[1], 'image': i[0] + '.jpg', 'icon': i[0] + '.png', 'action': 'tvshows&folderName=%s' % cleangenre.lang(i[0], self.lang)})
				if self.tmdb_link in url:
					try: self.list.append({'content': 'genres', 'name': cleangenre.lang(i[0], self.lang), 'url': url % ('%s', i[3]), 'image': i[0] + '.jpg', 'icon': i[0] + '.png', 'action': 'tmdbTvshows&folderName=%s' % cleangenre.lang(i[0], self.lang)})
					except: pass
		self.addDirectory(self.list, folderName=folderName)
		return self.list

	def trakt_genre_list(self, listType='', genre='', url='', folderName=''):
		if self.lang == 'en':
			filterLang = 'en'
		else:
			filterLang = self.lang+',en'
		genreslug = url
		if listType == 'trending':
			url = self.trakttrending_link +'&genres=%s&language=%s'% (genreslug, filterLang)
			self.list = cache.get(self.trakt_list,self.trakt_hours, url, self.trakt_user, folderName) #trakt trending with genre
		if listType == 'popular':
			url = self.traktpopular_link +'&genres=%s&language=%s'% (genreslug, filterLang)
			self.list = cache.get(self.trakt_list,self.trakt_hours, url, self.trakt_user, folderName) #trakt popular with genre.
		if listType =='mostplayed':
			url =self.traktmostplayed_link +'&genres=%s&language=%s'% (genreslug, filterLang)
			self.list = cache.get(self.trakt_list,self.trakt_hours, url, self.trakt_user, folderName) #trakt mostplayed with genre.
		if listType == 'mostwatched':
			url = self.traktmostwatched_link +'&genres=%s&language=%s'% (genreslug, filterLang)
			self.list = cache.get(self.trakt_list,self.trakt_hours, url, self.trakt_user, folderName) #trakt mostwatched with genre.
		if listType == 'anticipated':
			url = self.traktanticipated_link +'&genres=%s&language=%s'% (genreslug, filterLang)
			self.list = cache.get(self.trakt_list,self.trakt_hours, url, self.trakt_user, folderName) #trakt most anticipated with genre.
		if listType == 'decades':
			from resources.lib.menus import navigator
			navigator.Navigator().trakt_decades(genre=genre, mediatype='TVShows',url=url, folderName=folderName)
		if self.list: self.worker()
		if self.list: self.tvshowDirectory(self.list, folderName=folderName)
		if self.list is None: self.list = []
		return self.list

	def trakt_genre_list_decade(self, decade='', listType='', genre='', url='', folderName=''):
		if self.lang == 'en':
			filterLang = 'en'
		else:
			filterLang = self.lang+',en'
		genreslug = url
		decade = decade
		folderName = folderName + ' ('+decade+')'
		if decade == '1930-1939':
			decades = '1930-1939'
		elif decade == '1940-1949':
			decades = '1940-1949'
		elif decade == '1950-1959':
			decades = '1950-1959'
		elif decade == '1960-1969':
			decades = '1960-1969'
		elif decade == '1970-1979':
			decades = '1970-1979'
		elif decade == '1980-1989':
			decades = '1980-1989'
		elif decade == '1990-1999':
			decades = '1990-1999'
		elif decade == '2000-2009':
			decades = '2000-2009'
		elif decade == '2010-2019':
			decades = '2010-2019'
		elif decade == '2020-2029':
			decades = '2020-2026'
		if listType == 'trending':
			url = self.trakttrending_link +'&genres=%s&years=%s&languages=%s'% (genreslug, decades, filterLang)
			self.list = cache.get(self.trakt_list,self.trakt_hours, url, self.trakt_user, folderName) #trakt trending with genre
		if listType == 'popular':
			url = self.traktpopular_link+'&genres=%s&years=%s&languages=%s'% (genreslug, decades, filterLang)
			self.list = cache.get(self.trakt_list,self.trakt_hours, url, self.trakt_user, folderName) #trakt popular with genre.
		if listType =='mostplayed':
			url =self.traktmostplayed_link+'&genres=%s&years=%s&languages=%s'% (genreslug, decades, filterLang)
			self.list = cache.get(self.trakt_list,self.trakt_hours, url, self.trakt_user, folderName) #trakt mostplayed with genre.
		if listType == 'mostwatched':
			url = self.traktmostwatched_link+'&genres=%s&years=%s&languages=%s'% (genreslug, decades, filterLang)
			self.list = cache.get(self.trakt_list,self.trakt_hours, url, self.trakt_user, folderName) #trakt mostwatched with genre.
		if self.list: self.worker()
		if self.list: self.tvshowDirectory(self.list, folderName=folderName)
		if self.list is None: self.list = []
		return self.list

	def networks(self, folderName=''):
		networks = tmdb_indexer().get_networks()
		for i in networks:
			self.list.append({'content': 'studios', 'name': i[0], 'url': self.tmdb_networks_link % ('%s', i[1]), 'image': i[2], 'icon': i[2], 'action': 'tmdbTvshows&folderName=%s' % quote_plus(i[0])})
		self.addDirectory(self.list, folderName=folderName)
		return self.list

	def originals(self, folderName=''):
		originals = tmdb_indexer().get_originals()
		for i in originals:
			self.list.append({'content': 'studios', 'name': i[0], 'url': self.tmdb_networks_link % ('%s', i[1]), 'image': i[2], 'icon': i[2], 'action': 'tmdbTvshows&folderName=%s' % quote_plus(i[0])})
		self.addDirectory(self.list, folderName=folderName)
		return self.list

	def languages(self, folderName=''):
		languages = [
			('Arabic', 'ar'), ('Bosnian', 'bs'), ('Bulgarian', 'bg'), ('Chinese', 'zh'), ('Croatian', 'hr'), ('Dutch', 'nl'), ('English', 'en'), ('Finnish', 'fi'),
			('French', 'fr'), ('German', 'de'), ('Greek', 'el'), ('Hebrew', 'he'), ('Hindi ', 'hi'), ('Hungarian', 'hu'), ('Icelandic', 'is'), ('Italian', 'it'),
			('Japanese', 'ja'), ('Korean', 'ko'), ('Norwegian', 'no'), ('Persian', 'fa'), ('Polish', 'pl'), ('Portuguese', 'pt'), ('Punjabi', 'pa'),
			('Romanian', 'ro'), ('Russian', 'ru'), ('Serbian', 'sr'), ('Spanish', 'es'), ('Swedish', 'sv'), ('Turkish', 'tr'), ('Ukrainian', 'uk')]
		for i in languages:
			self.list.append({'content': 'countries', 'name': str(i[0]), 'url': self.language_link % i[1], 'image': 'languages.png', 'icon': 'DefaultAddonLanguage.png', 'action': 'tvshows&folderName=%s' % quote_plus(str(i[0]))})
		self.addDirectory(self.list, folderName=folderName)
		return self.list

	def certifications(self, folderName=''):
		certificates = [
			('Child Audience (TV-Y)', 'US%3ATV-Y'),
			('Young Audience (TV-Y7)', 'US%3ATV-Y7'),
			('General Audience (TV-G)', 'US%3ATV-G'),
			('Parental Guidance (TV-PG)', 'US%3ATV-PG'),
			('Youth Audience (TV-14)', 'US%3ATV-14'),
			('Mature Audience (TV-MA)', 'US%3ATV-MA')]
		for i in certificates:
			self.list.append({'content': 'tags', 'name': str(i[0]), 'url': self.certification_link % i[1], 'image': 'certificates.png', 'icon': 'certificates.png', 'action': 'tvshows&folderName=%s' % quote_plus(str(i[0]))})
		self.addDirectory(self.list, folderName=folderName)
		return self.list

	def yearBrowser(self, source='tmdb', url=None, folderName=''):
		from resources.lib.modules import movie_years
		sysaddon = 'plugin://plugin.video.umbrella/'
		if source not in ('imdb', 'tmdb'): return
		state = jsloads(url) if url else {}
		def entry(name, value):
			return {'name': name, 'url': jsdumps(value), 'image': 'years.png',
				'icon': 'DefaultYear.png', 'action': 'tvYearBrowser&source=%s' % source}
		if not state:
			self.addDirectory([entry(str(y), {'year': y}) for y in range(int(self.date_time.strftime('%Y')), 1900, -1)], folderName=folderName)
			return
		year = int(state['year'])
		# Preserve the query order associated with an IMDb pagination cursor.
		if not state.get('cursor'):
			state['sort'] = {'0': 'popular', '1': 'votes', '2': 'rating'}.get(getSetting('year.tv.sort'), 'popular')
		language = self.traktlang if getSetting('useLanguageforOriginal') == 'true' else ''
		countries = getSetting('originCountry') if getSetting('useOriginCountries') == 'true' else ''
		if source == 'tmdb':
			link = movie_years.tmdb_url(self.tmdb_link, self.today_date, year, state['sort'],
				movie_years.minimum_votes(getSetting('year.tv.tmdb.minimumVotes'), 20), language, countries, media='tv')
			return self.getTMDb(link, folderName=folderName)
		try:
			page = cache.get(movie_years.imdb_page, 6, year, state['sort'],
				movie_years.minimum_votes(getSetting('year.tv.imdb.minimumVotes'), 1000),
				language, countries, state.get('cursor', ''), self.page_limit, 'tv')
			if page is None: raise ValueError('IMDb year search unavailable')
			self.list, cursor = page
			imdb_ratings = {item['imdb']: (item['rating'], item['votes']) for item in self.list}
			self.worker()
			next_state = dict(state, cursor=cursor, page=int(state.get('page', 1)) + 1)
			next_url = '%s?action=tvYearBrowser&source=imdb&url=%s&folderName=%s&page=%s' % (
				sysaddon, quote_plus(jsdumps(next_state)), quote_plus(folderName or ''), next_state['page']) if cursor else ''
			for item in self.list:
				item['next'] = next_url
				if item.get('imdb') in imdb_ratings:
					item['rating'], item['votes'] = imdb_ratings[item['imdb']]
			self.tvshowDirectory(self.list, folderName=folderName)
		except:
			log_utils.error('IMDb year browsing failed')
			control.notification(message=getLS(40859))
			self.tvshowDirectory([], folderName=folderName)

	def years(self, url, folderName=''):
		try: url = getattr(self, url + '_link')
		except: pass
		year = (self.date_time.strftime('%Y'))
		for i in range(int(year)-0, 1900, -1):
			if self.imdb_link in url: self.list.append({'content': 'years', 'name': str(i), 'url': url % (str(i), str(i)), 'image': 'years.png', 'icon': 'DefaultYear.png', 'action': 'tvshows&folderName=%s' % quote_plus(str(i))})
			if self.tmdb_link in url: self.list.append({'content': 'years', 'name': str(i), 'url': url % ('%s', str(i)), 'image': 'years.png', 'icon': 'DefaultYear.png', 'action': 'tmdbTvshows&folderName=%s' % quote_plus(str(i))})
		self.addDirectory(self.list, folderName=folderName)
		return self.list

	def tvshowsListToLibrary(self, url):
		url = getattr(self, url + '_link')
		u = urlparse(url).netloc.lower()
		try:
			control.hide()
			if u in self.tmdb_link: items = tmdb_indexer().userlists(url)
			elif u in self.trakt_link:
				if url in self.traktlikedlists_link:
					items = self.traktLlikedlists()
				else: items = self.trakt_user_lists(url, self.trakt_user)
			items = [(i['name'], i['url']) for i in items]
			message = 32663
			if 'themoviedb' in url: message = 32681
			select = control.selectDialog([i[0] for i in items], getLS(message))
			list_name = items[select][0]
			if select == -1: return
			link = items[select][1]
			link = link.split('&sort_by')[0]
			link = link.split('?limit=')[0]
			from resources.lib.modules import library
			library.libtvshows().range(link, list_name)
		except:
			
			log_utils.error()

	def userlists(self, create_directory=False, folderName=''):
		userlists = []
		try:
			if not self.traktCredentials: raise Exception()
			activity = trakt.getBrowseActivity()
			self.list = [] ; lists = []
			try:
				if activity > cache.timeout(self.trakt_user_lists, self.traktlists_link, self.trakt_user): raise Exception()
				lists += cache.get(self.trakt_user_lists, 720, self.traktlists_link, self.trakt_user)
			except: lists += cache.get(self.trakt_user_lists, 0, self.traktlists_link, self.trakt_user)
			userlists += lists
		except: pass
		try:
			if self.tmdb_session_id == '': raise Exception()
			self.list = []
			url = self.tmdb_link + '/3/account/{account_id}/lists?api_key=%s&language=en-US&session_id=%s&page=1' % ('%s', self.tmdb_session_id)
			lists = cache.get(tmdb_indexer().userlists, 0, url)
			for i in range(len(lists)): lists[i].update({'image': 'tmdb.png', 'icon': 'DefaultVideoPlaylists.png', 'action': 'tmdbTvshows'})
			userlists += lists
		except: pass
		try:
			if not self.tmdbv4Credentials: raise Exception()
			from resources.lib.modules import tmdb4
			v4_lists = tmdb4.get_user_lists()
			for lst in v4_lists:
				url = self.tmdb_link + '/4/list/%s?page=1' % lst.get('id')
				art_path = lst.get('poster_path') or lst.get('backdrop_path', '')
				image = ('https://image.tmdb.org/t/p/w500' + art_path) if art_path else 'tmdb.png'
				userlists.append({'name': lst.get('name', ''), 'url': url, 'image': image, 'icon': 'DefaultVideoPlaylists.png', 'action': 'tmdbTvshows&folderName=%s' % quote_plus(lst.get('name', ''))})
		except: pass
		self.list = []
		for i in range(len(userlists)): # Filter the user's own lists that were
			contains = False
			adapted = userlists[i]['url'].replace('/me/', '/%s/' % self.trakt_user)
			for j in range(len(self.list)):
				if adapted == self.list[j]['url'].replace('/me/', '/%s/' % self.trakt_user):
					contains = True
					break
			if not contains: self.list.append(userlists[i])
		if self.tmdb_session_id != '': # TMDb Favorites
			url = self.tmdb_link + '/3/account/{account_id}/favorite/tv?api_key=%s&session_id=%s&sort_by=created_at.asc&page=1' % ('%s', self.tmdb_session_id)
			self.list.insert(0, {'name': getLS(32026), 'url': url, 'image': 'tmdb.png', 'icon': 'DefaultVideoPlaylists.png', 'action': 'tmdbTvshows'})
		if self.tmdb_session_id != '': # TMDb Watchlist
			url = self.tmdb_link + '/3/account/{account_id}/watchlist/tv?api_key=%s&session_id=%s&sort_by=created_at.asc&page=1' % ('%s', self.tmdb_session_id)
			self.list.insert(0, {'name': getLS(32033), 'url': url, 'image': 'tmdb.png', 'icon': 'DefaultVideoPlaylists.png', 'action': 'tmdbTvshows'})
		if create_directory: self.addDirectory(self.list, folderName=folderName)
		return self.list

	def traktCollection(self, url, create_directory=True, folderName=''):
		log_utils.log('traktCollection url: %s' % url, 1)
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
			self.list = traktsync.fetch_collection('shows_collection')
			useNext = True
			if create_directory:
				self.sort() # sort before local pagination
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) == int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if int(q['limit']) != len(self.list): raise Exception()
				q.update({'page': str(int(q['page']) + 1)})
				q = (urlencode(q)).replace('%2C', ',')
				next = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = next + '&folderName=%s' % quote_plus(folderName)
				log_utils.log('traktCollection next url: %s' % next, 1)
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName, isCollection=True)
			return self.list
		except:

			log_utils.error()

	def traktWatchlist(self, url, create_directory=True, folderName=''):
		log_utils.log('traktWatchlist url: %s' % url, 1)
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
			self.list = traktsync.fetch_watch_list('shows_watchlist')
			useNext = True
			if create_directory:
				self.sort(type='shows.watchlist') # sort before local pagination
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) == int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if int(q['limit']) != len(self.list): raise Exception()
				q.update({'page': str(int(q['page']) + 1)})
				q = (urlencode(q)).replace('%2C', ',')
				next = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = next + '&folderName=%s' % quote_plus(folderName)
				log_utils.log('traktWatchlist next url: %s' % next, 1)
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:

			log_utils.error()

	def customCollection(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
				index = 0
			self.list = customtraktsync.fetch_collection('shows_collection')
			useNext = True
			if create_directory:
				self.sort()
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) <= int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if len(self.list) < int(self.page_limit): raise Exception()
				q.update({'page': str(index + 2), 'limit': str(self.page_limit)})
				q = (urlencode(q)).replace('%2C', ',')
				continuation = url.replace('?' + urlparse(url).query, '') + '?' + q
				# Custom's Collection/Watchlist pagination is a local slice of an
				# already-fully-synced list, not a live remote fetch, so the
				# continuation has no real domain — build a full plugin:// action URL
				# so tvshowDirectory()'s domain-sniffing next-page logic (which treats
				# an empty netloc as an accidental substring match) doesn't mis-route it.
				next = 'plugin://plugin.video.umbrella/?action=custom_shows_collection&url=%s&folderName=%s' % (quote_plus(continuation), quote_plus(folderName))
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName, isCollection=True)
			return self.list
		except:
			log_utils.error()

	def customWatchlist(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
				index = 0
			self.list = customtraktsync.fetch_watch_list('shows_watchlist')
			useNext = True
			if create_directory:
				self.sort(type='shows.watchlist')
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) <= int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if len(self.list) < int(self.page_limit): raise Exception()
				q.update({'page': str(index + 2), 'limit': str(self.page_limit)})
				q = (urlencode(q)).replace('%2C', ',')
				continuation = url.replace('?' + urlparse(url).query, '') + '?' + q
				# See customCollection() above for why this must be a full plugin://
				# action URL rather than a bare continuation token.
				next = 'plugin://plugin.video.umbrella/?action=custom_shows_watchlist&url=%s&folderName=%s' % (quote_plus(continuation), quote_plus(folderName))
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()

	def customDropped(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
				index = 0
			self.list = customtraktsync.fetch_dropped('shows_dropped')
			useNext = True
			if create_directory:
				self.sort()
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) <= int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if len(self.list) < int(self.page_limit): raise Exception()
				q.update({'page': str(index + 2), 'limit': str(self.page_limit)})
				q = (urlencode(q)).replace('%2C', ',')
				continuation = url.replace('?' + urlparse(url).query, '') + '?' + q
				# See customCollection() above for why this must be a full plugin://
				# action URL rather than a bare continuation token.
				next = 'plugin://plugin.video.umbrella/?action=custom_shows_dropped&url=%s&folderName=%s' % (quote_plus(continuation), quote_plus(folderName))
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()

	def customWatchlistManager(self):
		try:
			control.busy()
			self.list = customtraktsync.fetch_watch_list('shows_watchlist')
			for item in self.list: item['trakt'] = item.get('imdb', '')
			self.worker()
			self.sort(type='shows.watchlist')
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				for imdb in selected_items: customtrakt.remove_from_watchlist(imdb=imdb, media_type='tvshow')
				customtrakt.sync_watch_list(forced=True)
				control.trigger_widget_refresh()
		except:
			log_utils.error()
			control.hide()

	def customCollectionManager(self):
		try:
			control.busy()
			self.list = customtraktsync.fetch_collection('shows_collection')
			for item in self.list: item['trakt'] = item.get('imdb', '')
			self.worker()
			self.sort()
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				for imdb in selected_items: customtrakt.remove_from_collection(imdb=imdb, media_type='tvshow')
				customtrakt.sync_collection(forced=True)
				control.trigger_widget_refresh()
		except:
			log_utils.error()
			control.hide()

	def customDroppedManager(self):
		try:
			control.busy()
			self.list = customtraktsync.fetch_dropped('shows_dropped')
			for item in self.list: item['trakt'] = item.get('imdb', '')
			self.worker()
			self.sort()
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				for imdb in selected_items: customtrakt.remove_from_dropped(imdb=imdb, media_type='tvshow')
				customtrakt.sync_dropped(forced=True)
				control.trigger_widget_refresh()
		except:
			log_utils.error()
			control.hide()

	def customUserlists(self, create_directory=True, folderName=''):
		self.list = []
		try:
			if not self.customCredentials: raise Exception()
			lists = customtrakt.get_user_lists()
			for lst in lists:
				try:
					list_id = customtrakt.list_numeric_id(lst)
					if not list_id: continue
					# No cached content-type metadata (see get_user_lists()), so the only
					# reliable way to know if this list has any shows is to fetch its
					# items and check — same live fetch customListShows() would do anyway.
					count = sum(1 for i in customtrakt.get_list_items(list_id) if i.get('show'))
					if not count: continue
					name = lst.get('name', '')
					values = {
						'name': '%s (%s)' % (name, count),
						'action': 'custom_list_shows&list_id=%s' % quote_plus(list_id),
						'context': 'custom://lists/%s' % list_id,
						'image': 'icon.png', 'icon': 'DefaultVideoPlaylists.png', 'url': '',
					}
					self.list.append(values)
				except: pass
		except: pass
		if create_directory: self.addDirectory(self.list, folderName=folderName)
		return self.list

	def customListShows(self, list_id, url=None, create_directory=True, folderName=''):
		# Custom's user-list items are always live-fetched via get_all_pages(), never
		# locally cached, so this slices the freshly fetched full list client-side —
		# same pagination shape as customCollection()/customWatchlist() above.
		self.list = []
		try:
			url = url or ('customlistshows?list_id=%s&limit=%s&page=1' % (list_id, self.page_limit))
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				index = 0
			items = customtrakt.get_list_items(list_id)
			for i in items:
				try:
					show = i.get('show')
					if not show: continue
					ids = show.get('ids', {}) or {}
					tvshowtitle = show.get('title', '')
					self.list.append({
						'tvshowtitle': tvshowtitle, 'title': tvshowtitle, 'year': str(show.get('year', '') or ''),
						'imdb': ids.get('imdb', ''), 'tmdb': str(ids.get('tmdb', '') or ''), 'tvdb': str(ids.get('tvdb', '') or ''),
						'premiered': (show.get('first_aired', '') or '').split('T')[0],
					})
				except: pass
			useNext = True
			if create_directory:
				self.sort()
				if getSetting('services.paginate.lists') == 'true' and self.list:
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					# useNext must reflect whether there's a page AFTER this one, not just
					# whether the list needed paginating at all — checking total length
					# against page_limit alone left the button showing on the last page too.
					if index >= len(paginated_ids) - 1: useNext = False
					self.list = paginated_ids[index] if index < len(paginated_ids) else []
				else: useNext = False
			try:
				if useNext == False: raise Exception()
				next_page = index + 2
				next = 'plugin://plugin.video.umbrella/?action=custom_list_shows&list_id=%s&url=%s&folderName=%s' % (
					quote_plus(list_id), quote_plus('customlistshows?list_id=%s&limit=%s&page=%s' % (list_id, self.page_limit, next_page)), quote_plus(folderName))
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			before_titles = [x.get('title') for x in self.list]
			self.worker()
			if self.list is None: self.list = []
			after_titles = [x.get('title') for x in self.list]
			if len(after_titles) != len(before_titles):
				dropped = [t for t in before_titles if t not in after_titles]
				log_utils.log('CUSTOM: customListShows(%s) worker() dropped %d item(s) with no resolvable tmdb id: %s' % (list_id, len(dropped), dropped), level=log_utils.LOGWARNING)
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()

	def floppyUserlists(self, create_directory=True, folderName=''):
		# Mirrors customUserlists() — Floppy's /lists/ + /lists/{id}/items/ (confirmed
		# via live Postman testing 2026-08-16) work the same way Custom's user lists do,
		# so this follows the identical live-fetch-and-filter pattern rather than caching
		# locally (list items embed a large per-country watch_providers block per item
		# that isn't worth persisting, and floppy.get_list_items() already strips it).
		self.list = []
		try:
			if not self.floppyCredentials: raise Exception()
			lists = floppy.get_user_lists()
			for lst in lists:
				try:
					list_id = str(lst.get('id', '') or '')
					if not list_id: continue
					count = sum(1 for i in floppy.get_list_items(list_id) if i.get('media_type') == 'tv')
					if not count: continue
					name = lst.get('name', '')
					values = {
						'name': '%s (%s)' % (name, count),
						'action': 'floppy_list_shows&list_id=%s' % quote_plus(list_id),
						'context': 'floppy://lists/%s' % list_id,
						'image': lst.get('image') or 'icon.png', 'icon': 'DefaultVideoPlaylists.png', 'url': '',
					}
					self.list.append(values)
				except: pass
		except: pass
		if create_directory: self.addDirectory(self.list, folderName=folderName)
		return self.list

	def floppyListShows(self, list_id, url=None, create_directory=True, folderName=''):
		# Live-fetched every call, same as customListShows() — see floppyUserlists().
		self.list = []
		try:
			url = url or ('floppylistshows?list_id=%s&limit=%s&page=1' % (list_id, self.page_limit))
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				index = 0
			items = floppy.get_list_items(list_id)
			for i in items:
				try:
					if i.get('media_type') != 'tv': continue
					title = i.get('title', '')
					self.list.append({
						'tvshowtitle': title, 'title': title, 'year': i.get('year', ''),
						'tmdb': i.get('tmdb', ''), 'premiered': i.get('premiered', ''),
					})
				except: pass
			useNext = True
			if create_directory:
				self.sort()
				if getSetting('services.paginate.lists') == 'true' and self.list:
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					if index >= len(paginated_ids) - 1: useNext = False
					self.list = paginated_ids[index] if index < len(paginated_ids) else []
				else: useNext = False
			try:
				if useNext == False: raise Exception()
				next_page = index + 2
				next = 'plugin://plugin.video.umbrella/?action=floppy_list_shows&list_id=%s&url=%s&folderName=%s' % (
					quote_plus(list_id), quote_plus('floppylistshows?list_id=%s&limit=%s&page=%s' % (list_id, self.page_limit, next_page)), quote_plus(folderName))
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()

	def floppyList(self, url, table, action, isCollection=False, create_directory=True, folderName=''):
		# Generic Watchlist/Watching/On Hold/Completed/Dropped/Collection list, mirroring
		# customWatchlist()/customCollection() above.
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
				index = 0
			self.list = floppysync.fetch_status_list(table)
			useNext = True
			if create_directory:
				self.sort()
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) <= int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
				else:
					useNext = False
			try:
				if useNext == False: raise Exception()
				if len(self.list) < int(self.page_limit): raise Exception()
				q.update({'page': str(index + 2), 'limit': str(self.page_limit)})
				q = (urlencode(q)).replace('%2C', ',')
				continuation = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = 'plugin://plugin.video.umbrella/?action=%s&url=%s&folderName=%s' % (action, quote_plus(continuation), quote_plus(folderName))
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName, isCollection=isCollection)
			return self.list
		except:
			log_utils.error()

	def simklPlantowatch(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
			self.list = simklsync.fetch_plantowatch('shows_plantowatch')
			from resources.lib.modules.episode_mapping import display_shows
			self.list = display_shows(self.list)
			useNext = True
			if create_directory:
				self.sort(type='shows.plantowatch') # sort before local pagination
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) == int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if int(q['limit']) != len(self.list): raise Exception()
				q.update({'page': str(int(q['page']) + 1)})
				q = (urlencode(q)).replace('%2C', ',')
				next = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = next + '&folderName=%s' % quote_plus(folderName)
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()

	def simklCompleted(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
			self.list = simklsync.fetch_completed('shows_completed')
			from resources.lib.modules.episode_mapping import display_shows
			self.list = display_shows(self.list)
			useNext = True
			if create_directory:
				self.sort() # sort before local pagination
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) == int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if int(q['limit']) != len(self.list): raise Exception()
				q.update({'page': str(int(q['page']) + 1)})
				q = (urlencode(q)).replace('%2C', ',')
				next = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = next + '&folderName=%s' % quote_plus(folderName)
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()

	def simklDropped(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
			self.list = simklsync.fetch_dropped('shows_dropped')
			from resources.lib.modules.episode_mapping import display_shows
			self.list = display_shows(self.list)
			useNext = True
			if create_directory:
				self.sort() # sort before local pagination
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) == int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if int(q['limit']) != len(self.list): raise Exception()
				q.update({'page': str(int(q['page']) + 1)})
				q = (urlencode(q)).replace('%2C', ',')
				next = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = next + '&folderName=%s' % quote_plus(folderName)
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()

	def simklOnhold(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
			self.list = simklsync.fetch_hold('shows_hold')
			from resources.lib.modules.episode_mapping import display_shows
			self.list = display_shows(self.list)
			useNext = True
			if create_directory:
				self.sort() # sort before local pagination
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) == int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if int(q['limit']) != len(self.list): raise Exception()
				q.update({'page': str(int(q['page']) + 1)})
				q = (urlencode(q)).replace('%2C', ',')
				next = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = next + '&folderName=%s' % quote_plus(folderName)
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()

	def simklWatching(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
			self.list = simklsync.fetch_watching('shows_watching')
			from resources.lib.modules.episode_mapping import display_shows
			self.list = display_shows(self.list)
			useNext = True
			if create_directory:
				self.sort(type='progress')
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) == int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if int(q['limit']) != len(self.list): raise Exception()
				q.update({'page': str(int(q['page']) + 1)})
				q = (urlencode(q)).replace('%2C', ',')
				next = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = next + '&folderName=%s' % quote_plus(folderName)
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			
			log_utils.error()

	def simklDropped(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
			self.list = simklsync.fetch_hold('shows_dropped')
			from resources.lib.modules.episode_mapping import display_shows
			self.list = display_shows(self.list)
			useNext = True
			if create_directory:
				self.sort() # sort before local pagination
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) == int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if int(q['limit']) != len(self.list): raise Exception()
				q.update({'page': str(int(q['page']) + 1)})
				q = (urlencode(q)).replace('%2C', ',')
				next = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = next + '&folderName=%s' % quote_plus(folderName)
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:

			log_utils.error()

	def simklPlantowatchManager(self):
		try:
			control.busy()
			self.list = simklsync.fetch_plantowatch('shows_plantowatch')
			for item in self.list: item['trakt'] = item.get('tvdb', '')
			self.worker()
			self.sort()
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				for tvdb in selected_items:
					item = next((i for i in self.list if i.get('trakt') == tvdb), {})
					if simkl.remove_item_from_list(imdb=item.get('imdb', ''), tvdb=tvdb, mediatype='Show', listname='plantowatch'):
						simklsync.delete_plantowatch_items([tvdb], 'shows_plantowatch', 'tvdb')
				simkl.sync_plantowatch(forced=True)
				control.trigger_widget_refresh()
		except:

			log_utils.error()
			control.hide()

	def simklOnholdManager(self):
		try:
			control.busy()
			self.list = simklsync.fetch_hold('shows_hold')
			for item in self.list: item['trakt'] = item.get('tvdb', '')
			self.worker()
			self.sort()
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				for tvdb in selected_items:
					item = next((i for i in self.list if i.get('trakt') == tvdb), {})
					if simkl.remove_item_from_list(imdb=item.get('imdb', ''), tvdb=tvdb, mediatype='Show', listname='hold'):
						simklsync.delete_hold_items([tvdb], 'shows_hold', 'tvdb')
				simkl.sync_hold(forced=True)
				control.trigger_widget_refresh()
		except:

			log_utils.error()
			control.hide()

	def simklDroppedManager(self):
		try:
			control.busy()
			self.list = simklsync.fetch_dropped('shows_dropped')
			for item in self.list: item['trakt'] = item.get('tvdb', '')
			self.worker()
			self.sort()
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				for tvdb in selected_items:
					item = next((i for i in self.list if i.get('trakt') == tvdb), {})
					if simkl.remove_item_from_list(imdb=item.get('imdb', ''), tvdb=tvdb, mediatype='Show', listname='dropped'):
						simklsync.delete_dropped_items([tvdb], 'shows_dropped', 'tvdb')
				simkl.sync_dropped(forced=True)
				control.trigger_widget_refresh()
		except:

			log_utils.error()
			control.hide()

	def traktLlikedlists(self, create_directory=True, folderName=''):
		items = traktsync.fetch_liked_list('', True)
		showOwnerShow = getSetting('trakt.lists.showowner') == 'true'
		for item in items:
			try:
				if item['content_type'] == 'movies': continue
				if item['content_type'] == 'mixed': continue
				list_name = item['list_name']
				listAction = 'tvshows'
				listAction = listAction+'&folderName=%s' % quote_plus(list_name)
				list_owner = item['list_owner']
				list_owner_slug = item['list_owner_slug']
				list_id = item['trakt_id']
				list_url = self.traktlist_link % (list_owner_slug, list_id)
				list_count = item['item_count']
				next = ''
				if showOwnerShow:
					label = '%s - [COLOR %s]%s[/COLOR]' % (list_name, self.highlight_color, list_owner)
				else:
					label = '%s' % (list_name)
				self.list.append({'name': label, 'list_type': 'traktPulicList', 'url': list_url, 'list_owner': list_owner, 'list_owner_slug': list_owner_slug, 'list_name': list_name, 'list_id': list_id, 'context': list_url, 'next': next, 'list_count': list_count, 'image': 'trakt.png', 'icon': 'DefaultVideoPlaylists.png', 'action': listAction})
			except:
				
				log_utils.error()
		self.list = sorted(self.list, key=lambda k: re.sub(r'(^the |^a |^an )', '', k['name'].lower()))
		if create_directory: self.addDirectory(self.list, queue=True, folderName=folderName)
		return self.list

	def trakt_list(self, url, user, folderName):
		self.list = []
		if ',return' in url: url = url.split(',return')[0]
		if getSetting('services.paginate.lists') != 'true':
			if '/trending' in url or '/popular' in url:
				items = trakt.getTraktAsJson(url)
			else:
				items = trakt.get_all_pages(url, silent=True)
			next = ''
		else:
			items = trakt.getTraktAsJson(url)
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				if int(q['limit']) != len(items): raise Exception()
				q.update({'page': str(int(q['page']) + 1)})
				q = (urlencode(q)).replace('%2C', ',')
				next = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = next + '&folderName=%s' % quote_plus(folderName)
			except: next = ''
		if not items: return self.list
		watched_dates = {} if all(isinstance(item, dict) and item.get('last_watched_at') for item in items) else trakt.getWatchedShowsLastWatchedDates()
		for item in items: # rating and votes via TMDb, or I must use `extended=full and it slows down
			try:
				values = {}
				values['next'] = next 
				values['added'] = item.get('listed_at', '')
				values['paused_at'] = item.get('paused_at', '') # for unfinished
				try: values['progress'] = item['progress']
				except: values['progress'] = ''
				show = item.get('show') or item
				values['title'] = show.get('title')
				values['originaltitle'] = values['title']
				values['tvshowtitle'] = values['title']
				values['year'] = str(show.get('year')) if show.get('year') else ''
				ids = show.get('ids', {})
				values['imdb'] = str(ids.get('imdb', '')) if ids.get('imdb') else ''
				values['tmdb'] = str(ids.get('tmdb', '')) if ids.get('tmdb') else ''
				values['tvdb'] = str(ids.get('tvdb', '')) if ids.get('tvdb') else ''
				# lastplayed: history endpoints include last_watched_at; for user lists fetch from watched data
				values['lastplayed'] = item.get('last_watched_at') or watched_dates.get(values['tvdb'], '')
				values['mediatype'] = 'tvshows'
				seasons = item.get('seasons', [])
				if seasons:
					num_1 = sum(len(s['episodes']) for s in seasons if s.get('number', 0) > 0)
					num_2 = int(show.get('aired_episodes', 0))
					values['has_next_episode'] = num_1 < num_2
					values['trakt_watched_episodes'] = num_1
					values['trakt_aired_episodes'] = num_2
				self.list.append(values)
			except:
				
				log_utils.error()
		return self.list

	def favouriteTVShows(self, create_directory=True, folderName=''):
			self.list = []
			try:
				from resources.lib.modules import favourites
				results = favourites.getFavourites('tvshows')
				if results:
					for item in results:
						try:
							values = {}
							values['title'] = item[1].get('title','')
							values['premiered'] = item[1].get('year','')
							values['year'] = item[1].get('year','')
							values['imdb'] = item[1].get('imdb','')
							values['tmdb'] = item[1].get('tmdb','')
							self.list.append(values)
						except:
							
							log_utils.error()
				next = ''
				for i in range(len(self.list)): self.list[i]['next'] = next
				self.worker()
				self.sort(type="shows.favourite")
				if len(self.list) > 0:
					if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
				return self.list
			except:
				
				log_utils.error()
				return []

	def trakt_userList(self, url, create_directory=True, folderName=''):
		self.list = []
		q = dict(parse_qsl(urlsplit(url).query))
		index = int(q['page']) - 1
		def userList_totalItems(url):
			items = trakt.get_all_pages(url)
			if not items: return
			_cached = traktsync.cache_existing(trakt.syncTVShows)
			if _cached:
				watchedItems = [{'show': {'ids': e[0]}, 'seasons': []} for e in _cached]
			else:
				watchedItems = trakt.watchedShows()
			for item in items:
				try:
					values = {}
					values['added'] = item.get('listed_at', '')
					show = item['show']
					values['title'] = show.get('title')
					values['originaltitle'] = values['title']
					values['tvshowtitle'] = values['title']
					try: values['premiered'] = show.get('first_aired', '')[:10]
					except: values['premiered'] = ''
					values['year'] = str(show.get('year', '')) if show.get('year') else ''
					if not values['year']:
						try: values['year'] = str(values['premiered'][:4])
						except: values['year'] = ''
					ids = show.get('ids', {})
					values['imdb'] = str(ids.get('imdb', '')) if ids.get('imdb') else ''
					values['tmdb'] = str(ids.get('tmdb', '')) if ids.get('tmdb') else ''
					values['tvdb'] = str(ids.get('tvdb')) if ids.get('tvdb', '') else ''
					values['rating'] = show.get('rating')
					values['votes'] = show.get('votes')
					airs = show.get('airs', {})
					values['airday'] = airs['day']
					values['airtime'] = airs['time']
					values['airzone'] = airs['timezone']
					values['mediatype'] = 'tvshows'
					try:
						item_list = [item for item in watchedItems if item.get('show').get('title') == show.get('title')]
					except:
						item_list = None
					if item_list:
						try: values['lastplayed'] = item_list[0].get('last_watched_at') # for by date sorting
						except: values['lastplayed'] = ''
					self.list.append(values)
				except:
					
					log_utils.error()
			return self.list
		_force_fresh = control.homeWindow.getProperty('umbrella.trakt.userlist.modified') == 'true'
		if _force_fresh:
			control.homeWindow.clearProperty('umbrella.trakt.userlist.modified')
		self.list = cache.get(userList_totalItems, 0 if _force_fresh else self.traktuserlist_hours, url.split('?')[0] + '?extended=full')
		if not self.list: return
		self.sort() # sort before local pagination
		total_pages = 1
		useNext = True
		if getSetting('services.paginate.lists') == 'true':
			if len(self.list) == int(self.page_limit):
				useNext = False
			paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
			total_pages = len(paginated_ids)
			self.list = paginated_ids[index]
		try:
			if useNext == False: raise Exception()
			if int(q['limit']) != len(self.list): raise Exception()
			if int(q['page']) == total_pages: raise Exception()
			q.update({'page': str(int(q['page']) + 1)})
			q = (urlencode(q)).replace('%2C', ',')
			next = url.replace('?' + urlparse(url).query, '') + '?' + q
			next = next + '&folderName=%s' % quote_plus(folderName)
		except: next = ''
		for i in range(len(self.list)): self.list[i]['next'] = next
		self.worker()
		if self.list is None: self.list = []
		if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
		return self.list

	def trakt_user_lists(self, url, user):
		items = traktsync.fetch_user_lists('', True)
		for item in items:
			try:
				if item['content_type'] == 'movies': continue
				listAction = 'tvshows'
				if item['content_type'] == 'mixed':
					listAction = 'mixed'
				list_name = item['list_name']
				listAction = listAction+'&folderName=%s' % quote_plus(list_name)
				list_owner = item['list_owner']
				list_owner_slug = item['list_owner_slug']
				list_id = item['trakt_id']
				list_url = self.traktlist_link % (list_owner_slug, list_id)
				list_count = item['item_count']
				next = ''
				if getSetting('trakt.lists.showowner') == 'true':
					label = '%s - [COLOR %s]%s[/COLOR]' % (list_name, self.highlight_color, list_owner)
				else:
					label = '%s' % (list_name)
				self.list.append({'name': label, 'url': list_url, 'list_owner': list_owner, 'list_owner_slug': list_owner_slug, 'list_name': list_name, 'list_id': list_id, 'context': list_url, 'next': next, 'list_count': list_count, 'image': 'trakt.png', 'icon': 'DefaultVideoPlaylists.png', 'action': listAction})
			except:
				
				log_utils.error()
		self.list = sorted(self.list, key=lambda k: re.sub(r'(^the |^a |^an )', '', k['name'].lower()))
		return self.list

	def trakt_public_list(self, url):
		try:
			items = trakt.getTrakt(url).json()
		except:
			
			log_utils.error()
		try:
			q = dict(parse_qsl(urlsplit(url).query))
			if int(q['limit']) != len(items): raise Exception()
			q.update({'page': str(int(q['page']) + 1)})
			q = (urlencode(q)).replace('%2C', ',')
			next = url.replace('?' + urlparse(url).query, '') + '?' + q
		except: next = ''

		for item in items:
			try:
				list_item = item.get('list', {})
				list_name = list_item.get('name', '')
				list_id = list_item.get('ids', {}).get('trakt', '')

				list_content = traktsync.fetch_public_list(list_id)
				if not list_content: pass
				else: 
					if list_content.get('content_type', '') == 'movies': continue

				list_owner = list_item.get('user', {}).get('username', '')
				list_owner_slug = list_item.get('user', {}).get('ids', {}).get('slug', '')
				if not list_owner_slug: list_owner_slug = list_owner.lower()
				if any(list_item.get('privacy', '') == value for value in ('private', 'friends')): continue
				if list_item.get('user', {}).get('private') is True: continue

				if list_owner_slug == 'trakt': list_url = 'https://api.trakt.tv/lists/%s/items/?limit=%s&page=1' % (list_id, self.page_limit)
				else: list_url = self.traktlist_link % (list_owner_slug, list_id)
				if getSetting('trakt.lists.showowner') == 'true':
					label = '%s - [COLOR %s]%s[/COLOR]' % (list_name, self.highlight_color, list_owner)
				else:
					label = '%s' % (list_name)
				self.list.append({'name': label, 'list_type': 'traktPulicList', 'url': list_url, 'list_owner': list_owner, 'list_name': list_name, 'list_id': list_id, 'context': list_url, 'next': next, 'image': 'trakt.png', 'icon': 'trakt.png', 'action': 'tvshows&folderName=%s' % quote_plus(list_name)})
			except:
				
				log_utils.error()
		return self.list
	def mbd_top_lists(self):
		try:
			listType = 'show'
			items = mdblist.getMDBTopList(self, listType)
			next = ''
		except:
			
			log_utils.error()
		for item in items:
			try:
				list_name = item.get('params', {}).get('list_name', '')
				list_id = item.get('params', {}).get('list_id', '')
				list_owner = item.get('unique_ids', {}).get('user', '')
				list_count = item.get('params', {}).get('list_count', '')
				list_url = self.mbdlist_list_items % (list_id)
				label = '%s - %s shows' % (list_name, list_count)
				self.list.append({'name': label, 'url': list_url, 'list_owner': list_owner, 'list_name': list_name, 'list_id': list_id, 'context': list_url, 'next': next, 'image': 'mdblist.png', 'icon': 'mdblist.png', 'action': 'tvshows&folderName=%s' % quote_plus(list_name)})
			except:
				
				log_utils.error()
		return self.list
	def mdb_list_items(self, url, create_directory=True, folderName=''):
		self.list = []
		q = dict(parse_qsl(urlsplit(url).query))
		index = int(q['page']) - 1
		def userList_totalItems(url):
			items = mdblist.getMDBItems(url)
			if not items: return
			for item in items:
				try:
					values = {}
					values['title'] = item.get('title', '')
					values['originaltitle'] = item.get('title', '')
					values['tvshowtitle'] = item.get('title', '')
					try: values['premiered'] = item['release_year']
					except: values['premiered'] = ''
					values['year'] = str(item.get('release_year', '')) if item.get('release_year') else ''
					values['imdb'] = str(item.get('imdb', '')) if item.get('imdb') else ''
					values['rank'] = item.get('rank')
					self.list.append(values)
				except:
					
					log_utils.error()
			return self.list
		self.list = userList_totalItems(url)
		if not self.list: return
		self.sort() # sort before local pagination
		next = ''
		if getSetting('services.paginate.lists') == 'true':
			total_pages = 1
			if len(self.list) == int(self.page_limit):
				useNext = False
			else:
				useNext = True
			paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
			total_pages = len(paginated_ids)
			self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if int(self.page_limit) != len(self.list): raise Exception()
				if int(q['page']) == total_pages: raise Exception()
				q.update({'page': str(int(q['page']) + 1)})
				q = (urlencode(q)).replace('%2C', ',')
				next = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = next + '&folderName=%s' % quote_plus(folderName)
			except: next = ''
		for i in range(len(self.list)): self.list[i]['next'] = next
		self.worker()
		if self.list is None: self.list = []
		if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
		return self.list
	def mdb_list_for_library(self, url):
		"""Fetch all show items from an MDBList list URL and enrich with TMDB metadata for library import."""
		self.list = []
		try:
			from resources.lib.modules import mdblist
			items = mdblist.get_list_items_for_library(url)
			if not items: return []
			for item in items:
				if item.get('mediatype') != 'tvshow':
					continue
				values = {
					'title': item.get('title', ''),
					'tvshowtitle': item.get('title', ''),
					'originaltitle': item.get('title', ''),
					'year': item.get('year', ''),
					'imdb': item.get('imdb', ''),
					'mediatype': 'tvshow',
				}
				self.list.append(values)
			if self.list:
				self.worker()
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
		return self.list if self.list else []

	def getMDBUserList(self, create_directory=True, folderName='', addremove=False):
		self.list = []
		try:
			self.list = cache.get(self.mbd_user_lists, 0, addremove)
			if self.list is None: self.list = []
			if create_directory: self.addDirectory(self.list, folderName=folderName)
			return self.list

		except:
			
			log_utils.error()
	def mbd_user_lists(self, addremove):
		try:
			listType = 'show'
			items = mdblist.getMDBUserList(self, listType, addremove=addremove)
			next = ''
		except:

			log_utils.error()
		for item in items:
			try:
				list_name = item.get('params', {}).get('list_name', '')
				list_id = item.get('params', {}).get('list_id', '')
				list_owner = item.get('unique_ids', {}).get('user', '')
				list_count = item.get('params', {}).get('list_count', '')
				list_url = self.mbdlist_list_items % (list_id)
				label = '%s - (%s)' % (list_name, list_count)
				folderN = quote_plus(list_name)
				self.list.append({'name': label, 'url': list_url, 'list_owner': list_owner, 'list_name': list_name, 'list_id': list_id, 'context': list_url, 'next': next, 'image': 'mdblist.png', 'icon': 'mdblist.png','folderName': folderN, 'action': 'tvshows'})
			except:
				
				log_utils.error()
		return self.list

	def getMDBLikedLists(self, create_directory=True, folderName=''):
		self.list = []
		try:
			self.list = cache.get(self.mbd_liked_lists, 0)
			if self.list is None: self.list = []
			if create_directory: self.addDirectory(self.list, folderName=folderName)
			return self.list
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
	def mbd_liked_lists(self):
		try:
			listType = 'show'
			items = mdblist.getMDBLikedLists(self, listType)
			next = ''
		except:
			from resources.lib.modules import log_utils
			log_utils.error()
			items = []
		for item in (items or []):
			try:
				list_name = item.get('params', {}).get('list_name', '')
				list_id = item.get('params', {}).get('list_id', '')
				list_owner = item.get('params', {}).get('list_owner', '')
				list_count = item.get('params', {}).get('list_count', '')
				list_url = self.mbdlist_list_items % (list_id)
				if list_owner:
					label = '%s by [COLOR %s]%s[/COLOR] - (%s)' % (list_name, self.highlight_color, list_owner, list_count)
				else:
					label = '%s - (%s)' % (list_name, list_count)
				folderN = quote_plus(list_name)
				self.list.append({'name': label, 'url': list_url, 'list_owner': list_owner, 'list_name': list_name,
					'list_id': list_id, 'context': list_url, 'next': next, 'image': 'mdblist.png', 'icon': 'mdblist.png',
					'folderName': folderN, 'action': 'tvshows'})
			except:
				from resources.lib.modules import log_utils
				log_utils.error()
		return self.list

	def tmdb_v4_userlists(self, create_directory=True, folderName=''):
		self.list = []
		try:
			from resources.lib.modules import tmdb4
			v4_lists = tmdb4.get_user_lists()
			for lst in v4_lists:
				url = self.tmdb_link + '/4/list/%s?page=1' % lst.get('id')
				art_path = lst.get('poster_path') or lst.get('backdrop_path', '')
				image = ('https://image.tmdb.org/t/p/w500' + art_path) if art_path else 'tmdb.png'
				self.list.append({'name': lst.get('name', ''), 'url': url, 'image': image, 'icon': 'DefaultVideoPlaylists.png', 'action': 'tmdbTvshows&folderName=%s' % quote_plus(lst.get('name', ''))})
			if self.list is None: self.list = []
			if create_directory: self.addDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()

	def tmdb_v4_watchlist(self, url, create_directory=True, folderName=''):
		self.list = []
		try:
			if getSetting('tmdb.paginate.lists') != 'true':
				all_items = []
				current_url = url
				while current_url:
					page_items = tmdb_indexer().tmdb_collections_list(current_url) or []
					if not page_items: break
					next_url = page_items[0].get('next', '')
					for item in page_items: item['next'] = ''
					all_items.extend(page_items)
					if not next_url: break
					current_url = next_url
				self.list = all_items
			else:
				self.list = tmdb_indexer().tmdb_collections_list(url)
			if self.list is None: self.list = []
			if create_directory: self.sort(type='shows.watchlist')
			if create_directory: self.tvshowDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()

	def get_mdbuser_watchlist(self, url=None, create_directory=True, folderName=''):
		self.list = []
		try:
			try:
				if not url or '?' not in url:
					url = 'mdbwatchlist?limit=%s&page=1' % self.page_limit
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				index = 0
			listType = 'tvshow'
			self.list = cache.get(mdblist.get_user_watchlist, 0, listType)
			if self.list is None: self.list = []
			self.worker()
			self.sort(type='shows.watchlist')
			next = ''
			if getSetting('services.paginate.lists') == 'true' and self.list:
				paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
				total_pages = len(paginated_ids)
				self.list = paginated_ids[index] if index < total_pages else []
				try:
					if index + 1 >= total_pages: raise Exception()
					next_page = index + 2
					next = 'plugin://plugin.video.umbrella/?action=mdbUserWatchListTVShows&url=%s&page=%s&folderName=%s' % (
						quote_plus('mdbwatchlist?limit=%s&page=%s' % (self.page_limit, next_page)),
						str(next_page), quote_plus(folderName))
				except: pass
			for i in range(len(self.list)): self.list[i]['next'] = next
			hasNext = bool(next)
			return self.tvshowDirectory(self.list, next=hasNext, folderName=folderName)
		except:
			from resources.lib.modules import log_utils
			log_utils.error()

	def get_mdbuser_collection(self, url=None, create_directory=True, folderName=''):
		self.list = []
		try:
			try:
				if not url or '?' not in url:
					url = 'mdbcollection?limit=%s&page=1' % self.page_limit
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				index = 0
			listType = 'tvshow'
			self.list = cache.get(mdblist.get_user_collection, 0, listType)
			if self.list is None: self.list = []
			self.worker()
			self.sort(type='shows.watchlist')
			next = ''
			if getSetting('services.paginate.lists') == 'true' and self.list:
				paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
				total_pages = len(paginated_ids)
				self.list = paginated_ids[index] if index < total_pages else []
				try:
					if index + 1 >= total_pages: raise Exception()
					next_page = index + 2
					next = 'plugin://plugin.video.umbrella/?action=mdbUserCollectionTVShows&url=%s&page=%s&folderName=%s' % (
						quote_plus('mdbcollection?limit=%s&page=%s' % (self.page_limit, next_page)),
						str(next_page), quote_plus(folderName))
				except: pass
			for i in range(len(self.list)): self.list[i]['next'] = next
			hasNext = bool(next)
			return self.tvshowDirectory(self.list, next=hasNext, folderName=folderName)
		except:
			from resources.lib.modules import log_utils
			log_utils.error()

	def imdb_list(self, url, isRatinglink=False, folderName=''):
		list = [] ; items = [] ; dupes = []
		try:
			for i in re.findall(r'date\[(\d+)\]', url):
				url = url.replace('date[%s]' % i, (self.date_time - timedelta(days=int(i))).strftime('%Y-%m-%d'))
			result = client.request(url)
			result = result.replace('\n', ' ')
			items = client.parseDOM(result, 'div', attrs = {'class': '.+? lister-item'}) + client.parseDOM(result, 'div', attrs = {'class': 'lister-item .+?'})
			items += client.parseDOM(result, 'div', attrs = {'class': 'list_item.+?'})
			items += client.parseDOM(result, 'li', attrs = {'class': 'ipc-metadata-list-summary-item'})
		except:
			
			log_utils.error()
			return
		try:
			# HTML syntax error, " directly followed by attribute name. Insert space in between. parseDOM can otherwise not handle it.
			result = result.replace('"class="lister-page-next', '" class="lister-page-next')
			next = client.parseDOM(result, 'a', ret='href', attrs = {'class': 'lister-page-next.+?'})
			if len(next) == 0:
				next = client.parseDOM(result, 'div', attrs = {'class': 'pagination'})[0]
				next = zip(client.parseDOM(next, 'a', ret='href'), client.parseDOM(next, 'a'))
				next = [i[0] for i in next if 'Next' in i[1]]
			next = url.replace(urlparse(url).query, urlparse(next[0]).query)
			next = client.replaceHTMLCodes(next)
			next = next + '&folderName=%s' % quote_plus(folderName)
		except: next = ''
		for item in items:
			try:
				#title = client.replaceHTMLCodes(client.parseDOM(item, 'a')[1])
				title = client.replaceHTMLCodes(client.parseDOM(item, 'h3')[0]).split('. ')[1]
				#year = client.parseDOM(item, 'span', attrs = {'class': 'lister-item-year.+?'})
				year = client.parseDOM(item, 'span', attrs ={'class': '.*?dli-title-metadata-item'})[0]
				#year += client.parseDOM(item, 'span', attrs = {'class': 'year_type'})
				year = year[:4]
				#year = re.findall(r'(\d{4})', year[0])[0]
				if int(year) > int((self.date_time).strftime('%Y')): raise Exception()
				imdb = client.parseDOM(item, 'a', ret='href')[0]
				imdb = re.findall(r'(tt\d*)', imdb)[0]
				if imdb in dupes: raise Exception()
				dupes.append(imdb)
				rating = votes = ''
				try:
					#rating = client.parseDOM(item, 'div', attrs = {'class': 'ratings-bar'})
					#rating = client.parseDOM(rating, 'strong')[0]
					ratingItem = client.parseDOM(item, 'div', attrs = {'class': '.*?dli-ratings-container'})
					rating = re.findall(r'(?<=</svg>).*?(?=<span)', ratingItem[0])
				except:
					try:
						rating = client.parseDOM(item, 'span', attrs = {'class': 'rating-rating'})
						rating = client.parseDOM(rating, 'span', attrs = {'class': 'value'})[0]
					except:
						try: rating = client.parseDOM(item, 'div', ret='data-value', attrs = {'class': '.*?imdb-rating'})[0] 
						except:
							try: rating = client.parseDOM(item, 'span', attrs = {'class': 'ipl-rating-star__rating'})[0]
							except: rating = ''
				try: 
					#votes = client.parseDOM(item, 'span', attrs = {'name': 'nv'})[0]
					votes = re.findall(r'(?<=-->).*?(?=<)', ratingItem[0])[0]
				except:
					try: votes = client.parseDOM(item, 'div', ret='title', attrs = {'class': '.*?rating-list'})[0]
					except:
						try: votes = re.findall(r'\((.+?) vote(?:s|)\)', votes)[0]
						except: votes = ''
				list.append({'title': title, 'tvshowtitle': title, 'originaltitle': title, 'year': year, 'imdb': imdb, 'tmdb': '', 'tvdb': '', 'rating': rating, 'votes': votes, 'next': next})
			except:
				
				log_utils.error()
		return list

	def imdb_genre_list(self, url, isRatinglink=False, folderName=''):
			list = [] ; items = [] ; dupes = []
			try:
				for i in re.findall(r'date\[(\d+)\]', url):
					url = url.replace('date[%s]' % i, (self.date_time - timedelta(days=int(i))).strftime('%Y-%m-%d'))
				result = client.request(url)
				result = result.replace('\n', ' ')
				items = client.parseDOM(result, 'div', attrs = {'class': 'ipc-metadata-list-summary-item__tc'})
			except:
				
				log_utils.error()
				return
			next= ''
			for item in items:
				try:
					main_title = client.parseDOM(item, 'h3', attrs = {'class': 'ipc-title__text'})
					title = main_title[0].split('. ')[1]
					year = client.parseDOM(item, 'span', attrs = {'class': '.*?dli-title-metadata-item'})[0]
					year = year[:4]
					if int(year) > int((self.date_time).strftime('%Y')): raise Exception()
					imdb = client.parseDOM(item, 'a', ret='href')[0]
					imdb = re.findall(r'(tt\d*)', imdb)[0]
					if imdb in dupes: raise Exception()
					dupes.append(imdb)
					rating = votes = ''
					list.append({'title': title, 'tvshowtitle': title, 'originaltitle': title, 'year': year, 'imdb': imdb, 'tmdb': '', 'tvdb': '', 'rating': rating, 'votes': votes, 'next': next})
				except:
					
					log_utils.error()
			return list

	def imdb_person_list(self, url):
		list = []
		try:
			result = client.request(url)
			#items = client.parseDOM(result, 'div', attrs = {'class': '.+? mode-detail'})
			items = client.parseDOM(result, 'div', attrs = {'class': 'ipc-metadata-list-summary-item__tc'})
		except: return
		for item in items:
			try:
				name = client.parseDOM(item, 'img', ret='alt')[0]
				url = client.parseDOM(item, 'a', ret='href')[0]
				url = re.findall(r'(nm\d*)', url, re.I)[0]
				url = self.person_link % url
				url = client.replaceHTMLCodes(url)
				image = client.parseDOM(item, 'img', ret='src')[0]
				image = re.sub(r'(?:_SX|_SY|_UX|_UY|_CR|_AL)(?:\d+|_).+?\.', '_SX500.', image)
				image = client.replaceHTMLCodes(image)
				list.append({'name': name, 'url': url, 'image': image})
			except:
				
				log_utils.error()
		return list

	def _get_trakt_full_sync_interval(self):
		"""Return full-sync interval (seconds) from settings, falling back safely to 24h."""
		try:
			raw = getSetting('cache.traktprogress.fullsync')
			hours = int(raw) if raw not in (None, '') else 24
			return max(1, hours) * 3600
		except (TypeError, ValueError):
			return 24 * 3600

	def _is_trakt_progress_delta_enabled(self):
		raw = getSetting('cache.traktprogress.delta')
		return True if raw in (None, '') else (raw == 'true')

	def _progress_full_sync_key(self, trakt_user=None, watched_progress=None):
		user = self.trakt_user if trakt_user is None else trakt_user
		watched = self.watched_progress if watched_progress is None else bool(watched_progress)
		return 'trakt_tvshow_progress_full_sync_%s_%d' % (user, int(watched))

	def _get_progress_full_sync_at(self, trakt_user=None, watched_progress=None):
		row = cache.cache_get(self._progress_full_sync_key(trakt_user, watched_progress))
		if not row: return 0
		try: return int(row['value'])
		except (TypeError, ValueError, KeyError): return int(row.get('date') or 0)

	def _set_progress_full_sync_at(self, timestamp, trakt_user=None, watched_progress=None):
		cache.cache_insert(self._progress_full_sync_key(trakt_user, watched_progress), str(int(timestamp)))

	def invalidate_trakt_progress_cache(self, trakt_user=None):
		"""Remove cached Progress Shows lists and full-sync markers for a Trakt account."""
		user = self.trakt_user if trakt_user is None else trakt_user
		for watched in (False, True):
			cache.remove(self.trakt_tvshow_progress, user, watched)
			self._set_progress_full_sync_at(0, trakt_user=user, watched_progress=watched)

	def needs_trakt_progress_full_sync(self, now=None):
		now_ts = int(time.time()) if now is None else int(now)
		last_full = self._get_progress_full_sync_at()
		return last_full <= 0 or (now_ts - last_full) >= self._get_trakt_full_sync_interval()

	def refresh_trakt_progress_cache(self, episodes_watched_at=0, forced=False):
		"""Return Trakt Progress Shows using local cache + incremental delta sync when possible."""
		now_ts = int(time.time())
		last_cached = cache.timeout(self.trakt_tvshow_progress, self.trakt_user, self.watched_progress)
		full_sync_due = self.needs_trakt_progress_full_sync(now=now_ts)
		needs_refresh = forced or (episodes_watched_at > last_cached + 15) or (last_cached > 0 and full_sync_due)
		if not needs_refresh:
			if last_cached > 0:
				existing = cache.cache_existing(self.trakt_tvshow_progress, self.trakt_user, self.watched_progress)
				if isinstance(existing, list):
					if self._get_progress_full_sync_at() <= 0:
						self._set_progress_full_sync_at(last_cached)
					return existing
			items = cache.get_coalesced(self.trakt_tvshow_progress, self.trakt_progress_hours, self.trakt_user, self.watched_progress)
			if items:
				if self._get_progress_full_sync_at() <= 0:
					self._set_progress_full_sync_at(cache.timeout(self.trakt_tvshow_progress, self.trakt_user, self.watched_progress) or now_ts)
				return items
			return []
		if (not forced and not full_sync_due and last_cached > 0 and self._is_trakt_progress_delta_enabled()):
			existing = cache.cache_existing(self.trakt_tvshow_progress, self.trakt_user, self.watched_progress)
			if isinstance(existing, list) and existing:
				delta = trakt.get_progress_shows_delta(last_cached, activity_at=episodes_watched_at)
				if delta:
					patched = self._apply_trakt_progress_delta(existing, delta)
					if patched is not None:
						key = cache._hash_function(self.trakt_tvshow_progress, (self.trakt_user, self.watched_progress))
						cache.cache_insert(key, cache.encode_value(patched))
						return patched
		items = cache.get_coalesced(self.trakt_tvshow_progress, 0, self.trakt_user, self.watched_progress)
		if items:
			self._set_progress_full_sync_at(int(time.time()))
		return items or []

	def _run_trakt_progress_revalidate(self):
		"""Executed by service.py BackgroundRefreshWorker to delta-sync Progress Shows off the plugin invoker."""
		if homeWindow.getProperty('umbrella.trakt_progress.bg_running') == 'true':
			return
		homeWindow.setProperty('umbrella.trakt_progress.bg_running', 'true')
		try:
			trakt_user = self.trakt_user
			watched_progress = self.watched_progress
			before_ts = cache.timeout(self.trakt_tvshow_progress, trakt_user, watched_progress)
			ep_watched_at, hidden_at = trakt.getBrowseProgressActivities()
			hidden_changed = False
			if hidden_at and hidden_at > traktsync.last_sync('last_hiddenProgress_at'):
				def _hidden_ids():
					rows = traktsync.fetch_hidden_progress() or []
					return {(str(r.get('imdb') or ''), str(r.get('tvdb') or '')) for r in rows}
				before_hidden = _hidden_ids()
				trakt.sync_hidden_progress(forced=True)
				hidden_changed = (_hidden_ids() != before_hidden)
			self.refresh_trakt_progress_cache(episodes_watched_at=ep_watched_at)
			after_ts = cache.timeout(self.trakt_tvshow_progress, trakt_user, watched_progress)
			if (after_ts > before_ts or hidden_changed) and not control.condVisibility('Player.HasVideo'):
				folder_path = control.infoLabel('Container.FolderPath') or ''
				plugin_name = control.infoLabel('Container.PluginName') or ''
				if 'plugin.video.umbrella' in folder_path or 'plugin.video.umbrella' in plugin_name:
					# Inside Umbrella: only refresh the Progress list itself. Never fire UpdateLibrary mid-navigation (Seasons/Episodes).
					if 'action=shows_progress' in folder_path:
						control.safe_container_refresh()
				else:
					control.trigger_widget_refresh()
		except Exception:
			log_utils.error()
		finally:
			try: homeWindow.clearProperty('umbrella.trakt_progress.bg_running')
			except Exception: pass

	def _schedule_trakt_progress_revalidate(self):
		"""Queue Trakt activity check and delta/full refresh for service.py (0 threads in plugin invoker)."""
		try:
			now = time.time()
			if homeWindow.getProperty('umbrella.trakt_progress.bg_running') == 'true':
				return
			try:
				last_chk = float(homeWindow.getProperty('umbrella.trakt_progress.bg_check_at') or 0)
			except (TypeError, ValueError):
				last_chk = 0.0
			if (now - last_chk) < 30.0:
				return
			homeWindow.setProperty('umbrella.trakt_progress.bg_check_at', str(now))
			from resources.lib.database import trakt_queue
			trakt_queue.enqueue_refresh('trakt_progress')
		except Exception:
			log_utils.error()

	@staticmethod
	def _match_show_index(upd, by_imdb, by_tvdb, by_tmdb):
		imdb = str(upd.get('imdb') or '')
		if imdb and imdb in by_imdb: return by_imdb[imdb]
		tvdb = str(upd.get('tvdb') or '')
		if tvdb and tvdb in by_tvdb: return by_tvdb[tvdb]
		tmdb = str(upd.get('tmdb') or '')
		if tmdb and tmdb in by_tmdb: return by_tmdb[tmdb]
		return None

	@staticmethod
	def _build_delta_show_stub(upd):
		title = upd.get('title') or ''
		return {
			'next': '', 'added': '', 'paused_at': '', 'progress': '',
			'title': title, 'originaltitle': title, 'tvshowtitle': title,
			'year': upd.get('year') or '', 'imdb': upd.get('imdb') or '',
			'tmdb': upd.get('tmdb') or '', 'tvdb': upd.get('tvdb') or '',
			'lastplayed': upd.get('lastplayed') or '', 'mediatype': 'tvshows',
			'has_next_episode': bool(upd.get('has_next_episode')),
			'trakt_watched_episodes': int(upd.get('trakt_watched_episodes') or 0),
			'trakt_aired_episodes': int(upd.get('trakt_aired_episodes') or 0)
		}

	_PROGRESS_PRELOAD_PAGES = 3

	def _progress_page_limit(self):
		try:
			return max(int(self.page_limit or 20), 1)
		except (TypeError, ValueError):
			return 20

	def _can_lazy_enrich_progress(self, sort_type_name='progress'):
		"""True when pagination is on and sort order only needs Trakt fields."""
		if getSetting('services.paginate.lists') != 'true':
			return False
		try:
			sort_type = int(getSetting('sort.%s.type' % sort_type_name) or '0')
		except (TypeError, ValueError):
			sort_type = 0
		# 0=Default (lastplayed), 1=Title, 6=Last Played are all present in Trakt's response.
		return sort_type in (0, 1, 6)

	def _enrich_progress_subset(self, subset):
		"""Run self.worker() on a slice of progress items; returns (enriched_list, dropped_list)."""
		if not subset:
			return [], []
		input_copy = [dict(i) for i in subset if isinstance(i, dict)]
		saved_list = self.list
		try:
			self.list = input_copy
			self.worker()
			enriched = []
			for item in (self.list or []):
				if isinstance(item, dict):
					item['_meta_enriched'] = True
					enriched.append(item)
		finally:
			self.list = saved_list
		by_imdb, by_tvdb, by_tmdb = {}, {}, {}
		for idx, item in enumerate(enriched):
			if item.get('imdb'): by_imdb[str(item['imdb'])] = idx
			if item.get('tvdb'): by_tvdb[str(item['tvdb'])] = idx
			if item.get('tmdb'): by_tmdb[str(item['tmdb'])] = idx
		dropped = [
			orig for orig in subset
			if isinstance(orig, dict) and self._match_show_index(orig, by_imdb, by_tvdb, by_tmdb) is None
		]
		return enriched, dropped

	@classmethod
	def _merge_enriched_items(cls, items, enriched_items, dropped_items=None, preserve_trakt_fields=False):
		"""Replace un-enriched items in-place with enriched metadata and drop unresolvable items."""
		out = list(items)
		by_imdb, by_tvdb, by_tmdb = {}, {}, {}
		for idx, item in enumerate(out):
			if not isinstance(item, dict): continue
			if item.get('imdb'): by_imdb[str(item['imdb'])] = idx
			if item.get('tvdb'): by_tvdb[str(item['tvdb'])] = idx
			if item.get('tmdb'): by_tmdb[str(item['tmdb'])] = idx
		changed = False
		for upd in (enriched_items or []):
			if not isinstance(upd, dict): continue
			match_idx = cls._match_show_index(upd, by_imdb, by_tvdb, by_tmdb)
			if match_idx is None:
				continue
			cur = out[match_idx]
			if cur.get('_meta_enriched') is not False:
				continue
			merged = dict(upd)
			merged['_meta_enriched'] = True
			if preserve_trakt_fields:
				for field in ('lastplayed', 'has_next_episode', 'trakt_watched_episodes', 'trakt_aired_episodes'):
					if field in cur and cur[field] not in (None, ''):
						merged[field] = cur[field]
			out[match_idx] = merged
			changed = True
		drop_indices = set()
		for drop in (dropped_items or []):
			if not isinstance(drop, dict): continue
			match_idx = cls._match_show_index(drop, by_imdb, by_tvdb, by_tmdb)
			if match_idx is not None and out[match_idx].get('_meta_enriched') is False:
				drop_indices.add(match_idx)
		if drop_indices:
			out = [item for idx, item in enumerate(out) if idx not in drop_indices]
			changed = True
		return out, changed

	def _persist_enriched_progress_items(self, enriched_items, dropped_items=None):
		"""Merge newly enriched progress items into cache.db without changing the Trakt sync date."""
		if not enriched_items and not dropped_items:
			return False
		try:
			before_ts, existing = cache.cache_existing_with_date(self.trakt_tvshow_progress, self.trakt_user, self.watched_progress) # one SQLite open; date+value read atomically
			if not isinstance(existing, list) or not existing:
				return False
			items, changed = self._merge_enriched_items(
				existing, enriched_items, dropped_items=dropped_items, preserve_trakt_fields=True
			)
			if changed:
				key = cache._hash_function(self.trakt_tvshow_progress, (self.trakt_user, self.watched_progress))
				return cache.cache_update_value(key, cache.encode_value(items), expected_date=before_ts)
			return False
		except Exception:
			log_utils.error()
			return False

	def _prepare_progress_items(self, items, hide_widget_watched=False):
		"""Filter hidden/watched shows and sort Progress Shows identically for display and prefetch."""
		self.list = list(items) if items else []
		try:
			hidden = traktsync.fetch_hidden_progress()
			hidden_imdb = {str(i['imdb']) for i in hidden if i.get('imdb')}
			hidden_tvdb = {str(i['tvdb']) for i in hidden if i.get('tvdb')}
			self.list = [i for i in self.list if not (
				(i.get('imdb') and str(i['imdb']) in hidden_imdb) or
				(i.get('tvdb') and str(i['tvdb']) in hidden_tvdb)
			)]
		except: pass
		self.sort(type='progress')
		if self.list is None: self.list = []
		indicators_cache = {}
		if self.list and (not self.watched_progress or hide_widget_watched):
			# Pre-load syncSeasons only for ambiguous items where Trakt counts don't already guarantee unwatched.
			ambiguous = [
				i for i in self.list
				if i.get('has_next_episode')
				and int(i.get('trakt_aired_episodes') or 0) <= int(i.get('trakt_watched_episodes') or 0)
			]
			if ambiguous:
				indicators_cache = bulk_get_trakt_season_indicators(ambiguous)
			filtered = []
			for i in self.list:
				try:
					if not i.get('has_next_episode'):
						# Trakt API confirms user watched all aired episodes; treat as watched for filtering
						watched = True
					else:
						trakt_aired = int(i.get('trakt_aired_episodes') or 0)
						trakt_watched = int(i.get('trakt_watched_episodes') or 0)
						if trakt_aired > trakt_watched:
							watched = False
						else:
							imdb_id, tvdb_id = str(i.get('imdb') or ''), str(i.get('tvdb') or '')
							cache_key = (imdb_id, tvdb_id)
							if cache_key in indicators_cache:
								indicators = indicators_cache[cache_key]
							else:
								indicators = getSeasonIndicators(imdb_id, tvdb_id, tmdb=i.get('tmdb', ''), has_next_episode=True, tmdb_total_aired=i.get('total_aired_episodes'), allow_live_refresh=False)
								indicators_cache[cache_key] = indicators
							watched = (getTVShowOverlay(indicators[1] if indicators else None, imdb_id, tvdb_id) == '5') if indicators else False
							if watched:
								re_count = getShowCount(indicators[1], imdb_id, tvdb_id)
								cached_total = int(re_count.get('total', 0)) if re_count else 0
								if (re_count is None or int(re_count.get('unwatched', 0)) > 0
										or (trakt_aired > cached_total)):
									watched = False
					if not self.watched_progress and watched: continue
					if hide_widget_watched and watched: continue
					filtered.append(i)
				except: filtered.append(i)
			self.list = filtered
		return self.list, indicators_cache

	def _schedule_trakt_progress_prefetch(self, page_index, page_limit):
		"""Queue background metadata enrichment for an upcoming Progress Shows page."""
		try:
			prop = 'umbrella.trakt_progress.prefetch.%s.%d.%d' % (
				self.trakt_user or 'default', int(bool(self.watched_progress)), int(page_index)
			)
			now = time.time()
			try: last_try = float(homeWindow.getProperty(prop) or 0)
			except (TypeError, ValueError): last_try = 0.0
			if (now - last_try) < 30.0:
				return
			homeWindow.setProperty(prop, str(now))
			from resources.lib.database import trakt_queue
			trakt_queue.enqueue_refresh('trakt_progress_prefetch', {
				'page_index': int(page_index),
				'page_limit': int(page_limit),
				'trakt_user': self.trakt_user,
				'watched_progress': bool(self.watched_progress),
			})
		except Exception:
			log_utils.error()

	def _run_trakt_progress_prefetch(self, page_index, page_limit=None):
		"""Executed by service.py BackgroundRefreshWorker to warm metadata for an upcoming page."""
		try:
			page_index = int(page_index)
			if page_index < 0:
				return False
			limit = max(int(page_limit or self._progress_page_limit()), 1)
			existing = cache.cache_existing(self.trakt_tvshow_progress, self.trakt_user, self.watched_progress)
			if not isinstance(existing, list) or not existing:
				return False
			prepared, _ = self._prepare_progress_items(existing, hide_widget_watched=False)
			start = page_index * limit
			if start >= len(prepared):
				return False
			page_slice = prepared[start:start + limit]
			cold = [i for i in page_slice if isinstance(i, dict) and i.get('_meta_enriched') is False]
			if not cold:
				return False
			enriched, _dropped = self._enrich_progress_subset(cold)
			# Leave dropped items as _meta_enriched: False so transient TMDb errors recover on next visit.
			return self._persist_enriched_progress_items(enriched, dropped_items=None)
		except Exception:
			log_utils.error()
			return False

	def _apply_trakt_progress_delta(self, existing, updates):
		"""Patch changed shows into the cached Progress Shows list without a full Trakt reload."""
		try:
			by_imdb, by_tvdb, by_tmdb = {}, {}, {}
			items = list(existing)
			for idx, item in enumerate(items):
				if not isinstance(item, dict): continue
				if item.get('imdb'): by_imdb[str(item['imdb'])] = idx
				if item.get('tvdb'): by_tvdb[str(item['tvdb'])] = idx
				if item.get('tmdb'): by_tmdb[str(item['tmdb'])] = idx
			new_items = []
			cold_promoted = []
			remove_indices = set()
			for upd in updates:
				if not isinstance(upd, dict): continue
				match_idx = self._match_show_index(upd, by_imdb, by_tvdb, by_tmdb)
				has_next = bool(upd.get('has_next_episode'))
				if match_idx is not None:
					if not self.watched_progress and not has_next:
						remove_indices.add(match_idx)
					else:
						entry = dict(items[match_idx])
						entry['lastplayed'] = upd.get('lastplayed') or entry.get('lastplayed', '')
						entry['has_next_episode'] = has_next
						entry['trakt_watched_episodes'] = int(upd.get('trakt_watched_episodes') or 0)
						entry['trakt_aired_episodes'] = int(upd.get('trakt_aired_episodes') or 0)
						if entry.get('_meta_enriched') is False:
							remove_indices.add(match_idx)
							cold_promoted.append(entry)
						else:
							items[match_idx] = entry
				else:
					if not self.watched_progress and not has_next:
						continue
					new_items.append(self._build_delta_show_stub(upd))
			if remove_indices:
				items = [item for idx, item in enumerate(items) if idx not in remove_indices]
			to_enrich = cold_promoted + new_items
			if to_enrich:
				enriched, _ = self._enrich_progress_subset(to_enrich)
				items.extend(enriched)
			return items
		except:
			log_utils.error()
			return None

	def tvshow_progress(self, url, folderName=''):
		self.list = []
		try:
			try:
				if '?' not in url:
					url = 'progresstv?limit=%s&page=1' % self.page_limit
				q = dict(parse_qsl(urlsplit(url).query))
				index = max(int(q.get('page', 1)) - 1, 0)
			except:
				q = {'limit': self.page_limit, 'page': '1'}
				index = 0
			# Stale-while-revalidate: serve local cache immediately (0 HTTP calls) and refresh in background.
			existing = cache.cache_existing(self.trakt_tvshow_progress, self.trakt_user, self.watched_progress)
			if isinstance(existing, list) and existing:
				self.list = list(existing)
				self._schedule_trakt_progress_revalidate()
			else:
				ep_watched_at, hidden_at = trakt.getBrowseProgressActivities()
				if hidden_at and hidden_at > traktsync.last_sync('last_hiddenProgress_at'):
					trakt.sync_hidden_progress(forced=True)
				self.list = self.refresh_trakt_progress_cache(episodes_watched_at=ep_watched_at)
			# If pagination was disabled or a metadata-dependent sort is active, enrich any cold items before sorting.
			if self.list and not self._can_lazy_enrich_progress():
				cold_all = [i for i in self.list if isinstance(i, dict) and i.get('_meta_enriched') is False]
				if cold_all:
					enriched_all, dropped_all = self._enrich_progress_subset(cold_all)
					self.list, _ = self._merge_enriched_items(self.list, enriched_all, dropped_items=dropped_all)
					self._persist_enriched_progress_items(enriched_all, dropped_items=dropped_all)
			is_widget = 'plugin' not in control.infoLabel('Container.PluginName')
			hide_widget_watched = is_widget and getSetting('enable.umbrellahidewatched') == 'true' and str(xbmc.getInfoLabel("Window.Property(xmlfile)")) != 'Custom_1114_Search.xml'
			self.list, indicators_cache = self._prepare_progress_items(self.list, hide_widget_watched=hide_widget_watched)
			next = ''
			paginated_ids = None
			total_pages = 0
			limit = self._progress_page_limit()
			if getSetting('services.paginate.lists') == 'true' and self.list:
				paginated_ids = [self.list[x:x + limit] for x in range(0, len(self.list), limit)]
				total_pages = len(paginated_ids)
				self.list = paginated_ids[index] if index < total_pages else []
				try:
					if index + 1 >= total_pages: raise Exception()
					next_page = index + 2
					next = 'plugin://plugin.video.umbrella/?action=shows_progress&url=%s&page=%s&folderName=%s' % (
						quote_plus('progresstv?limit=%s&page=%s' % (limit, next_page)),
						str(next_page), quote_plus(folderName))
				except: pass
			# On-demand enrichment if user jumped ahead to a cold page before background prefetch ran.
			if self.list:
				cold_on_page = [i for i in self.list if isinstance(i, dict) and i.get('_meta_enriched') is False]
				if cold_on_page:
					enriched_page, dropped_page = self._enrich_progress_subset(cold_on_page)
					self.list, _ = self._merge_enriched_items(self.list, enriched_page, dropped_items=dropped_page)
					self._persist_enriched_progress_items(enriched_page, dropped_items=dropped_page)
			# Sliding 3-page lookahead: Page 1..3 are preloaded; advancing to Page 2 prefetches Page 4, etc.
			if paginated_ids and total_pages > 1:
				for lookahead_idx in (index + 1, index + 2):
					if lookahead_idx < total_pages and any(
						isinstance(i, dict) and i.get('_meta_enriched') is False for i in paginated_ids[lookahead_idx]
					):
						self._schedule_trakt_progress_prefetch(lookahead_idx, limit)
						break
			for i in range(len(self.list)): self.list[i]['next'] = next
			hasNext = bool(next)
			self.tvshowDirectory(self.list, next=hasNext, isProgress=True, folderName=folderName, indicators_cache=indicators_cache)
			return self.list
		except:
			
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32326, message=33049)

	def trakt_tvshow_progress(self, trakt_user='', watched_progress=False):
		self.list = []
		try:
			# limit=100 matches Trakt's page cap for extended=progress, so trakt_list() can
			# tell a full page from the last one and offer the next page.
			historyurl = 'https://api.trakt.tv/users/me/watched/shows?extended=progress&limit=100&page=1'
			self.list = self.trakt_list(historyurl, trakt_user or self.trakt_user, '')
			next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			if not watched_progress:
				self.list = [i for i in self.list if i.get('has_next_episode', True)]
			preload_count = self._progress_page_limit() * self._PROGRESS_PRELOAD_PAGES
			cold = []
			if self.list and self._can_lazy_enrich_progress() and len(self.list) > preload_count:
				self.sort(type='progress')
				hot = self.list[:preload_count]
				cold = self.list[preload_count:]
				for item in cold:
					if isinstance(item, dict):
						item['_meta_enriched'] = False
				self.list = hot
			self.worker()
			hot = self.list or []
			for item in hot:
				if isinstance(item, dict):
					item['_meta_enriched'] = True
			try:
				prior_week = int(re.sub(r'[^0-9]', '', (self.date_time - timedelta(days=7)).strftime('%Y-%m-%d')))
				top_items = [i for i in hot if i.get('premiered') and (int(re.sub(r'[^0-9]', '', str(i['premiered']))) >= prior_week)]
				hot = top_items + [i for i in hot if i not in top_items]
			except:
				log_utils.error()
			self.list = hot + cold
			#if create_directory: self.tvshowDirectory(self.list)
		except:
			
			log_utils.error()
		return self.list

	def simkl_progress(self, url, folderName=''):
		self.list = []
		try:
			try:
				q = dict(parse_qsl(urlsplit(url).query)) if url and '?' in url else {}
				index = int(q.get('page', 1)) - 1
			except:
				index = 0
			cache.get(self.simkl_tvshow_progress, 0, folderName)
			self.sort(type='progress')
			if self.list is None: self.list = []
			next_url = ''
			hasNext = False
			if getSetting('services.paginate.lists') == 'true' and self.list:
				paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
				total_pages = len(paginated_ids)
				self.list = paginated_ids[index] if index < total_pages else []
				try:
					if index + 1 >= total_pages: raise Exception()
					next_page = index + 2
					next_url = 'plugin://plugin.video.umbrella/?action=simkl_shows_progress&url=%s&folderName=%s' % (
						quote_plus('simklshowsprogress?limit=%s&page=%s' % (self.page_limit, next_page)), quote_plus(folderName))
					hasNext = True
				except: pass
			for i in range(len(self.list)): self.list[i]['next'] = next_url
			self.tvshowDirectory(self.list, next=hasNext, isProgress=True, folderName=folderName)
			return self.list
		except:

			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32326, message=33049)
    
	def simkl_tvshow_progress(self, create_directory=True, folderName=''):
		# Simkl treats anime as a separate content bucket from "shows" (see
		# simkl_anime_list()'s dedicated anime discover endpoints) — querying only
		# /sync/all-items/shows/watching silently excluded every in-progress anime title.
		self.list = []
		try:
			shows = self.simkl_list('https://api.simkl.com/sync/all-items/shows/watching', folderName) or []
			anime = self.simkl_list('https://api.simkl.com/sync/all-items/anime/watching', folderName) or []
			self.list = shows + anime
			next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			try:
				from resources.lib.database import simklsync as _simklsync
				dropped = _simklsync.fetch_dropped('shows_dropped')
				if dropped:
					dropped_tmdb = {str(i['tmdb']) for i in dropped if i.get('tmdb')}
					dropped_imdb = {str(i['imdb']) for i in dropped if i.get('imdb')}
					self.list = [i for i in self.list if not (
						(i.get('tmdb') and str(i['tmdb']) in dropped_tmdb) or
						(i.get('imdb') and str(i['imdb']) in dropped_imdb)
					)]
			except: pass
			#if create_directory: self.tvshowDirectory(self.list)
		except:

			log_utils.error()
		return self.list

	def mdblist_progress(self, url, folderName=''):
		self.list = []
		try:
			try:
				if '?' not in url:
					url = 'mdbprogress?limit=%s&page=1' % self.page_limit
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				q = {'limit': self.page_limit, 'page': '1'}
				index = 0
			cache.get(self.mdblist_tvshow_progress, 0, folderName)
			self.sort(type='progress')
			if self.list is None: self.list = []
			next = ''
			if getSetting('services.paginate.lists') == 'true' and self.list:
				paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
				total_pages = len(paginated_ids)
				self.list = paginated_ids[index] if index < total_pages else []
				try:
					if index + 1 >= total_pages: raise Exception()
					next_page = index + 2
					next = 'plugin://plugin.video.umbrella/?action=mdblist_shows_progress&url=%s&page=%s&folderName=%s' % (
						quote_plus('mdbprogress?limit=%s&page=%s' % (self.page_limit, next_page)),
						str(next_page), quote_plus(folderName))
				except: pass
			for i in range(len(self.list)): self.list[i]['next'] = next
			hasNext = bool(next)
			self.tvshowDirectory(self.list, next=hasNext, isProgress=True, folderName=folderName)
			return self.list
		except:
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32326, message=33049)

	def mdblist_tvshow_progress(self, create_directory=True, folderName=''):
		# Local reconstruction from the synced watched-episode set, mirroring
		# floppy_tvshow_progress()/scrob_tvshow_progress() above — NOT mdblist.get_up_next()
		# (MDBList's own live /upnext endpoint), which is documented as unreliable for
		# out-of-order watching (see mdblist.py get_calendar()'s comment) and was already
		# swapped out for this same local reconstruction on the episode-level progress list
		# (mdblist_progress_list() in episodes.py) — the show-level list never got that fix,
		# which is why its ordering/inclusion diverged from Trakt/Scrob/Floppy.
		self.list = []
		try:
			from resources.lib.database import mdbsync as _mdbsync
			indicators = mdblist.syncTVShows()
			if not indicators: return self.list
			last_watched_by_imdb = {r[0]: r[3] for r in _mdbsync.get_watched_shows() if r[0]}
			for (ids, watched_count, ep_ranges) in indicators:
				try:
					imdb, tmdb, tvdb = ids.get('imdb', ''), ids.get('tmdb', ''), ids.get('tvdb', '')
					if not imdb and not tvdb: continue
					# Keep the non-special watched count with the lightweight local row.
					# worker() fetches show metadata once; its aired total is then enough
					# to remove completed shows without a duplicate syncSeasons/TMDb pass.
					watched_aired = sum(
						(end - start + 1)
						for season, ranges in (ep_ranges or {}).items() if int(season) > 0
						for start, end in ranges
					)
					values = {}
					values['next'] = ''
					values['progress'] = ''
					values['imdb'] = imdb
					values['tmdb'] = tmdb
					values['tvdb'] = tvdb
					values['lastplayed'] = last_watched_by_imdb.get(imdb, '')
					values['mediatype'] = 'tvshows'
					values['has_next_episode'] = True
					values['_mdb_watched_aired'] = watched_aired
					self.list.append(values)
				except: log_utils.error()
			self.worker()
			if self.list is None: self.list = []
			self.list = [i for i in self.list if not (
				int(i.get('total_aired_episodes') or 0) > 0
				and int(i.get('_mdb_watched_aired') or 0) >= int(i.get('total_aired_episodes') or 0)
			)]
			for i in self.list: i.pop('_mdb_watched_aired', None)
			try:
				dropped = _mdbsync.fetch_dropped('shows_dropped')
				if dropped:
					dropped_tmdb = {str(i['tmdb']) for i in dropped if i.get('tmdb')}
					self.list = [i for i in self.list if not (i.get('tmdb') and str(i['tmdb']) in dropped_tmdb)]
			except: pass
		except:
			log_utils.error()
		return self.list

	def local_progress(self, url, folderName=''):
		self.list = []
		try:
			cache.get(self.local_tvshow_progress, 0, folderName)
			self.sort(type='progress')
			if self.list is None: self.list = []
			self.tvshowDirectory(self.list, next=False, isProgress=True, folderName=folderName)
			return self.list
		except:
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32326, message=33049)

	def local_tvshow_progress(self, create_directory=True, folderName=''):
		self.list = []
		try:
			from resources.lib.database import watchedcache as wc
			show_ids = wc.get_in_progress_show_imdb_ids()
			if not show_ids: return self.list
			for imdb_id, last_played in show_ids:
				try:
					values = {}
					values['next'] = ''
					values['progress'] = ''
					values['imdb'] = imdb_id
					values['tmdb'] = ''
					values['tvdb'] = ''
					values['mediatype'] = 'tvshows'
					values['has_next_episode'] = True
					try:
						import datetime as _dt
						ts = int(last_played)
						dt = _dt.datetime.utcfromtimestamp(ts)
						values['lastplayed'] = dt.strftime('%Y-%m-%dT%H:%M:%S.000Z')
					except: values['lastplayed'] = ''
					# Skip shows that are fully watched
					watched_count = wc.get_watched_count_for_show(imdb_id)
					try:
						tmdb_result = cache.get(tmdb_indexer().IdLookup, 96, imdb_id, '')
						tmdb_id = str(tmdb_result.get('id')) if tmdb_result else ''
						if tmdb_id:
							values['tmdb'] = tmdb_id
							seasons_meta = cache.get(tmdb_indexer().get_showSeasons_meta, 96, tmdb_id)
							total = sum(s.get('episode_count', 0) for s in (seasons_meta or {}).get('seasons', []) if s.get('season_number', 0) > 0)
							if total and watched_count >= total: continue
					except: pass
					self.list.append(values)
				except: log_utils.error()
			self.worker()
			if self.list is None: self.list = []
		except:
			log_utils.error()
		return self.list

	def custom_progress(self, url, folderName=''):
		# Paginated the same way Trakt's/MDBList's Show Progress lists are — this was
		# unconditionally rendering every in-progress show on one screen (next=False),
		# unlike every other provider's progress list.
		self.list = []
		try:
			try:
				if '?' not in url:
					url = 'customshowsprogress?limit=%s&page=1' % self.page_limit
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				q = {'limit': self.page_limit, 'page': '1'}
				index = 0
			# Building this list costs a Custom progress request and TMDb metadata per show,
			# over a minute on low-power devices. Reuse it until the watched history or
			# dropped shows change, or the cache window passes (same rule as episodes).
			snapshot = cache.get(self.custom_tvshow_progress_snapshot, customtraktsync.PROGRESS_CACHE_HOURS)
			if (not isinstance(snapshot, dict) or snapshot.get('format') != CUSTOM_PROGRESS_SNAPSHOT_FORMAT
					or snapshot.get('revision') != customtraktsync.progress_revision()):
				snapshot = cache.get(self.custom_tvshow_progress_snapshot, 0)
			self.list = list((snapshot or {}).get('items') or [])
			self.sort(type='progress')
			# Like Progress Episodes: a show whose next season premiered this week goes on top.
			prior_week = (self.date_time - timedelta(days=7)).strftime('%Y-%m-%d')
			today = self.date_time.strftime('%Y-%m-%d')
			new_seasons = [i for i in self.list if prior_week <= str(i.get('new_season_premiered') or '') <= today]
			self.list = new_seasons + [i for i in self.list if i not in new_seasons]
			if self.list is None: self.list = []
			next = ''
			if getSetting('services.paginate.lists') == 'true' and self.list:
				paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
				total_pages = len(paginated_ids)
				self.list = paginated_ids[index] if index < total_pages else []
				try:
					if index + 1 >= total_pages: raise Exception()
					next_page = index + 2
					next = 'plugin://plugin.video.umbrella/?action=custom_shows_progress&url=%s&page=%s&folderName=%s' % (
						quote_plus('customshowsprogress?limit=%s&page=%s' % (self.page_limit, next_page)),
						str(next_page), quote_plus(folderName))
				except: pass
			for i in range(len(self.list)): self.list[i]['next'] = next
			hasNext = bool(next)
			self.tvshowDirectory(self.list, next=hasNext, isProgress=True, folderName=folderName)
			return self.list
		except:
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32326, message=33049)

	def custom_tvshow_progress_snapshot(self):
		revision = customtraktsync.progress_revision()
		return {'format': CUSTOM_PROGRESS_SNAPSHOT_FORMAT, 'revision': revision, 'items': self.custom_tvshow_progress() or []}

	def custom_tvshow_progress(self, create_directory=True, folderName=''):
		# "In progress" shows for Custom: start from the locally-known watched-show
		# list, then ask GET /shows/{imdb}/progress/watched (confirmed to match real
		# Trakt's shape) per show for the authoritative aired/completed counts —
		# more accurate than comparing against TMDb's raw episode_count, which can
		# include not-yet-aired episodes and misclassify caught-up shows as "in progress".
		self.list = []
		try:
			indicators = customtrakt.syncTVShows()
			if not indicators: return self.list
			from resources.lib.modules.progress_identity import group_watched_shows
			try: watched_shows = customtraktsync.get_watched_shows() or []
			except: watched_shows = []
			# Reconcile partial IDs just as episode progress does, keeping split
			# catalog stories separate when they share an IMDb ID.
			show_ids = [(ids.get('imdb', ''), ids.get('tmdb', ''), ids.get('tvdb', ''), 1, 1)
				for ids, _, _ in indicators]
			progress_shows = group_watched_shows(show_ids, watched_shows)
			last_watched = {tuple(show[field] for field in ('imdb', 'tmdb', 'tvdb')): show.get('lastplayed', '')
				for show in progress_shows}
			last_watched_by_tmdb = {show['tmdb']: show.get('lastplayed', '')
				for show in progress_shows if show['tmdb']}

			from resources.lib.modules.episode_mapping import supported

			def check_show(ids, ep_ranges):
				try:
					imdb, tmdb, tvdb = ids.get('imdb', ''), ids.get('tmdb', ''), ids.get('tvdb', '')
					# Shared IMDb IDs cannot identify an individual split-catalog story.
					progress = customtrakt.getShowProgress(imdb) if imdb and not supported(tmdb) else None
					if progress:
						aired, completed = int(progress.get('aired', 0)), int(progress.get('completed', 0))
						if aired and completed >= aired: return  # fully watched, not "in progress"
					if not tmdb:
						try:
							tmdb_result = cache.get(tmdb_indexer().IdLookup, 96, imdb, tvdb)
							tmdb = str(tmdb_result.get('id', '')) if tmdb_result else ''
						except: tmdb = ''
					if not tmdb: return
					if not progress:
						# no server-side progress data for this show yet — fall back to
						# comparing local watched count against TMDb's total episode count
						watched_count = sum(e - s + 1 for season, ranges in ep_ranges.items() if int(season) > 0 for s, e in ranges)
						showSeasons = cache.get(tmdb_indexer().get_showSeasons_meta, 96, tmdb)
						total = sum(s.get('episode_count', 0) for s in (showSeasons or {}).get('seasons', []) if s.get('season_number', 0) > 0)
						if total and watched_count >= total: return
					values = {}
					values['next'] = ''
					values['progress'] = ''
					values['imdb'] = imdb
					values['tmdb'] = tmdb
					values['tvdb'] = tvdb
					values['lastplayed'] = last_watched_by_tmdb.get(str(tmdb),
						last_watched.get((imdb, ids.get('tmdb', ''), tvdb), ''))
					values['mediatype'] = 'tvshows'
					values['has_next_episode'] = True
					if progress:
						values['new_season_premiered'] = _new_season_premiere(progress, cache.get(tmdb_indexer().get_showSeasons_meta, 96, tmdb))
					self.list.append(values)
				except: log_utils.error()

			threads = [Thread(target=check_show, args=(ids, ep_ranges)) for (ids, watched_count, ep_ranges) in indicators]
			# Throttled: each thread makes a blocking GET /shows/{imdb}/progress/watched
			# call — starting all of them at once can overwhelm a single-worker Custom
			# server and stall the whole directory listing until Kodi kills the script.
			_unlimited = getSetting('dev.batch.unlimited') == 'true'
			_bs = max(int(getSetting('dev.batch.size') or '10'), 1)
			_chunk = max(len(threads), 1) if _unlimited else _bs
			for i in range(0, len(threads), _chunk):
				if control.monitor.abortRequested(): break
				batch = threads[i:i + _chunk]
				[t.start() for t in batch]
				[t.join() for t in batch]
			self.worker()
			if self.list is None: self.list = []
			try:
				dropped = customtraktsync.fetch_dropped('shows_dropped')
				if dropped:
					dropped_tmdb = {str(i['tmdb']) for i in dropped if i.get('tmdb')}
					dropped_imdb = {str(i['imdb']) for i in dropped if i.get('imdb')}
					self.list = [i for i in self.list if not (
						(i.get('tmdb') and str(i['tmdb']) in dropped_tmdb) or
						(i.get('imdb') and str(i['imdb']) in dropped_imdb)
					)]
			except: pass
		except:
			log_utils.error()
		return self.list

	def floppy_progress(self, url, folderName=''):
		# Paginated the same way Trakt's/MDBList's Show Progress lists are (and the same
		# way floppyList() already paginates Floppy's other lists) — this was
		# unconditionally rendering every in-progress show on one screen (next=False).
		self.list = []
		try:
			try:
				if '?' not in url:
					url = 'floppyshowsprogress?limit=%s&page=1' % self.page_limit
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				q = {'limit': self.page_limit, 'page': '1'}
				index = 0
			cache.get(self.floppy_tvshow_progress, 0, folderName)
			self.sort(type='progress')
			if self.list is None: self.list = []
			next = ''
			if getSetting('services.paginate.lists') == 'true' and self.list:
				paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
				total_pages = len(paginated_ids)
				self.list = paginated_ids[index] if index < total_pages else []
				try:
					if index + 1 >= total_pages: raise Exception()
					next_page = index + 2
					next = 'plugin://plugin.video.umbrella/?action=floppy_shows_progress&url=%s&page=%s&folderName=%s' % (
						quote_plus('floppyshowsprogress?limit=%s&page=%s' % (self.page_limit, next_page)),
						str(next_page), quote_plus(folderName))
				except: pass
			for i in range(len(self.list)): self.list[i]['next'] = next
			hasNext = bool(next)
			self.tvshowDirectory(self.list, next=hasNext, isProgress=True, folderName=folderName)
			return self.list
		except:
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32326, message=33049)

	def floppy_tvshow_progress(self, create_directory=True, folderName=''):
		# "In progress" shows for Floppy: start from the locally-known watched-episode
		# list, then ask floppy.getShowProgress() per show — locally computed from TMDb
		# season metadata capped at last_episode_to_air (see floppy.py), so an unaired
		# season can't misclassify a caught-up show as "in progress" — mirroring
		# custom_tvshow_progress()'s shape and inclusion logic above.
		self.list = []
		try:
			indicators = floppy.syncTVShows()
			if not indicators: return self.list
			# sort(type='progress') sorts by 'lastplayed' — without setting it here every
			# item ties at blank/epoch and the list falls back to arbitrary query order,
			# not a real chronological sort. get_watched_shows() gives the real per-show
			# MAX(last_watched_at) to key off, same as customtrakt's equivalent list.
			last_watched_by_tmdb = {str(r[1]): r[3] for r in floppysync.get_watched_shows() if r[1]}
			for (ids, watched_count, ep_ranges) in indicators:
				try:
					imdb, tmdb, tvdb = ids.get('imdb', ''), ids.get('tmdb', ''), ids.get('tvdb', '')
					if not tmdb: continue
					progress = floppy.getShowProgress(tmdb)
					if progress and len(progress) > 1:
						counts = progress[1] or {}
						total = sum(v.get('total', 0) for v in counts.values())
						watched = sum(v.get('watched', 0) for v in counts.values())
						if total and watched >= total: continue  # fully watched, not "in progress"
					values = {}
					values['next'] = ''
					values['progress'] = ''
					values['imdb'] = imdb
					values['tmdb'] = tmdb
					values['tvdb'] = tvdb
					values['lastplayed'] = last_watched_by_tmdb.get(str(tmdb), '')
					values['mediatype'] = 'tvshows'
					values['has_next_episode'] = True
					self.list.append(values)
				except: log_utils.error()
			self.worker()
			if self.list is None: self.list = []
			try:
				dropped = floppysync.fetch_status_list('shows_dropped')
				if dropped:
					dropped_tmdb = {str(i['tmdb']) for i in dropped if i.get('tmdb')}
					self.list = [i for i in self.list if not (i.get('tmdb') and str(i['tmdb']) in dropped_tmdb)]
			except: pass
		except:
			log_utils.error()
		return self.list

	def floppyWatchlistManager(self):
		try:
			control.busy()
			self.list = floppysync.fetch_status_list('shows_plantowatch')
			for item in self.list: item['trakt'] = item.get('tmdb', '')
			self.worker()
			self.sort(type='shows.watchlist')
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				for tmdb in selected_items: floppy.remove_from_watchlist(tmdb=tmdb, media_type='tv')
				floppy.sync_watch_list(forced=True)
				control.trigger_widget_refresh()
		except:
			log_utils.error()
			control.hide()

	def floppyCollectionManager(self):
		try:
			control.busy()
			self.list = floppy.get_collection_entries('tv')
			self.worker()
			self.sort()
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				for entry_id in selected_items: floppy.remove_from_collection(entry_id)
				floppy.sync_collection(forced=True)
				control.trigger_widget_refresh()
		except:
			log_utils.error()
			control.hide()

	def floppyDroppedManager(self):
		try:
			control.busy()
			self.list = floppysync.fetch_status_list('shows_dropped')
			for item in self.list: item['trakt'] = item.get('tmdb', '')
			self.worker()
			self.sort()
			control.hide()
			from resources.lib.windows.traktbasic_manager import TraktBasicManagerXML
			window = TraktBasicManagerXML('traktbasic_manager.xml', control.addonPath(control.addonId()), results=self.list)
			selected_items = window.run()
			del window
			if selected_items:
				for tmdb in selected_items: floppy.set_status(tmdb=tmdb, media_type='tv', status=floppy.STATUS_PLANNING)
				floppy.sync_watch_list(forced=True)
				control.trigger_widget_refresh()
		except:
			log_utils.error()
			control.hide()

	def scrob_progress(self, url, folderName=''):
		# Same paginated shape as floppy_progress() — but the underlying fetch is
		# thinner: Scrob's GET /history/continue-watching is server-computed, so
		# there's no per-show TMDb-metadata loop needed like Floppy's local
		# reconstruction, just a straight fetch + dedupe by show.
		self.list = []
		try:
			try:
				if '?' not in url:
					url = 'scrobshowsprogress?limit=%s&page=1' % self.page_limit
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				q = {'limit': self.page_limit, 'page': '1'}
				index = 0
			cache.get(self.scrob_tvshow_progress, 0, folderName)
			self.sort(type='progress')
			if self.list is None: self.list = []
			next = ''
			if getSetting('services.paginate.lists') == 'true' and self.list:
				paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
				total_pages = len(paginated_ids)
				self.list = paginated_ids[index] if index < total_pages else []
				try:
					if index + 1 >= total_pages: raise Exception()
					next_page = index + 2
					next = 'plugin://plugin.video.umbrella/?action=scrob_shows_progress&url=%s&page=%s&folderName=%s' % (
						quote_plus('scrobshowsprogress?limit=%s&page=%s' % (self.page_limit, next_page)),
						str(next_page), quote_plus(folderName))
				except: pass
			for i in range(len(self.list)): self.list[i]['next'] = next
			hasNext = bool(next)
			self.tvshowDirectory(self.list, next=hasNext, isProgress=True, folderName=folderName)
			return self.list
		except:
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32326, message=33049)

	def punchplay_progress(self, url, folderName=''):
		self.list = []
		try:
			try:
				if '?' not in url:
					url = 'punchplayshowsprogress?limit=%s&page=1' % self.page_limit
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				q = {'limit': self.page_limit, 'page': '1'}
				index = 0
			cache.get(self.punchplay_tvshow_progress, 0, folderName)
			self.sort(type='progress')
			if self.list is None: self.list = []
			next = ''
			if getSetting('services.paginate.lists') == 'true' and self.list:
				paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
				total_pages = len(paginated_ids)
				self.list = paginated_ids[index] if index < total_pages else []
				try:
					if index + 1 >= total_pages: raise Exception()
					next_page = index + 2
					next = 'plugin://plugin.video.umbrella/?action=punchplay_shows_progress&url=%s&page=%s&folderName=%s' % (
						quote_plus('punchplayshowsprogress?limit=%s&page=%s' % (self.page_limit, next_page)),
						str(next_page), quote_plus(folderName))
				except: pass
			for i in range(len(self.list)): self.list[i]['next'] = next
			hasNext = bool(next)
			self.tvshowDirectory(self.list, next=hasNext, isProgress=True, folderName=folderName)
			return self.list
		except:
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32326, message=33049)

	def scrob_tvshow_progress(self, create_directory=True, folderName=''):
		# Next Up is authoritative for aired progress, including remote activity
		# and rewatches that may not be represented in the local history cache.
		self.list = []
		try:
			seen = set()
			for item in scrob.get_next_up() or []:
				show = item.get('show') or item.get('series') or {}
				episode = item.get('next_episode') or item.get('episode') or item.get('media') or item
				tmdb = str(show.get('tmdb_id') or show.get('tmdb') or episode.get('show_tmdb_id') or item.get('show_tmdb_id') or '')
				if not tmdb or tmdb in seen: continue
				seen.add(tmdb)
				self.list.append({'imdb': show.get('imdb_id') or show.get('imdb') or '',
					'tmdb': tmdb, 'tvdb': str(show.get('tvdb_id') or show.get('tvdb') or episode.get('show_tvdb_id') or ''),
					'title': show.get('title') or episode.get('show_title') or '', 'year': '',
					'lastplayed': item.get('last_watched_at') or item.get('updated_at') or '',
					'next': '', 'progress': '', 'mediatype': 'tvshows', 'has_next_episode': True})
			self.worker()
			if self.list is None: self.list = []
		except:
			log_utils.error()
		return self.list

	def punchplay_tvshow_progress(self, create_directory=True, folderName=''):
		self.list = []
		try:
			indicators = punchplay.syncTVShows()
			if not indicators: return self.list
			last_watched_by_tmdb = {str(r[1]): r[3] for r in punchplaysync.get_watched_shows() if r[1]}

			def check_show(ids):
				try:
					imdb, tmdb, tvdb = ids.get('imdb', ''), ids.get('tmdb', ''), ids.get('tvdb', '')
					if not tmdb: return
					progress = punchplay.getShowProgress(tmdb)
					if progress and len(progress) > 1:
						counts = progress[1] or {}
						total = sum(v.get('total', 0) for v in counts.values())
						watched = sum(v.get('watched', 0) for v in counts.values())
						if total and watched >= total: return  # fully watched, not "in progress"
					values = {}
					values['next'] = ''
					values['progress'] = ''
					values['imdb'] = imdb
					values['tmdb'] = tmdb
					values['tvdb'] = tvdb
					values['lastplayed'] = last_watched_by_tmdb.get(str(tmdb), '')
					values['mediatype'] = 'tvshows'
					values['has_next_episode'] = True
					self.list.append(values)
				except: log_utils.error()

			threads = [Thread(target=check_show, args=(ids,)) for (ids, watched_count, ep_ranges) in indicators]
			_unlimited = getSetting('dev.batch.unlimited') == 'true'
			_bs = max(int(getSetting('dev.batch.size') or '10'), 1)
			_chunk = max(len(threads), 1) if _unlimited else _bs
			for i in range(0, len(threads), _chunk):
				if control.monitor.abortRequested(): break
				batch = threads[i:i + _chunk]
				[t.start() for t in batch]
				[t.join() for t in batch]
			self.worker()
			if self.list is None: self.list = []
		except:
			log_utils.error()
		return self.list

	def scrob_user_lists(self, create_directory=True, folderName=''):
		self.list = []
		try:
			lists = scrobsync.fetch_user_lists('series')
			for lst in lists:
				try:
					list_id = lst.get('id')
					if list_id is None: continue
					name = lst.get('name', '')
					count = lst.get('item_count', 0)
					values = {
						'name': '%s (%s)' % (name, count),
						'action': 'scrob_list_shows&list_id=%s' % list_id,
						'context': 'scrob://lists/%s' % list_id,
						'image': 'scrob.png', 'icon': 'scrob.png', 'url': '',
					}
					self.list.append(values)
				except: log_utils.error()
			if create_directory: self.addDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()

	def punchplay_user_lists(self, create_directory=True, folderName=''):
		self.list = []
		try:
			lists = punchplaysync.fetch_user_lists('series')
			for lst in lists:
				try:
					list_id = lst.get('id')
					if list_id is None: continue
					name = lst.get('name', '')
					count = lst.get('item_count', 0)
					values = {
						'name': '%s (%s)' % (name, count),
						'action': 'punchplay_list_shows&list_id=%s' % list_id,
						'context': 'punchplay://lists/%s' % list_id,
						'image': 'punchplay.png', 'icon': 'punchplay.png', 'url': '',
					}
					self.list.append(values)
				except: log_utils.error()
			if create_directory: self.addDirectory(self.list, folderName=folderName)
			return self.list
		except:
			log_utils.error()

	def scrob_list_shows(self, list_id, url=None, create_directory=True, folderName=''):
		# Local-cache read + client-side pagination, same shape as floppyList() — Scrob's
		# GET /lists/{id} has no server-side paging, so this slices scrobsync's locally
		# cached copy of the list rather than re-fetching the whole thing from the API.
		self.list = []
		try:
			url = url or ('scroblistshows?list_id=%s&limit=%s&page=1' % (list_id, self.page_limit))
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				index = 0
			items = scrobsync.fetch_list_items(list_id, 'series')
			for i in items:
				try:
					values = {}
					values['tmdb'] = i.get('tmdb', '')
					values['imdb'] = ''
					values['tvdb'] = ''
					values['tvshowtitle'] = i.get('title', '')
					values['title'] = values['tvshowtitle']
					values['year'] = i.get('year', '')
					values['mediatype'] = 'tvshows'
					self.list.append(values)
				except: log_utils.error()
			useNext = True
			if create_directory:
				self.sort()
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) <= int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					self.list = paginated_ids[index]
				else:
					useNext = False
			try:
				if useNext == False: raise Exception()
				next_page = index + 2
				next = 'plugin://plugin.video.umbrella/?action=scrob_list_shows&list_id=%s&url=%s&folderName=%s' % (
					list_id, quote_plus('scroblistshows?list_id=%s&limit=%s&page=%s' % (list_id, self.page_limit, next_page)), quote_plus(folderName))
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			if self.list is None: self.list = []
			self.worker()
			if create_directory: self.tvshowDirectory(self.list, next=bool(next), folderName=folderName)
			return self.list
		except:
			log_utils.error()

	def punchplay_list_shows(self, list_id, url=None, create_directory=True, folderName=''):
		self.list = []
		try:
			url = url or ('punchplaylistshows?list_id=%s&limit=%s&page=1' % (list_id, self.page_limit))
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				index = 0
			items = punchplaysync.fetch_list_items(list_id, 'series')
			for i in items:
				try:
					values = {}
					values['tmdb'] = i.get('tmdb', '')
					values['imdb'] = ''
					values['tvdb'] = ''
					values['tvshowtitle'] = i.get('title', '')
					values['title'] = values['tvshowtitle']
					values['year'] = i.get('year', '')
					values['mediatype'] = 'tvshows'
					self.list.append(values)
				except: log_utils.error()
			useNext = True
			if create_directory:
				self.sort()
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) <= int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					if index >= len(paginated_ids) - 1: useNext = False
					self.list = paginated_ids[index] if 0 <= index < len(paginated_ids) else []
				else:
					useNext = False
			try:
				if useNext == False: raise Exception()
				next_page = index + 2
				next = 'plugin://plugin.video.umbrella/?action=punchplay_list_shows&list_id=%s&url=%s&folderName=%s' % (
					list_id, quote_plus('punchplaylistshows?list_id=%s&limit=%s&page=%s' % (list_id, self.page_limit, next_page)), quote_plus(folderName))
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			if self.list is None: self.list = []
			self.worker()
			if create_directory: self.tvshowDirectory(self.list, next=bool(next), folderName=folderName)
			return self.list
		except:
			log_utils.error()

	def punchplay_library(self, category, url=None, create_directory=True, folderName=''):
		self.list = []
		try:
			url = url or ('punchplaylistshows?category=%s&limit=%s&page=1' % (category, self.page_limit))
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q.get('page', 1)) - 1
			except:
				index = 0
			items = punchplay.get_library_items(category, 'show')
			for i in items:
				try:
					values = {}
					values['tmdb'] = i.get('tmdb', '')
					values['imdb'] = ''
					values['tvdb'] = ''
					values['tvshowtitle'] = i.get('title', '')
					values['title'] = values['tvshowtitle']
					values['year'] = i.get('year', '')
					values['mediatype'] = 'tvshows'
					self.list.append(values)
				except: log_utils.error()
			useNext = True
			if create_directory:
				self.sort()
				if getSetting('services.paginate.lists') == 'true' and self.list:
					if len(self.list) <= int(self.page_limit):
						useNext = False
					paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
					if index >= len(paginated_ids) - 1: useNext = False
					self.list = paginated_ids[index] if 0 <= index < len(paginated_ids) else []
				else:
					useNext = False
			try:
				if useNext == False: raise Exception()
				next_page = index + 2
				next = 'plugin://plugin.video.umbrella/?action=punchplay_shows_library&category=%s&url=%s&folderName=%s' % (
					category, quote_plus('punchplaylistshows?category=%s&limit=%s&page=%s' % (category, self.page_limit, next_page)), quote_plus(folderName))
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			if self.list is None: self.list = []
			self.worker()
			if create_directory: self.tvshowDirectory(self.list, next=bool(next), folderName=folderName)
			return self.list
		except:
			log_utils.error()

	def simkl_list(self, url, folderName):
		self.list = []
		if ',return' in url: url = url.split(',return')[0]
		items = simkl.getSimklAsJson(url)
		if not items: return
		try:
			q = dict(parse_qsl(urlsplit(url).query))
			if int(q['limit']) != len(items): raise Exception()
			q.update({'page': str(int(q['page']) + 1)})
			q = (urlencode(q)).replace('%2C', ',')
			next = url.replace('?' + urlparse(url).query, '') + '?' + q
			next = next + '&folderName=%s' % quote_plus(folderName)
		except: next = ''
		for item in items: # rating and votes via TMDb, or I must use `extended=full and it slows down
			try:
				values = {}
				values['next'] = next 
				values['progress'] = ''
				lastplayed = item.get('last_watched_at', '')
				if lastplayed:
					date_part, time_part = lastplayed.split("T")
					time_part = time_part[:-1]  # Remove 'Z' at the end
					lastplayedFixed = f"{date_part}T{time_part}.000Z"
				else:
					lastplayedFixed = ''
				#lastplayedFixed = datetime.strptime(lastplayed, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%dT%H:%M:%S.000Z")
				try: values['lastplayed'] = lastplayedFixed
				except: values['lastplayed'] = ''
				show = item.get('show') or item
				values['title'] = show.get('title')
				values['tvshowtitle'] = values['title']
				values['year'] = str(show.get('year')) if show.get('year') else ''
				ids = show.get('ids', {})
				values['imdb'] = str(ids.get('imdb', '')) if ids.get('imdb') else ''
				values['tmdb'] = str(ids.get('tmdb', '')) if ids.get('tmdb') else ''
				values['tvdb'] = str(ids.get('tvdb', '')) if ids.get('tvdb') else ''
				values['mediatype'] = 'tvshows'
				self.list.append(values)
			except:
				
				log_utils.error()
		return self.list

	def _run_trakt_watched_revalidate(self):
		"""Executed by service.py BackgroundRefreshWorker to revalidate Watched Shows off the plugin invoker."""
		if homeWindow.getProperty('umbrella.trakt_watched.bg_running') == 'true':
			return
		homeWindow.setProperty('umbrella.trakt_watched.bg_running', 'true')
		try:
			now = time.time()
			trakt_user = self.trakt_user
			last_cached = cache.timeout(self.trakt_tvshow_watched, trakt_user)
			ep_watched_at, _ = trakt.getBrowseProgressActivities()
			if ep_watched_at > last_cached + 15 or (now - last_cached) >= self._get_trakt_full_sync_interval():
				cache.get_coalesced(self.trakt_tvshow_watched, 0, trakt_user)
				after_ts = cache.timeout(self.trakt_tvshow_watched, trakt_user)
				if after_ts > last_cached and not control.condVisibility('Player.HasVideo'):
					folder_path = control.infoLabel('Container.FolderPath') or ''
					plugin_name = control.infoLabel('Container.PluginName') or ''
					if 'plugin.video.umbrella' in folder_path or 'plugin.video.umbrella' in plugin_name:
						# Inside Umbrella: only refresh the Watched list itself. Never fire UpdateLibrary mid-navigation.
						if 'action=shows_watched' in folder_path:
							control.safe_container_refresh()
					else:
						control.trigger_widget_refresh()
		except Exception:
			log_utils.error()
		finally:
			try: homeWindow.clearProperty('umbrella.trakt_watched.bg_running')
			except Exception: pass

	def _schedule_trakt_watched_revalidate(self):
		"""Queue Watched Shows revalidation for service.py (0 threads in plugin invoker)."""
		try:
			now = time.time()
			if homeWindow.getProperty('umbrella.trakt_watched.bg_running') == 'true':
				return
			try:
				last_chk = float(homeWindow.getProperty('umbrella.trakt_watched.bg_check_at') or 0)
			except (TypeError, ValueError):
				last_chk = 0.0
			if (now - last_chk) < 30.0:
				return
			homeWindow.setProperty('umbrella.trakt_watched.bg_check_at', str(now))
			from resources.lib.database import trakt_queue
			trakt_queue.enqueue_refresh('trakt_watched')
		except Exception:
			log_utils.error()

	def _prepare_watched_items(self, items):
		"""Sort and filter Watched Shows identically for display and background prefetch."""
		self.list = list(items) if items else []
		self.sort(type='watched')
		if self.list is None: self.list = []
		indicators_cache = {}
		if self.list:
			candidates = [
				i for i in self.list
				if not (
					i.get('has_next_episode')
					and int(i.get('trakt_aired_episodes') or 0) > int(i.get('trakt_watched_episodes') or 0)
				)
			]
			if candidates:
				indicators_cache = bulk_get_trakt_season_indicators(candidates)
			filtered = []
			for i in candidates:
				try:
					imdb_id, tvdb_id = str(i.get('imdb') or ''), str(i.get('tvdb') or '')
					cache_key = (imdb_id, tvdb_id)
					if cache_key in indicators_cache:
						indicators = indicators_cache[cache_key]
					else:
						indicators = getSeasonIndicators(imdb_id, tvdb_id, tmdb=i.get('tmdb', ''), has_next_episode=i.get('has_next_episode', False), tmdb_total_aired=i.get('total_aired_episodes'), allow_live_refresh=False)
						indicators_cache[cache_key] = indicators
					watched = (getTVShowOverlay(indicators[1] if indicators else None, imdb_id, tvdb_id) == '5') if indicators else False
					if watched and i.get('has_next_episode'):
						watched = False
						re_count = getShowCount(indicators[1], imdb_id, tvdb_id) if indicators else None
						trakt_aired = int(i.get('trakt_aired_episodes') or 0)
						trakt_watched = int(i.get('trakt_watched_episodes') or 0)
						cached_total = int(re_count.get('total', 0)) if re_count else 0
						if (re_count and int(re_count.get('unwatched', 0)) == 0
								and not (trakt_aired > trakt_watched) and not (trakt_aired > cached_total)):
							watched = True
					if watched:
						filtered.append(i)
				except: pass
			self.list = filtered
		return self.list, indicators_cache

	def _persist_enriched_watched_items(self, enriched_items, dropped_items=None):
		"""Merge newly enriched watched items into cache.db without changing the Trakt sync date."""
		if not enriched_items and not dropped_items:
			return False
		try:
			before_ts, existing = cache.cache_existing_with_date(self.trakt_tvshow_watched, self.trakt_user) # one SQLite open; date+value read atomically
			if not isinstance(existing, list) or not existing:
				return False
			items, changed = self._merge_enriched_items(
				existing, enriched_items, dropped_items=dropped_items, preserve_trakt_fields=True
			)
			if changed:
				key = cache._hash_function(self.trakt_tvshow_watched, (self.trakt_user,))
				return cache.cache_update_value(key, cache.encode_value(items), expected_date=before_ts)
			return False
		except Exception:
			log_utils.error()
			return False

	def _schedule_trakt_watched_prefetch(self, page_index, page_limit):
		"""Queue background metadata enrichment for an upcoming Watched Shows page."""
		try:
			prop = 'umbrella.trakt_watched.prefetch.%s.%d' % (self.trakt_user or 'default', int(page_index))
			now = time.time()
			try: last_try = float(homeWindow.getProperty(prop) or 0)
			except (TypeError, ValueError): last_try = 0.0
			if (now - last_try) < 30.0:
				return
			homeWindow.setProperty(prop, str(now))
			from resources.lib.database import trakt_queue
			trakt_queue.enqueue_refresh('trakt_watched_prefetch', {
				'page_index': int(page_index),
				'page_limit': int(page_limit),
				'trakt_user': self.trakt_user,
			})
		except Exception:
			log_utils.error()

	def _run_trakt_watched_prefetch(self, page_index, page_limit=None):
		"""Executed by service.py BackgroundRefreshWorker to warm metadata for an upcoming watched page."""
		try:
			page_index = int(page_index)
			if page_index < 0:
				return False
			limit = max(int(page_limit or self._progress_page_limit()), 1)
			existing = cache.cache_existing(self.trakt_tvshow_watched, self.trakt_user)
			if not isinstance(existing, list) or not existing:
				return False
			prepared, _ = self._prepare_watched_items(existing)
			start = page_index * limit
			if start >= len(prepared):
				return False
			page_slice = prepared[start:start + limit]
			cold = [i for i in page_slice if isinstance(i, dict) and i.get('_meta_enriched') is False]
			if not cold:
				return False
			enriched, _dropped = self._enrich_progress_subset(cold)
			# Leave dropped items as _meta_enriched: False so transient TMDb errors recover on next visit.
			return self._persist_enriched_watched_items(enriched, dropped_items=None)
		except Exception:
			log_utils.error()
			return False

	def tvshow_watched(self, url, folderName=''):
		self.list = []
		try:
			try:
				if '?' not in (url or ''):
					url = 'watchedtv?limit=%s&page=1' % self.page_limit
				q = dict(parse_qsl(urlsplit(url).query))
				index = max(int(q.get('page', 1)) - 1, 0)
			except:
				index = 0
			existing = cache.cache_existing(self.trakt_tvshow_watched, self.trakt_user)
			if isinstance(existing, list) and existing:
				self.list = list(existing)
				self._schedule_trakt_watched_revalidate()
			else:
				self.list = cache.get_coalesced(self.trakt_tvshow_watched, self.trakt_progress_hours, self.trakt_user) or []
			if self.list and not self._can_lazy_enrich_progress('watched'):
				cold_all = [i for i in self.list if isinstance(i, dict) and i.get('_meta_enriched') is False]
				if cold_all:
					enriched_all, dropped_all = self._enrich_progress_subset(cold_all)
					self.list, _ = self._merge_enriched_items(self.list, enriched_all, dropped_items=dropped_all)
					self._persist_enriched_watched_items(enriched_all, dropped_items=dropped_all)
			self.list, indicators_cache = self._prepare_watched_items(self.list)
			next = ''
			paginated_ids = None
			total_pages = 0
			limit = self._progress_page_limit()
			if getSetting('services.paginate.lists') == 'true' and self.list:
				paginated_ids = [self.list[x:x + limit] for x in range(0, len(self.list), limit)]
				total_pages = len(paginated_ids)
				self.list = paginated_ids[index] if 0 <= index < total_pages else []
				if index + 1 < total_pages:
					next_page = index + 2
					next = 'plugin://plugin.video.umbrella/?action=shows_watched&url=%s&page=%s&folderName=%s' % (
						quote_plus('watchedtv?limit=%s&page=%s' % (limit, next_page)),
						str(next_page), quote_plus(folderName))
			if self.list:
				cold_on_page = [i for i in self.list if isinstance(i, dict) and i.get('_meta_enriched') is False]
				if cold_on_page:
					enriched_page, dropped_page = self._enrich_progress_subset(cold_on_page)
					self.list, _ = self._merge_enriched_items(self.list, enriched_page, dropped_items=dropped_page)
					self._persist_enriched_watched_items(enriched_page, dropped_items=dropped_page)
			if paginated_ids and total_pages > 1:
				for lookahead_idx in (index + 1, index + 2):
					if lookahead_idx < total_pages and any(
						isinstance(i, dict) and i.get('_meta_enriched') is False for i in paginated_ids[lookahead_idx]
					):
						self._schedule_trakt_watched_prefetch(lookahead_idx, limit)
						break
			for i in range(len(self.list)): self.list[i]['next'] = next
			hasNext = bool(next)
			self.tvshowDirectory(self.list, next=hasNext, isProgress=False, isWatched=True, folderName=folderName, indicators_cache=indicators_cache)
			return self.list
		except:
			
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32326, message=33049)

	def trakt_tvshow_watched(self, trakt_user=''):
		self.list = []
		try:
			historyurl = 'https://api.trakt.tv/users/me/watched/shows?extended=progress&limit=100&page=1'
			self.list = self.trakt_list(historyurl, trakt_user or self.trakt_user, '')
			next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			preload_count = self._progress_page_limit() * self._PROGRESS_PRELOAD_PAGES
			cold = []
			if self.list and self._can_lazy_enrich_progress('watched') and len(self.list) > preload_count:
				self.sort(type='watched')
				hot = self.list[:preload_count]
				cold = self.list[preload_count:]
				for item in cold:
					if isinstance(item, dict):
						item['_meta_enriched'] = False
				self.list = hot
			self.worker()
			hot = self.list or []
			for item in hot:
				if isinstance(item, dict):
					item['_meta_enriched'] = True
			self.list = hot + cold
			if self.list is None: self.list = []
		except:

			log_utils.error()
		return self.list

	def mdblist_tvshow_watched(self, url, folderName=''):
		# Paginated the same way custom_tvshow_watched() is: watch history is already a
		# fully-local list (no live remote pagination possible), but without slicing before
		# worker() runs, a large history means running a metacache/TMDb lookup for every
		# single watched item on every load.
		self.list = []
		try:
			url = url or 'mdblistshowswatched'
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
				index = 0
			shows = mdblist.watchedShows()
			if not shows: return self.list
			for show in shows:
				try:
					ids = show.get('ids', {})
					values = {}
					values['imdb'] = str(ids.get('imdb', '')) if ids.get('imdb') else ''
					values['tmdb'] = str(ids.get('tmdb', '')) if ids.get('tmdb') else ''
					values['tvdb'] = str(ids.get('tvdb', '')) if ids.get('tvdb') else ''
					values['lastplayed'] = show.get('last_watched_at', '') or ''
					values['mediatype'] = 'tvshows'
					self.list.append(values)
				except: log_utils.error()
			useNext = True
			self.sort(type='watched')
			if getSetting('services.paginate.lists') == 'true' and self.list:
				if len(self.list) <= int(self.page_limit):
					useNext = False
				paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
				self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if len(self.list) < int(self.page_limit): raise Exception()
				q.update({'page': str(index + 2), 'limit': str(self.page_limit)})
				q = (urlencode(q)).replace('%2C', ',')
				continuation = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = 'plugin://plugin.video.umbrella/?action=mdblist_shows_watched&url=%s&folderName=%s' % (quote_plus(continuation), quote_plus(folderName))
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			self.tvshowDirectory(self.list, isProgress=False, isWatched=True, folderName=folderName)
			return self.list
		except:
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32326, message=33049)

	def custom_tvshow_watched(self, url, folderName=''):
		# Paginated the same way customWatchlist()/customCollection() are: watch history
		# is already a fully-local list (no live remote pagination possible), but without
		# slicing before worker() runs, a large history means running a metacache/TMDb
		# lookup for every single watched item on every load — the actual cause of "loads
		# several thousand items" being slow, not just the missing Next-page link.
		self.list = []
		try:
			url = url or 'customshowswatched'
			try:
				q = dict(parse_qsl(urlsplit(url).query))
				index = int(q['page']) - 1
			except:
				q = dict(parse_qsl(urlsplit(url).query))
				index = 0
			shows = customtrakt.watchedShows()
			if not shows: return self.list
			for show in shows:
				try:
					ids = show.get('ids', {})
					values = {}
					values['imdb'] = str(ids.get('imdb', '')) if ids.get('imdb') else ''
					values['tmdb'] = str(ids.get('tmdb', '')) if ids.get('tmdb') else ''
					values['tvdb'] = str(ids.get('tvdb', '')) if ids.get('tvdb') else ''
					values['lastplayed'] = show.get('last_watched_at', '') or ''
					values['mediatype'] = 'tvshows'
					self.list.append(values)
				except: log_utils.error()
			useNext = True
			self.sort(type='watched')
			if getSetting('services.paginate.lists') == 'true' and self.list:
				if len(self.list) <= int(self.page_limit):
					useNext = False
				paginated_ids = [self.list[x:x + int(self.page_limit)] for x in range(0, len(self.list), int(self.page_limit))]
				self.list = paginated_ids[index]
			try:
				if useNext == False: raise Exception()
				if len(self.list) < int(self.page_limit): raise Exception()
				q.update({'page': str(index + 2), 'limit': str(self.page_limit)})
				q = (urlencode(q)).replace('%2C', ',')
				continuation = url.replace('?' + urlparse(url).query, '') + '?' + q
				next = 'plugin://plugin.video.umbrella/?action=custom_shows_watched&url=%s&folderName=%s' % (quote_plus(continuation), quote_plus(folderName))
			except: next = ''
			for i in range(len(self.list)): self.list[i]['next'] = next
			self.worker()
			if self.list is None: self.list = []
			self.tvshowDirectory(self.list, isProgress=False, isWatched=True, folderName=folderName)
			return self.list
		except:
			log_utils.error()
			if not self.list:
				control.hide()
				if self.notifications and self.is_widget != True: control.notification(title=32326, message=33049)

	def worker(self):
		try:
			if not self.list: return
			self.meta = []
			total = len(self.list)
			for i in range(0, total): self.list[i].update({'metacache': False})
			self.list = metacache.fetch(self.list, self.lang, self.user)
			for r in range(0, total, 40):
				threads = []
				append = threads.append
				for i in range(r, r + 40):
					if i < total and not self.list[i].get('metacache'): append(Thread(target=self.super_info, args=(i,)))
				[i.start() for i in threads]
				[i.join() for i in threads]
			if self.meta: metacache.insert(self.meta)
			self.list = [i for i in self.list if i.get('tmdb')] # to rid missing tmdb_id's because season list can not load without
		except:
		
			log_utils.error()

	def super_info(self, i):
		try:
			if self.list[i]['metacache']: return
			# str() so cache keys match Seasons._get_cached_show_seasons() (cache md5 is type-sensitive: 1399 != '1399')
			imdb, tmdb, tvdb = str(self.list[i].get('imdb') or ''), str(self.list[i].get('tmdb') or ''), str(self.list[i].get('tvdb') or '')
			#
			#log_utils.log('TV Show Super Function: ids={imdb: %s, tmdb: %s, tvdb: %s} ' % (self.list[i].get('imdb', ''), self.list[i].get('tmdb', ''), self.list[i].get('tvdb', '')), __name__, log_utils.LOGDEBUG) # newlognov
#### -- Missing id's lookup -- ####
			trakt_ids = None
			if (not tmdb or not tvdb) and imdb: trakt_ids = trakt.IdLookup('imdb', imdb, 'show')
			elif (not tmdb or not imdb) and tvdb: trakt_ids = trakt.IdLookup('tvdb', tvdb, 'show')
			if trakt_ids:
				if not imdb: imdb = str(trakt_ids.get('imdb', '')) if trakt_ids.get('imdb') else ''
				if not tmdb: tmdb = str(trakt_ids.get('tmdb', '')) if trakt_ids.get('tmdb') else ''
				if not tvdb: tvdb = str(trakt_ids.get('tvdb', '')) if trakt_ids.get('tvdb') else ''
			if not tmdb and (imdb or tvdb):
				try:
					result = cache.get(tmdb_indexer().IdLookup, 96, imdb, tvdb)
					tmdb = str(result.get('id', '')) if result.get('id') else ''
				except: tmdb = ''
			if not imdb or not tmdb or not tvdb:
				try:
					results = trakt.SearchTVShow(quote_plus(self.list[i]['title']), self.list[i]['year'], full=False)
					if results[0]['show']['title'].lower() != self.list[i]['title'].lower() or int(results[0]['show']['year']) != int(self.list[i]['year']): return # Trakt has "THEM" and "Them" twice for same show, use .lower()
					ids = results[0].get('show', {}).get('ids', {})
					if not imdb: imdb = str(ids.get('imdb', '')) if ids.get('imdb') else ''
					if not tmdb: tmdb = str(ids.get('tmdb', '')) if ids.get('tmdb') else ''
					if not tvdb: tvdb = str(ids.get('tvdb', '')) if ids.get('tvdb') else ''
				except: pass
#################################
			if not tmdb:
				if getSetting('debug.level') != '1': return
				
				#return log_utils.log('tvshowtitle: (%s) missing tmdb_id: ids={imdb: %s, tmdb: %s, tvdb: %s}' % (self.list[i]['title'], imdb, tmdb, tvdb), __name__, log_utils.LOGDEBUG) # log TMDb shows that they do not have
				return None
			showSeasons = cache.get(tmdb_indexer().get_showSeasons_meta, 96, tmdb)
			if not showSeasons or '404:NOT FOUND' in showSeasons: return # trakt search turns up alot of junk with wrong tmdb_id's
			values = {}
			values.update(showSeasons)
			if 'rating' in self.list[i] and self.list[i]['rating']: values['rating'] = self.list[i]['rating'] # prefer imdb,trakt rating and votes if set
			if 'votes' in self.list[i] and self.list[i]['votes']: values['votes'] = self.list[i]['votes']
			# Presence check rather than truthiness let a caller-supplied empty-string
			# placeholder overwrite a correct freshly-fetched year with '' — see the same
			# fix in movies.py: super_info() for the full explanation.
			if self.list[i].get('year') and self.list[i]['year'] != values.get('year'): values['year'] = self.list[i]['year']
			if not tvdb: tvdb = values.get('tvdb', '')
			if not values.get('imdb'): values['imdb'] = imdb
			if not values.get('tmdb'): values['tmdb'] = tmdb
			if not values.get('tvdb'): values['tvdb'] = tvdb
			if self.lang != 'en':
				try:
					if 'available_translations' in self.list[i] and self.lang not in self.list[i]['available_translations']: raise Exception()
					trans_item = trakt.getTVShowTranslation(imdb, lang=self.lang, full=True)
					if trans_item:
						if trans_item.get('title'):
							values['tvshowtitle'] = trans_item.get('title')
							values['title'] = trans_item.get('title')
						if trans_item.get('overview'): values['plot'] =trans_item.get('overview')
				except:
					
					log_utils.error()
			if self.enable_fanarttv:
				extended_art = fanarttv_cache.get(FanartTv().get_tvshow_art, 336, tvdb)
				if extended_art: values.update(extended_art)
			values = dict((k, v) for k, v in iter(values.items()) if v is not None and v != '') # remove empty keys so .update() doesn't over-write good meta with empty values.
			if values.get('imdb') != imdb:
				values['imdb'] = imdb
			self.list[i].update(values)
			meta = {'imdb': imdb, 'tmdb': tmdb, 'tvdb': tvdb, 'lang': self.lang, 'user': self.user, 'item': values}
			self.meta.append(meta)
		except:
			
			log_utils.error()

	def tvshowDirectory(self, items, next=True, isProgress=False, isWatched=False, isCollection=False, folderName='Umbrella', finalize=True, label_media=False, indicators_cache=None):
		from sys import argv # some functions like ActivateWindow() throw invalid handle less this is imported here.
		if self.useContainerTitles: control.setContainerName(folderName)
		returnHome = control.folderPath()
		control.setHomeWindowProperty('umbrella.returnhome', returnHome)
		if getSetting('services.directProgress.scrape') == 'true' and getSetting('enable.playnext') == 'true':
			pass
		else:
			control.clear_idle_playlist()
		if not items: # with reuselanguageinvoker on an empty directory must be loaded, do not use sys.exit()
			control.hide()
			if self.is_widget != True:
				control.notification(title=32002, message=33049)
		sysaddon, syshandle = 'plugin://plugin.video.umbrella/', int(argv[1])
		is_widget = 'plugin' not in control.infoLabel('Container.PluginName')
		settingFanart = getSetting('fanart') == 'true'
		addonPoster, addonFanart, addonBanner = control.addonPoster(), control.addonFanart(), control.addonBanner()
		flatten = int(getSetting('flatten.tvshows'))
		_indicators_alt = getSetting('indicators.alt')
		_trakt_marks = self.traktCredentials and (_indicators_alt == '1' or getSetting('trakt.markwatched') == 'true')
		_simkl_marks = self.simklCredentials and (_indicators_alt == '2' or getSetting('simkl.markwatched') == 'true')
		_mdblist_marks = self.mdblist_authed and (_indicators_alt == '3' or getSetting('mdblist.markwatched') == 'true')
		if _indicators_alt == '0':
			watchedMenu, unwatchedMenu = getLS(32066), getLS(32067)
		elif sum([bool(_trakt_marks), bool(_simkl_marks), bool(_mdblist_marks)]) > 1:
			watchedMenu, unwatchedMenu = getLS(40564), getLS(40565)
		elif _trakt_marks:
			watchedMenu, unwatchedMenu = getLS(32068), getLS(32069)
		elif _simkl_marks:
			watchedMenu, unwatchedMenu = getLS(40554), getLS(40555)
		elif _mdblist_marks:
			watchedMenu, unwatchedMenu = getLS(40631), getLS(40632)
		else:
			watchedMenu, unwatchedMenu = getLS(32066), getLS(32067)
		traktManagerMenu, queueMenu = '[COLOR %s]Trakt Manager[/COLOR]' % self.highlight_color, getLS(32065)
		simklManagerMenu = getLS(40577) % self.highlight_color
		mdblistManagerMenu = '[COLOR %s]MDBList Manager[/COLOR]' % self.highlight_color
		customManagerMenu = '[COLOR %s]%s Manager[/COLOR]' % (self.highlight_color, customtrakt.getCustomServiceName())
		floppyManagerMenu = '[COLOR %s]Floppy Manager[/COLOR]' % self.highlight_color
		scrobManagerMenu = '[COLOR %s]Scrob Manager[/COLOR]' % self.highlight_color
		punchplayManagerMenu = '[COLOR %s]PunchPlay Manager[/COLOR]' % self.highlight_color
		showPlaylistMenu, clearPlaylistMenu = getLS(35517), getLS(35516)
		playRandom, addToLibrary, addToFavourites, removeFromFavourites = getLS(32535), getLS(32551), getLS(40463), getLS(40468)
		nextMenu, findSimilarMenu, trailerMenu = getLS(32053), getLS(32184), getLS(40431)
		# Kodi 20+ widgets don't show the plugin context menu unless useFullContext is on: skip building it (big hot-path win).
		skip_cm = is_widget and control.getKodiVersion() > 19.5 and self.useFullContext != True
		favoriteItems = []
		if not skip_cm:
			from resources.lib.modules import favourites
			favoriteItems = favourites.getFavourites(content='tvshows')
			favoriteItems = [x[1].get('tmdb') for x in favoriteItems]
		try:
			nexturl = items[0]['next']
			url_params = dict(parse_qsl(urlsplit(nexturl).query))
			if 'imdb.com' in nexturl and 'start' in url_params: page = int(((int(url_params.get('start')) - 1) / int(self.page_limit)) + 1)
			elif 'www.imdb.com/movies-coming-soon/' in nexturl: page = int(re.search(r'(\d{4}-\d{2})', nexturl).group(1))
			else: page = int(url_params.get('page'))
		except:
			page = 1
		tmdb_v4_watchlist_ids = set()
		if self.tmdbv4Credentials and not skip_cm:
			from resources.lib.modules import tmdb4 as _tmdb4
			tmdb_v4_watchlist_ids = _tmdb4.get_watchlist_ids('tv')
		if items:
			if indicators_cache is None:
				indicators_cache = bulk_get_trakt_season_indicators(items)
			else: # top up a partial caller-supplied cache (e.g. Progress pages) in one bulk call
				missing_ind = [
					i for i in items
					if isinstance(i, dict) and (str(i.get('imdb') or ''), str(i.get('tvdb') or '')) not in indicators_cache
				]
				if missing_ind:
					try: indicators_cache.update(bulk_get_trakt_season_indicators(missing_ind) or {})
					except Exception: log_utils.error()
		custom_art_imdb, custom_art_tvdb = customArtwork.load_shows_map()
		dir_items = []
		dir_append = dir_items.append
		for i in items:
			try:
				imdb, tmdb, tvdb, year, trailer = i.get('imdb', ''), i.get('tmdb', ''), i.get('tvdb', ''), i.get('year', ''), i.get('trailer', '')
				title = label = i.get('tvshowtitle') or i.get('title')
				if self.tvshows_show_year and year: label = '%s (%s)' % (label, year)
				systitle = quote_plus(title)
				if isProgress:
					pass
				else:
					try:
						premiered = i['premiered']
						if (not premiered and i['status'] in ('Rumored', 'Planned', 'In Production', 'Post Production', 'Upcoming')) or (int(re.sub('[^0-9]', '', premiered)) > int(re.sub('[^0-9]', '', str(self.today_date)))):
							if self.showunaired: label = '[COLOR %s]%s [I][Coming Soon][/I][/COLOR]' % (self.unairedcolor, label)
							else: continue
					except: pass
			
				try:
					_ind_key = (str(imdb or ''), str(tvdb or ''))
					_force_collection = bool(isCollection and self.collection_hideWatched)
					if (indicators_cache is not None and _ind_key in indicators_cache
							and not (_force_collection and indicators_cache[_ind_key] is None)):
						indicators = indicators_cache[_ind_key]
					else:
						indicators = getSeasonIndicators(imdb, tvdb, tmdb=tmdb, has_next_episode=i.get('has_next_episode', False), tmdb_total_aired=i.get('total_aired_episodes'), force_lookup=_force_collection, allow_live_refresh=False)
				except: indicators = None
				meta = dict((k, v) for k, v in iter(i.items()) if v is not None and v != '')
				meta.update({'code': imdb, 'imdbnumber': imdb, 'mediatype': 'tvshow', 'tag': [imdb, tmdb]}) # "tag" and "tagline" for movies only, but works in my skin mod so leave
				try: meta.update({'genre': cleangenre.lang(meta['genre'], self.lang)})
				except: pass
				try:
					if 'tvshowtitle' not in meta: meta.update({'tvshowtitle': title})
				except: pass
				if self.prefer_tmdbArt: 
					poster = meta.get('poster3') or meta.get('poster') or meta.get('poster2') or addonPoster
					clearlogo = meta.get('tmdblogo') or meta.get('clearlogo', '')
					meta.update({'clearlogo': clearlogo})
				else: 
					poster = meta.get('poster2') or meta.get('poster3') or meta.get('poster') or addonPoster
					clearlogo = meta.get('clearlogo') or meta.get('tmdblogo', '')
					meta.update({'clearlogo': clearlogo})
				landscape = meta.get('landscape')
				fanart = ''
				if settingFanart:
					if self.prefer_tmdbArt: fanart = meta.get('fanart3') or meta.get('fanart') or meta.get('fanart2') or addonFanart
					else: fanart = meta.get('fanart2') or meta.get('fanart3') or meta.get('fanart') or addonFanart
				#thumb = meta.get('thumb') or poster or landscape
				if self.prefer_fanArt:
					if fanart: thumb = fanart or meta.get('thumb') or poster or landscape
					else:
						thumb = meta.get('fanart') or meta.get('thumb') or poster or landscape
				else:
					thumb = meta.get('thumb') or poster or landscape
				icon = meta.get('icon') or poster
				banner = meta.get('banner3') or meta.get('banner2') or meta.get('banner') or None #changed due to some skins using banner.
				art = {}
				useCustomArtwork = custom_art_imdb.get(str(imdb or '')) or custom_art_tvdb.get(str(tvdb or '')) or ''
				clearlogo = meta.get('clearlogo', '')
				clearart = meta.get('clearart', '')
				discart = meta.get('discart', '')
				keyart = meta.get('keyart', '')
				if useCustomArtwork:
					allowed_keys = {"poster", "fanart", "landscape", "banner", "clearart", "clearlogo", "discart", "keyart"}
					for key in allowed_keys:
						value = useCustomArtwork[0].get(key)
						if value not in (None, "", " "):  # Ignore empty values. ugly but local() will not change values
							if key == 'poster': poster = value
							if key == 'fanart': fanart = value
							if key == 'landscape': landscape = value
							if key == 'banner': banner = value
							if key == 'clearart': clearart = value
							if key == 'clearlogo': clearlogo = value
					if "poster" in useCustomArtwork[0] and useCustomArtwork[0].get("poster") not in (None, "", " "):
						thumb = useCustomArtwork[0].get("poster")
				art.update({'poster': poster, 'tvshow.poster': poster, 'fanart': fanart, 'icon': icon, 'thumb': thumb, 'banner': banner, 'clearlogo': clearlogo,
						'tvshow.clearlogo': clearlogo, 'clearart': clearart, 'tvshow.clearart': clearart, 'landscape': landscape})
				for k in ('metacache', 'poster2', 'poster3', 'fanart2', 'fanart3', 'banner2', 'banner3', 'trailer'): meta.pop(k, None)
				meta.update({'poster': poster, 'fanart': fanart, 'banner': banner, 'thumb': thumb, 'icon': icon})
				sysart = quote_plus(jsdumps(art))
				sysmeta = quote_plus(jsdumps(meta)) if (flatten > 0 or not skip_cm) else '' # only needed for flatten URLs / CM entries
				if flatten > 0:
					total_seasons = meta.get('total_seasons') or 2
					if flatten == 2 and total_seasons < 2: url = '%s?action=episodes&tvshowtitle=%s&year=%s&imdb=%s&tmdb=%s&tvdb=%s&meta=%s' % (sysaddon, systitle, year, imdb, tmdb, tvdb, sysmeta)
					elif flatten == 1: url = '%s?action=episodes&tvshowtitle=%s&year=%s&imdb=%s&tmdb=%s&tvdb=%s&meta=%s' % (sysaddon, systitle, year, imdb, tmdb, tvdb, sysmeta)
					else: url = '%s?action=seasons&tvshowtitle=%s&year=%s&imdb=%s&tmdb=%s&tvdb=%s&art=%s' % (sysaddon, systitle, year, imdb, tmdb, tvdb, sysart)
				else: url = '%s?action=seasons&tvshowtitle=%s&year=%s&imdb=%s&tmdb=%s&tvdb=%s&art=%s' % (sysaddon, systitle, year, imdb, tmdb, tvdb, sysart)

####-Context Menu and Overlays-####
				try:
					watched = (getTVShowOverlay(indicators[1], imdb, tvdb) == '5') if indicators else False
					if watched and meta.get('has_next_episode'):
						watched = False
						try:
							re_count = getShowCount(indicators[1], imdb, tvdb) if indicators else None
							trakt_aired = int(meta.get('trakt_aired_episodes') or 0)
							trakt_watched = int(meta.get('trakt_watched_episodes') or 0)
							cached_total = int(re_count.get('total', 0)) if re_count else 0
							if (re_count and int(re_count.get('unwatched', 0)) == 0
									and not (trakt_aired > trakt_watched) and not (trakt_aired > cached_total)):
								watched = True
						except: pass
				except: watched = False
				if watched: meta.update({'playcount': 1, 'overlay': 5}) # overlay/playcount must be set even when the CM is skipped
				else: meta.update({'playcount': 0, 'overlay': 4})
				cm = []
				if not skip_cm:
					if trailer:
						cm.append((trailerMenu, 'RunPlugin(%s?action=play_Trailer_Context&type=%s&name=%s&year=%s&imdb=%s&url=%s)' % (sysaddon, 'show', systitle, year, imdb, trailer)))
					cm.append(('Play Trailer (Select)', 'RunPlugin(%s?action=play_Trailer_Select&type=%s&name=%s&year=%s&windowedtrailer=0)' % (sysaddon, 'show', systitle, year)))
					try:
						if self.traktCredentials:
							cm.append((traktManagerMenu, 'RunPlugin(%s?action=tools_traktManager&name=%s&imdb=%s&tmdb=%s&tvdb=%s&watched=%s&tvshow=tvshow)' % (sysaddon, systitle, imdb, tmdb, tvdb, watched)))
						if self.simklCredentials:
							cm.append((simklManagerMenu, 'RunPlugin(%s?action=tools_simklManager&name=%s&imdb=%s&tmdb=%s&tvdb=%s&watched=%s&tvshow=tvshow)' % (sysaddon, systitle, imdb, tmdb, tvdb, watched)))
						if self.mdblist_authed:
							cm.append((mdblistManagerMenu, 'RunPlugin(%s?action=tools_mdbWatchlist&name=%s&imdb=%s&tvdb=%s&tmdb=%s&watched=%s&tvshow=tvshow)' % (sysaddon, systitle, imdb, tvdb, tmdb, watched)))
						if self.customCredentials:
							cm.append((customManagerMenu, 'RunPlugin(%s?action=tools_customManager&name=%s&imdb=%s&tvdb=%s&watched=%s&tvshow=tvshow)' % (sysaddon, systitle, imdb, tvdb, watched)))
						if self.floppyCredentials:
							cm.append((floppyManagerMenu, 'RunPlugin(%s?action=tools_floppyManager&name=%s&imdb=%s&tvdb=%s&watched=%s&tvshow=tvshow)' % (sysaddon, systitle, imdb, tvdb, watched)))
						if self.scrobCredentials:
							cm.append((scrobManagerMenu, 'RunPlugin(%s?action=tools_scrobManager&name=%s&imdb=%s&tvdb=%s&tmdb=%s&watched=%s&tvshow=tvshow)' % (sysaddon, systitle, imdb, tvdb, tmdb, watched)))
						if self.punchplayCredentials:
							cm.append((punchplayManagerMenu, 'RunPlugin(%s?action=tools_punchplayManager&name=%s&imdb=%s&tvdb=%s&tmdb=%s&watched=%s&tvshow=tvshow)' % (sysaddon, systitle, imdb, tvdb, tmdb, watched)))
						if watched:
							cm.append((unwatchedMenu, 'RunPlugin(%s?action=playcount_TVShow&name=%s&imdb=%s&tmdb=%s&tvdb=%s&query=4)' % (sysaddon, systitle, imdb, tmdb, tvdb)))
						else:
							cm.append((watchedMenu, 'RunPlugin(%s?action=playcount_TVShow&name=%s&imdb=%s&tmdb=%s&tvdb=%s&query=5)' % (sysaddon, systitle, imdb, tmdb, tvdb)))
					except: pass
					if self.tmdbv4Credentials:
						cm.append((getLS(40606) if getLS(40606) else 'TMDB List Manager', 'RunPlugin(%s?action=tools_tmdbListManager&name=%s&tmdb=%s&mediatype=tv)' % (sysaddon, systitle, tmdb)))
						if tmdb:
							if str(tmdb) in tmdb_v4_watchlist_ids:
								cm.append((getLS(40614), 'RunPlugin(%s?action=tmdb_v4_watchlist_remove&tmdb=%s&mediatype=tv)' % (sysaddon, tmdb)))
							else:
								cm.append((getLS(40613), 'RunPlugin(%s?action=tmdb_v4_watchlist_add&tmdb=%s&mediatype=tv)' % (sysaddon, tmdb)))
					cm.append(('Customize Artwork', 'RunPlugin(%s?action=customizeArt&mediatype=%s&imdb=%s&tmdb=%s&tvdb=%s&poster=%s&fanart=%s&landscape=%s&banner=%s&clearart=%s&clearlogo=%s)' % (sysaddon, 'show', imdb, tmdb, tvdb, poster, fanart, landscape, banner, clearart, clearlogo)))
					cm.append((findSimilarMenu, 'Container.Update(%s?action=tvshows&url=%s)' % (sysaddon, quote_plus('https://api.trakt.tv/shows/%s/related?limit=20&page=1,return' % imdb))))
					cm.append((playRandom, 'RunPlugin(%s?action=play_Random&rtype=season&tvshowtitle=%s&year=%s&imdb=%s&tmdb=%s&tvdb=%s&art=%s)' % (sysaddon, systitle, year, imdb, tmdb, tvdb, sysart)))
					# cm.append((queueMenu, 'RunPlugin(%s?action=playlist_QueueItem&name=%s)' % (sysaddon, systitle)))
					# cm.append((showPlaylistMenu, 'RunPlugin(%s?action=playlist_Show)' % sysaddon))
					# cm.append((clearPlaylistMenu, 'RunPlugin(%s?action=playlist_Clear)' % sysaddon))
					cm.append((addToLibrary, 'RunPlugin(%s?action=library_tvshowToLibrary&tvshowtitle=%s&year=%s&imdb=%s&tmdb=%s&tvdb=%s)' % (sysaddon, systitle, year, imdb, tmdb, tvdb)))
					if favoriteItems:
						if tmdb in favoriteItems:
							cm.append((removeFromFavourites, 'RunPlugin(%s?action=remove_favorite&meta=%s&content=%s)' % (sysaddon, sysmeta, 'tvshows')))
						else:
							cm.append((addToFavourites, 'RunPlugin(%s?action=add_favorite&meta=%s&content=%s)' % (sysaddon, sysmeta, 'tvshows')))
					else:
						cm.append((addToFavourites, 'RunPlugin(%s?action=add_favorite&meta=%s&content=%s)' % (sysaddon, sysmeta, 'tvshows')))
					if not is_widget and page > 2:
						cm.append((getLS(40477), 'RunPlugin(%s?action=return_home&folder=%s)' % (sysaddon, 'tvshows')))
					cm.append(('[COLOR %s]Umbrella Settings[/COLOR]' % self.highlight_color, 'RunPlugin(%s?action=tools_openSettings)' % sysaddon))
####################################
				if trailer: meta.update({'trailer': trailer}) # removed temp so it's not passed to CM items, only skin
				else: meta.update({'trailer': '%s?action=play_Trailer&type=%s&name=%s&year=%s&imdb=%s' % (sysaddon, 'show', systitle, year, imdb)})
				if label_media: label += ' [I](%s)[/I]' % (getLS(40866) or 'TV Show')
				item = control.item(label=label, offscreen=True)
				#if 'castandart' in i: item.setCast(i['castandart'])
				if 'castandart' in i: meta.update({"cast": ['castandart']}) #changed for kodi20 setinfo method
				item.setArt(art)
				try: 
					count = getShowCount(indicators[1], imdb, tvdb) if indicators else None # if indicators and no matching imdb_id in watched items then it returns None and we use TMDb meta to avoid Trakt request
					if count and meta.get('has_next_episode') and not customtrakt.getCustomIndicatorsInfo():
						tmdb_total = int(meta.get('total_aired_episodes') or 0)
						if tmdb_total > count['total']:
							count['total'] = tmdb_total
							count['unwatched'] = max(0, tmdb_total - count['watched'])
						# Fallback: use Trakt watched/shows endpoint counts (more up-to-date than progress/watched endpoint)
						trakt_aired = int(meta.get('trakt_aired_episodes') or 0)
						trakt_watched = int(meta.get('trakt_watched_episodes') or 0)
						if trakt_aired > count['total']:
							count['total'] = trakt_aired
							count['unwatched'] = max(0, trakt_aired - count['watched'])
						# Safety net: has_next_episode guarantees ≥1 unwatched episode
						if int(count.get('unwatched', 0)) == 0:
							count['unwatched'] = max(1, trakt_aired - trakt_watched) if trakt_aired > trakt_watched else 1
					# Stale Trakt progress data (syncSeasons returned 0 watched/total): fall back to
					# the more reliable watched/shows endpoint count before display.
					if count is not None and count['watched'] == 0 and trakt.getTraktIndicatorsInfo():
						_trakt_watched = int(meta.get('trakt_watched_episodes') or 0)
						_trakt_aired = int(meta.get('trakt_aired_episodes') or 0)
						if _trakt_watched > 0:
							count['watched'] = _trakt_watched
							count['total'] = max(count['total'], _trakt_aired)
							count['unwatched'] = max(0, count['total'] - count['watched'])
					if count:
						count['unwatched'] = max(0, count['unwatched'])
					if self.showCounts:
						if count:
							if int(count['watched']) > 0 and (str(count['watched']) != str(count['total'])): #watched but not 100%
								item.setProperties({'WatchedEpisodes': str(count['watched']), 'UnWatchedEpisodes': str(count['unwatched'])})
								item.setProperty('WatchedProgress', str(int(float(count['watched']) / float(count['total']) * 100)))
							elif int(count['watched']) > 0 and (str(count['watched']) == str(count['total'])): #watched 100%
								item.setProperties({'WatchedEpisodes': str(count['watched']), 'UnWatchedEpisodes': ''})
								item.setProperty('WatchedProgress', '100')
							else:
								item.setProperties({'WatchedEpisodes': '0','UnWatchedEpisodes': str(count['unwatched'])})
								item.setProperty('WatchedProgress', str(0))
							item.setProperties({'TotalSeasons': str(meta.get('total_seasons', '')), 'TotalEpisodes': str(count['total'])})
						else:
							item.setProperties({'WatchedEpisodes': '0', 'UnWatchedEpisodes': str(meta.get('total_aired_episodes', ''))}) # for shows never watched
							item.setProperties({'TotalSeasons': str(meta.get('total_seasons', '')), 'TotalEpisodes': str(meta.get('total_aired_episodes', ''))})
					else:
						if count:
							if int(count['watched']) > 0:
								unwatched_str = '' if str(count['watched']) == str(count['total']) else str(count['unwatched'])
								item.setProperties({'WatchedEpisodes': str(count['watched']), 'UnWatchedEpisodes': unwatched_str})
							else:
								item.setProperties({'WatchedEpisodes': '0','UnWatchedEpisodes': str(count['unwatched'])})
							item.setProperties({'TotalSeasons': str(meta.get('total_seasons', '')), 'TotalEpisodes': str(count['total'])})
							item.setProperty('WatchedProgress', str(int(float(count['watched']) / float(count['total']) * 100)))
						else:
							item.setProperties({'WatchedEpisodes': '0', 'UnWatchedEpisodes': str(meta.get('total_aired_episodes', ''))}) # for shows never watched
							item.setProperties({'TotalSeasons': str(meta.get('total_seasons', '')), 'TotalEpisodes': str(meta.get('total_aired_episodes', ''))})
				except: pass
				item.setProperty('tmdb_id', str(tmdb))
				if is_widget: 
					item.setProperty('isUmbrella_widget', 'true')
					if self.hide_watched_in_widget and str(xbmc.getInfoLabel("Window.Property(xmlfile)")) != 'Custom_1114_Search.xml':
						if meta.get('has_next_episode'):
							if count is not None and int(count.get('unwatched', 0)) == 0:
								continue
						elif str(meta.get('playcount')) == '1':
							continue
				if isProgress:
					#check for watched removal in progress for shows here.
					if self.watched_progress:
						pass
					else:
						if meta.get('has_next_episode'):
							if count is not None and int(count.get('unwatched', 0)) == 0:
								continue
						elif str(meta.get('playcount')) == '1':
							continue
				if isWatched:
					if str(meta.get('playcount')) != '1':
						continue
				if isCollection and self.collection_hideWatched:
					if meta.get('has_next_episode'):
						if count is not None and int(count.get('unwatched', 0)) == 0:
							continue
					elif str(meta.get('playcount')) == '1':
						continue
				setUniqueIDs = {'imdb': imdb, 'tmdb': tmdb, 'tvdb': tvdb} #k20setinfo
				#item.setInfo(type='video', infoLabels=control.metadataClean(meta))
				control.set_info(item, meta, setUniqueIDs)
				if not skip_cm: item.addContextMenuItems(cm)
				dir_append((url, item, True))
			except:
			
				log_utils.error()
		if next:
			try:
				if not items: raise Exception()
				url = items[0]['next']
				if not url: raise Exception()
				url_params = dict(parse_qsl(urlsplit(url).query))
				if 'imdb.com' in url and 'start' in url_params:
					page = '  [I](%s)[/I]' % str(int(((int(url_params.get('start')) - 1) / int(self.page_limit)) + 1))
				else: page = '  [I](%s)[/I]' % url_params.get('page')
				if 'None' in page: page = page.split('  [I]')[0]
				nextColor = '[COLOR %s]' % getSetting('highlight.color')
				nextMenu = nextColor + nextMenu + page + '[/COLOR]'
				u = urlparse(url).netloc.lower()
				if url.startswith(sysaddon):
					pass  # already a plugin action URL, use as-is
				elif u in self.imdb_link or u in self.trakt_link or u in self.simkl_link:
					url = '%s?action=tvshowPage&url=%s&folderName=%s' % (sysaddon, quote_plus(url), quote_plus(folderName))
				elif u in self.tmdb_link:
					url = '%s?action=tmdbTvshowPage&url=%s&folderName=%s' % (sysaddon, quote_plus(url), quote_plus(folderName))
				elif u in self.tvmaze_link:
					url = '%s?action=tvmazeTvshowPage&url=%s&folderName=%s' % (sysaddon, quote_plus(url), quote_plus(folderName))
				elif u in self.mbdlist_list_items:
					url = '%s?action=tvshowPage&url=%s&folderName=%s' % (sysaddon, quote_plus(url), quote_plus(folderName))
				item = control.item(label=nextMenu, offscreen=True)
				icon = control.addonNext()
				item.setArt({'icon': icon, 'thumb': icon, 'poster': icon, 'banner': icon})
				item.setProperty ('SpecialSort', 'bottom')
				dir_append((url, item, True))
			except:
			
				log_utils.error()
		if dir_items:
			control.addItems(syshandle, dir_items, len(dir_items))
		if not finalize: return
		if is_widget and not items:
			control.setHomeWindowProperty('umbrella.widget_empty_boot', 'true')
		control.content(syshandle, 'tvshows')
		control.directory(syshandle, cacheToDisc=False) # disable cacheToDisc so unwatched counts loads fresh data counts if changes made
		if not is_widget:
			views.setView('tvshows', {'skin.estuary': 55, 'skin.confluence': 500})

	def addDirectory(self, items, queue=False, folderName='Umbrella'):
		from sys import argv # some functions like ActivateWindow() throw invalid handle less this is imported here.
		control.clear_idle_playlist()
		if not items: # with reuselanguageinvoker on an empty directory must be loaded, do not use sys.exit()
			content = ''
			control.hide()
			if self.is_widget != True: control.notification(title=32002, message=33049)
		if self.useContainerTitles: control.setContainerName(folderName)
		sysaddon, syshandle = 'plugin://plugin.video.umbrella/', int(argv[1])
		addonThumb = control.addonThumb()
		addonFanart = control.addonFanart()
		artPath = control.artPath()
		genreIconPath = control.genreIconPath()
		genrePosterPath = control.genrePosterPath()
		is_widget = 'plugin' not in control.infoLabel('Container.PluginName')
		skip_cm = is_widget and control.getKodiVersion() > 19.5 and self.useFullContext != True
		lib_update = getSetting('library.service.update') == 'true'
		queueMenu, playRandom, addToLibrary, addToFavourites = getLS(32065), getLS(32535), getLS(32551), getLS(40463)
		likeMenu, unlikeMenu = getLS(32186), getLS(32187)
		settingsMenu = '[COLOR %s]Umbrella Settings[/COLOR]' % self.highlight_color
		dir_items = []
		dir_append = dir_items.append
		for i in items:
			try:
				content = i.get('content', '')
				name = i['name']
				if i['image'].startswith('http'): poster = i['image']
				elif artPath: poster = control.joinPath(artPath, i['image'])
				else: poster = addonThumb
				if content == 'genres':
					icon = control.joinPath(genreIconPath, i['icon']) or 'DefaultFolder.png'
					poster = control.joinPath(genrePosterPath, i['image']) or addonThumb
				else:
					icon = i['icon']
					if icon.startswith('http'): pass
					elif not icon.startswith('Default'): icon = control.joinPath(artPath, icon)
				url = '%s?action=%s' % (sysaddon, i['action'])
				try: url += '&url=%s' % quote_plus(i['url'])
				except: pass
				try: url += '&folderName=%s' % quote_plus(name)
				except: pass
				item = control.item(label=name, offscreen=True)
				item.setArt({'icon': icon, 'poster': poster, 'thumb': icon, 'fanart': addonFanart, 'banner': poster})
				#item.setInfo(type='video', infoLabels={'plot': name}) #k20setinfo
				meta = {'plot': name}
				control.set_info(item, meta)
				if not skip_cm:
					cm = []
					if (i.get('list_type', '') == 'traktPulicList') and self.traktCredentials:
						liked = traktsync.fetch_liked_list(i['list_id'])
						if not liked:
							cm.append((likeMenu, 'RunPlugin(%s?action=tools_likeList&list_owner=%s&list_name=%s&list_id=%s)' % (sysaddon, quote_plus(i['list_owner']), quote_plus(i['list_name']), i['list_id'])))
						else:
							name = '[COLOR %s][Liked][/COLOR] %s' % (self.highlight_color, name)
							item.setLabel(name)
							cm.append((unlikeMenu, 'RunPlugin(%s?action=tools_unlikeList&list_owner=%s&list_name=%s&list_id=%s)' % (sysaddon, quote_plus(i['list_owner']), quote_plus(i['list_name']), i['list_id'])))
					cm.append((playRandom, 'RunPlugin(%s?action=play_Random&rtype=show&url=%s)' % (sysaddon, quote_plus(i['url']))))
					if queue: cm.append((queueMenu, 'RunPlugin(%s?action=playlist_QueueItem)' % sysaddon))
					if lib_update:
						try:
							cm.append((addToLibrary, 'RunPlugin(%s?action=library_tvshowsToLibrary&url=%s&name=%s)' % (sysaddon, quote_plus(i['context']), quote_plus(name))))
						except: pass
					cm.append((settingsMenu, 'RunPlugin(%s?action=tools_openSettings)' % sysaddon))
					item.addContextMenuItems(cm)
				dir_append((url, item, True))
			except:
				
				log_utils.error()
		try:
			if not items: raise Exception()
			url = items[0].get('next', '')
			if url == '': raise Exception()
			url_params = dict(parse_qsl(urlsplit(url).query))
			nextMenu = getLS(32053)
			page = '  [I](%s)[/I]' % url_params.get('page')
			nextColor = '[COLOR %s]' % getSetting('highlight.color')
			nextMenu = nextColor + nextMenu + page + '[/COLOR]'
			icon = control.addonNext()
			url = '%s?action=tv_PublicLists&url=%s' % (sysaddon, quote_plus(url))
			item = control.item(label=nextMenu, offscreen=True)
			item.setArt({'icon': icon, 'thumb': icon, 'poster': icon, 'banner': icon})
			item.setProperty ('SpecialSort', 'bottom')
			dir_append((url, item, True))
		except:
			
			log_utils.error()
		if dir_items:
			control.addItems(syshandle, dir_items, len(dir_items))

		skin = control.skin
		if skin in ('skin.arctic.horizon', 'skin.arctic.horizon.2'): pass
		elif skin in ('skin.estuary', 'skin.aeon.nox.silvo','skin.pellucid'): content = ''
		elif skin == 'skin.auramod':
			if content not in ('actors', 'genres'): content = 'addons'
			else: content = ''
		control.content(syshandle, content) # some skins use their own thumb for things like "genres" when content type is set here
		control.directory(syshandle, cacheToDisc=True)

