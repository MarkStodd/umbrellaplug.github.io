# -*- coding: utf-8 -*-
"""Unit tests for SegmentScraper movie/TV enriched merging and credit/post-credit skip resolution."""

import ast
import os
import sys
import types
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ADDON_ROOT = os.path.join(REPO_ROOT, "addons", "plugin.video.umbrella")
if ADDON_ROOT not in sys.path:
    sys.path.insert(0, ADDON_ROOT)

if "requests" not in sys.modules:
    _req_stub = types.ModuleType("requests")
    _req_stub.get = lambda *a, **kw: None
    sys.modules["requests"] = _req_stub

from resources.lib.indexers.segments import SegmentScraper, _merge_results


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP %s" % self.status_code)

    def json(self):
        return self._payload


def _load_resolve_credit_skip():
    """Extract _resolve_credit_skip directly from player.py without importing Kodi stubs."""
    player_path = os.path.join(ADDON_ROOT, "resources", "lib", "modules", "player.py")
    with open(player_path, "r", encoding="utf-8") as fh:
        source = fh.read()
    tree = ast.parse(source, filename=player_path)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_resolve_credit_skip":
            mod = ast.Module(body=[node], type_ignores=[])
            ns = {}
            exec(compile(mod, player_path, "exec"), ns)
            return ns["_resolve_credit_skip"]
    raise AssertionError("_resolve_credit_skip not found in player.py")


class TestSegmentScraperMoviesAndMerging(unittest.TestCase):
    def test_movie_query_params_and_introdb_wins_when_richer(self):
        """Real-world tt22084616 payload: IntroDB.app has outro+post_credits, TheIntroDB has null end_ms."""
        seen_calls = []

        def fake_get(url, params=None, timeout=None):
            seen_calls.append((url, dict(params or {})))
            if "introdb.app" in url:
                return _FakeResponse({
                    "imdb_id": "tt22084616",
                    "media_type": "movie",
                    "is_movie": True,
                    "season": 0,
                    "episode": 0,
                    "intro": {
                        "start_sec": 0, "end_sec": 78.161,
                        "confidence": 1, "submission_count": 1,
                    },
                    "recap": None,
                    "outro": {
                        "start_sec": 8128.745, "end_sec": 8662.32,
                        "confidence": 1, "submission_count": 1,
                    },
                    "post_credits": {
                        "start_sec": 8662.32, "end_sec": 8700.567,
                        "confidence": 1, "submission_count": 1,
                    },
                })
            return _FakeResponse({
                "tvdb_id": 135896,
                "type": "movie",
                "intro": [{"start_ms": None, "end_ms": 77782}],
                "credits": [{"start_ms": 8240180, "end_ms": None}],
            })

        scraper = SegmentScraper("tt22084616", "969681", media_type="movie", request_get=fake_get)
        result = scraper.run_detailed()

        # Verify query params for movies
        by_url = {url: params for url, params in seen_calls}
        self.assertEqual(by_url["https://api.introdb.app/segments"], {"imdb_id": "tt22084616", "is_movie": "true"})
        self.assertEqual(by_url["https://api.theintrodb.org/v4/media"], {"imdb_id": "tt22084616", "tmdb_id": "969681"})

        # IntroDB.app had richer intro (explicit start + confidence) and richer credits (end + post_credits)
        self.assertEqual(result["intro"], (0.0, 78.161))
        self.assertEqual(result["credits"], 8128.745)
        self.assertEqual(result["credits_segments"], [(8128.745, 8662.32)])
        self.assertEqual(result["post_credits"], (8662.32, 8700.567))

    def test_theintrodb_wins_when_introdb_missing_or_less_enriched(self):
        """When IntroDB.app misses a movie or has only start, TheIntroDB's richer credits/intro win."""
        def fake_get(url, params=None, timeout=None):
            if "introdb.app" in url:
                return _FakeResponse({
                    "intro": None,
                    "recap": None,
                    "outro": {"start_sec": 8918.0, "end_sec": None},
                    "post_credits": None,
                })
            return _FakeResponse({
                "type": "movie",
                "intro": [{"start_ms": None, "end_ms": 77782}],
                "credits": [{"start_ms": 8918000, "end_ms": 9342000}],
            })

        scraper = SegmentScraper("tt10872600", "634649", media_type="movie", request_get=fake_get)
        result = scraper.run_detailed()

        # TheIntroDB null start_ms is treated as 0.0
        self.assertEqual(result["intro"], (0.0, 77.782))
        # TheIntroDB has start+end (score 2) vs IntroDB start-only (score 1)
        self.assertEqual(result["credits"], 8918.0)
        self.assertEqual(result["credits_segments"], [(8918.0, 9342.0)])
        self.assertIsNone(result["post_credits"])

    def test_cross_fills_missing_fields_from_both_sources(self):
        """Intro from IntroDB.app, recaps and credits from TheIntroDB, plus run() backwards compatibility."""
        def fake_get(url, params=None, timeout=None):
            if "introdb.app" in url:
                return _FakeResponse({
                    "intro": {"start_sec": 10.0, "end_sec": 45.0, "confidence": 0.9, "submission_count": 3},
                    "recap": None,
                    "outro": None,
                    "post_credits": None,
                })
            return _FakeResponse({
                "intro": [],
                "recap": [{"start_ms": 0, "end_ms": 9000}],
                "credits": [{"start_ms": 2400000, "end_ms": 2460000}],
            })

        scraper = SegmentScraper("tt0944947", "1399", season=1, episode=2, request_get=fake_get)
        intro, recaps, credits = scraper.run()
        self.assertEqual(intro, (10.0, 45.0))
        self.assertEqual(recaps, [(0.0, 9.0)])
        self.assertEqual(credits, 2400.0)

    def test_enriches_start_only_credits_with_other_source_end(self):
        primary = {
            "intro": None, "intro_explicit_start": False, "intro_confidence": 0.0, "intro_submissions": 0,
            "recaps": [], "credits": 8100.0, "credits_segments": [(8100.0, None)],
            "post_credits": (8600.0, 8650.0),
        }
        secondary = {
            "intro": None, "intro_explicit_start": False, "intro_confidence": 0.0, "intro_submissions": 0,
            "recaps": [], "credits": 8105.0, "credits_segments": [(8105.0, 8600.0)],
            "post_credits": None,
        }
        merged = _merge_results(primary, secondary)
        # Primary wins because it has post_credits (score 5 vs 2), and gets enriched with end=8600.0
        self.assertEqual(merged["credits_segments"], [(8100.0, 8600.0)])
        self.assertEqual(merged["post_credits"], (8600.0, 8650.0))


class TestResolveCreditSkip(unittest.TestCase):
    def setUp(self):
        self.resolve = _load_resolve_credit_skip()

    def test_explicit_post_credits_scene(self):
        target, action, label_id = self.resolve(8128.745, 8662.32, (8662.32, 8700.567), media_length=8710.0)
        self.assertEqual(action, "post_credits")
        self.assertEqual(label_id, 49025)
        self.assertAlmostEqual(target, 8662.32)

    def test_implicit_post_credits_when_credits_end_before_runtime(self):
        target, action, label_id = self.resolve(8918.0, 9342.0, None, media_length=9500.0)
        self.assertEqual(action, "post_credits")
        self.assertEqual(label_id, 49025)
        self.assertAlmostEqual(target, 9342.0)

    def test_skip_credits_when_credits_reach_runtime_end(self):
        target, action, label_id = self.resolve(6500.0, 6895.0, None, media_length=6900.0)
        self.assertEqual(action, "credits")
        self.assertEqual(label_id, 49024)
        self.assertAlmostEqual(target, 6895.0)

    def test_skip_credits_when_end_is_none(self):
        target, action, label_id = self.resolve(6500.0, None, None, media_length=6900.0)
        self.assertEqual(action, "credits")
        self.assertEqual(label_id, 49024)
        self.assertAlmostEqual(target, 6898.5)

    def test_target_clamped_to_duration_when_credit_start_near_eof(self):
        target, action, label_id = self.resolve(6899.5, None, None, media_length=6900.0)
        self.assertEqual(action, "credits")
        self.assertEqual(label_id, 49024)
        self.assertLessEqual(target, 6900.0)
        self.assertAlmostEqual(target, 6900.0)

    def test_the_paper_s1e6_trailing_logos_classify_as_credits(self):
        target, action, label_id = self.resolve(
            1795.63, 1849.26, None, 1860.0
        )
        self.assertEqual(action, 'credits')
        self.assertEqual(label_id, 49024)
        self.assertAlmostEqual(target, 1849.26)

    def test_explicit_post_credits_within_end_margin_still_triggers(self):
        target, action, label_id = self.resolve(
            1795.63, 1849.26, (1850.0, 1858.0), 1860.0
        )
        self.assertEqual(action, 'post_credits')
        self.assertEqual(label_id, 49025)
        self.assertAlmostEqual(target, 1850.0)

    def test_finish_credits_skip_advances_playlist_or_stops(self):
        import ast
        from unittest import mock
        player_path = os.path.join(REPO_ROOT, "addons", "plugin.video.umbrella", "resources", "lib", "modules", "player.py")
        with open(player_path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=player_path)
        fn_node = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "finish_credits_skip"
        )
        mod = ast.Module(body=[fn_node], type_ignores=[])
        ast.fix_missing_locations(mod)

        def _run_case(next_idx, adv_ret):
            player_window = mock.MagicMock()
            adv_mock = mock.MagicMock(return_value=adv_ret)
            xbmc_mock = mock.MagicMock()
            ns = {
                "playerWindow": player_window,
                "_next_playlist_index": mock.MagicMock(return_value=next_idx),
                "advance_playnext": adv_mock,
                "xbmc": xbmc_mock,
            }
            exec(compile(mod, player_path, "exec"), ns)
            ns["finish_credits_skip"]("plugin://test")
            player_window.setProperty.assert_called_once_with("umbrella.credits_skipped_path", "plugin://test")
            return adv_mock, xbmc_mock.Player.return_value.stop

        adv_mock, stop_mock = _run_case(next_idx=1, adv_ret=True)
        adv_mock.assert_called_once_with("plugin://test")
        stop_mock.assert_not_called()

        adv_mock, stop_mock = _run_case(next_idx=1, adv_ret=False)
        adv_mock.assert_called_once_with("plugin://test")
        stop_mock.assert_called_once()

        adv_mock, stop_mock = _run_case(next_idx=None, adv_ret=True)
        adv_mock.assert_not_called()
        stop_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
