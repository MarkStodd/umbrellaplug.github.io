# -*- coding: utf-8 -*-
"""Remote playback-segment lookup used by the Umbrella player."""

from threading import Thread

import requests


REQUEST_TIMEOUT = (3.05, 6.05)
MAX_MEDIA_SECONDS = 6 * 60 * 60
MAX_INTRO_SECONDS = 30 * 60


def _seconds(value, milliseconds=False):
	try:
		value = float(value)
		if milliseconds:
			value /= 1000.0
		if value < 0 or value > MAX_MEDIA_SECONDS:
			return None
		return value
	except (TypeError, ValueError, OverflowError):
		return None


def _validated_intro(start, end, milliseconds=False, allow_null_start=False):
	explicit_start = start is not None
	if not explicit_start and allow_null_start and end is not None:
		start = 0.0
	else:
		start = _seconds(start, milliseconds)
	end = _seconds(end, milliseconds)
	if start is None or end is None or end <= start or end - start > MAX_INTRO_SECONDS:
		return None
	return start, end


def _validated_credit(start, end, milliseconds=False):
	start = _seconds(start, milliseconds)
	if start is None:
		return None
	end_val = _seconds(end, milliseconds) if end is not None else None
	if end_val is not None and end_val <= start:
		end_val = None
	return start, end_val


def _segment_list(items, milliseconds=False, allow_null_start=False):
	if isinstance(items, dict): items = [items]
	if not isinstance(items, list): return []
	segments = []
	for item in items:
		if not isinstance(item, dict): continue
		segment = _validated_intro(item.get('start_ms' if milliseconds else 'start_sec'),
				item.get('end_ms' if milliseconds else 'end_sec'), milliseconds,
				allow_null_start=allow_null_start)
		if segment: segments.append(segment)
	segments.sort(key=lambda segment: segment[0])
	return segments


def _credit_list(items, milliseconds=False):
	if isinstance(items, dict): items = [items]
	if not isinstance(items, list): return []
	segments = []
	for item in items:
		if not isinstance(item, dict): continue
		segment = _validated_credit(item.get('start_ms' if milliseconds else 'start_sec'),
				item.get('end_ms' if milliseconds else 'end_sec'), milliseconds)
		if segment: segments.append(segment)
	segments.sort(key=lambda segment: segment[0])
	return segments


def _empty_result():
	return {
		'intro': None,
		'intro_explicit_start': False,
		'intro_confidence': 0.0,
		'intro_submissions': 0,
		'recaps': [],
		'credits': None,
		'credits_segments': [],
		'post_credits': None,
	}


def _intro_richness(result):
	if not result or not result.get('intro'):
		return 0
	score = 1
	if result.get('intro_explicit_start'):
		score += 2
	if float(result.get('intro_confidence') or 0) >= 0.5:
		score += 1
	if int(result.get('intro_submissions') or 0) >= 2:
		score += 1
	return score


def _credits_richness(result):
	if not result:
		return 0
	segs = result.get('credits_segments') or []
	post = result.get('post_credits')
	if not segs and not post:
		return 0
	score = 0
	if post:
		score += 4
	for _start, end in segs:
		score += 2 if end is not None else 1
	return score


def _merge_results(primary, secondary):
	primary = primary or _empty_result()
	secondary = secondary or _empty_result()

	# Intro: pick whichever provider has richer/more explicit data (primary wins ties).
	p_intro_score = _intro_richness(primary)
	s_intro_score = _intro_richness(secondary)
	if s_intro_score > p_intro_score:
		intro = secondary.get('intro')
	else:
		intro = primary.get('intro') if primary.get('intro') is not None else secondary.get('intro')

	# Recaps: prefer whichever provider returned more recap segments (primary wins ties).
	p_recaps = primary.get('recaps') or []
	s_recaps = secondary.get('recaps') or []
	recaps = s_recaps if len(s_recaps) > len(p_recaps) else (p_recaps or s_recaps)

	# Credits & Post-Credits: pick the more enriched provider, then cross-fill missing details.
	p_cred_score = _credits_richness(primary)
	s_cred_score = _credits_richness(secondary)
	if s_cred_score > p_cred_score:
		winner, other = secondary, primary
	else:
		winner, other = primary, secondary

	credits_segments = list(winner.get('credits_segments') or [])
	post_credits = winner.get('post_credits')

	if not credits_segments:
		credits_segments = list(other.get('credits_segments') or [])
	if post_credits is None and other.get('post_credits') is not None:
		other_post = other.get('post_credits')
		min_start = (
			credits_segments[-1][1]
			if (credits_segments and credits_segments[-1][1] is not None)
			else (credits_segments[0][0] if credits_segments else -1.0)
		)
		if other_post[0] > min_start:
			post_credits = other_post

	# If the winning credit segment lacks an end timestamp, try to enrich it from the other source.
	if len(credits_segments) == 1 and credits_segments[0][1] is None:
		w_start = credits_segments[0][0]
		for o_start, o_end in (other.get('credits_segments') or []):
			if o_end is not None and o_end > w_start and abs(o_start - w_start) <= 30.0:
				credits_segments[0] = (w_start, o_end)
				break

	credits = credits_segments[0][0] if credits_segments else None
	return {
		'intro': intro,
		'recaps': recaps,
		'credits': credits,
		'credits_segments': credits_segments,
		'post_credits': post_credits,
	}


class SegmentScraper:
	def __init__(self, imdb, tmdb, season=None, episode=None, media_type='episode', request_get=None):
		self.imdb = str(imdb or '').strip()
		self.tmdb = str(tmdb or '').strip()
		self.season = season
		self.episode = episode
		self.is_movie = (str(media_type or '').lower() == 'movie'
						 or (season is None and episode is None))
		self.params = {'imdb_id': self.imdb, 'tmdb_id': self.tmdb}
		if not self.is_movie:
			self.params['season'] = str(season)
			self.params['episode'] = str(episode)
		self.request_get = request_get or requests.get

	def _introdb_params(self):
		if self.is_movie:
			return {'imdb_id': self.imdb, 'is_movie': 'true'}
		return {'imdb_id': self.imdb, 'season': str(self.season), 'episode': str(self.episode)}

	def _theintrodb_params(self):
		params = {}
		if self.imdb:
			params['imdb_id'] = self.imdb
		if self.tmdb:
			params['tmdb_id'] = self.tmdb
		if not self.is_movie:
			params['season'] = str(self.season)
			params['episode'] = str(self.episode)
		return params

	def _request(self, provider, url, parser, params):
		try:
			response = self.request_get(url, params=params, timeout=REQUEST_TIMEOUT)
			response.raise_for_status()
			return parser(response.json())
		except Exception as exc:
			try:
				from resources.lib.modules import log_utils
				log_utils.log('Skip Intro: %s lookup failed: %s' % (provider, exc),
							  level=getattr(log_utils, 'LOGDEBUG', 0))
			except Exception: pass
			return _empty_result()

	@staticmethod
	def _parse_introdb(data):
		if not isinstance(data, dict):
			return _empty_result()
		intro_raw = data.get('intro') if isinstance(data.get('intro'), dict) else {}
		outro_raw = data.get('outro') if isinstance(data.get('outro'), dict) else None
		post_raw = data.get('post_credits') if isinstance(data.get('post_credits'), dict) else None
		intro = _validated_intro(intro_raw.get('start_sec'), intro_raw.get('end_sec'))
		credits_segments = _credit_list(outro_raw) if outro_raw else []
		post_credits = _validated_credit(post_raw.get('start_sec'), post_raw.get('end_sec')) if post_raw else None
		def _safe_float(val, default=0.0):
			try: return float(val) if val is not None else default
			except (TypeError, ValueError): return default

		def _safe_int(val, default=0):
			try: return int(val) if val is not None else default
			except (TypeError, ValueError): return default

		return {
			'intro': intro,
			'intro_explicit_start': bool(intro and intro_raw.get('start_sec') is not None),
			'intro_confidence': _safe_float(intro_raw.get('confidence')) if intro else 0.0,
			'intro_submissions': _safe_int(intro_raw.get('submission_count')) if intro else 0,
			'recaps': _segment_list(data.get('recap')),
			'credits': credits_segments[0][0] if credits_segments else None,
			'credits_segments': credits_segments,
			'post_credits': post_credits,
		}

	@staticmethod
	def _parse_theintrodb(data):
		if not isinstance(data, dict):
			return _empty_result()
		intro_items = data.get('intro') or []
		if not isinstance(intro_items, list): intro_items = []
		intro = None
		intro_explicit_start = False
		for item in intro_items:
			if not isinstance(item, dict): continue
			candidate = _validated_intro(item.get('start_ms'), item.get('end_ms'), True, allow_null_start=True)
			if candidate:
				intro = candidate
				intro_explicit_start = item.get('start_ms') is not None
				break
		credits_segments = _credit_list(data.get('credits'), True)
		return {
			'intro': intro,
			'intro_explicit_start': intro_explicit_start,
			'intro_confidence': 0.0,
			'intro_submissions': 0,
			'recaps': _segment_list(data.get('recap'), True, allow_null_start=True),
			'credits': credits_segments[0][0] if credits_segments else None,
			'credits_segments': credits_segments,
			'post_credits': None,
		}

	def fetch_introdb(self):
		if not self.imdb:
			return _empty_result()
		return self._request('IntroDB.app', 'https://api.introdb.app/segments',
							 self._parse_introdb, self._introdb_params())

	def fetch_theintrodb(self):
		if not self.imdb and not self.tmdb:
			return _empty_result()
		return self._request('TheIntroDB', 'https://api.theintrodb.org/v4/media',
							 self._parse_theintrodb, self._theintrodb_params())

	def run_detailed(self):
		# Neither provider should make playback wait for the other's timeout.
		results = [None, None]
		def fetch(index, method):
			results[index] = method()
		threads = [Thread(target=fetch, args=(0, self.fetch_introdb)),
				   Thread(target=fetch, args=(1, self.fetch_theintrodb))]
		for thread in threads:
			thread.daemon = True
			thread.start()
		for thread in threads:
			thread.join()
		return _merge_results(results[0], results[1])

	def run(self):
		merged = self.run_detailed()
		return merged['intro'], merged['recaps'], merged['credits']
