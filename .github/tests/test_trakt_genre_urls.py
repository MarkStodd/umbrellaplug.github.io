# -*- coding: utf-8 -*-
import ast
from datetime import datetime
import os
import time
import types
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _extract_method(rel_path, method_name, extra_globals=None):
    path = os.path.join(REPO_ROOT, rel_path)
    with open(path, "r", encoding="utf-8") as fh:
        source = fh.read()
    tree = ast.parse(source, filename=path)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == method_name:
            mod_ast = ast.Module(body=[node], type_ignores=[])
            code = compile(mod_ast, path, "exec")
            ns = dict(extra_globals or {})
            exec(code, ns)
            return ns[method_name]
    raise AssertionError(f"{method_name} not found in {rel_path}")


class TestTraktGenreUrls(unittest.TestCase):
    def _make_target(self, rel_path, use_language=False, lang="en", traktlang="en",
                     cached_entry=(0, None), now=1000000.0, trakt_hours=24):
        captured = []

        def fake_cache_get(fn, hours, url, user, folderName):
            captured.append((hours, url))
            return []

        def fake_cache_existing_with_date(fn, url, user, folderName):
            return cached_entry

        fake_cache = types.SimpleNamespace(
            get=fake_cache_get,
            cache_existing_with_date=fake_cache_existing_with_date,
        )
        fake_time = types.SimpleNamespace(time=lambda: now)
        extra = {"cache": fake_cache, "time": fake_time, "datetime": datetime}

        get_helper = _extract_method(rel_path, "_get_trakt_genre_list", extra)
        trakt_genre_list = _extract_method(rel_path, "trakt_genre_list", extra)
        trakt_genre_list_decade = _extract_method(rel_path, "trakt_genre_list_decade", extra)

        lang_q = f"&languages={traktlang if 'tvshows' in rel_path else lang}" if use_language else ""
        media = "shows" if "tvshows" in rel_path else "movies"

        obj = types.SimpleNamespace(
            lang=lang,
            traktlang=traktlang,
            trakt_hours=trakt_hours,
            trakt_user="user",
            list=[],
            trakttrending_link=f"https://api.trakt.tv/{media}/trending?limit=20&page=1{lang_q}",
            traktpopular_link=f"https://api.trakt.tv/{media}/popular?limit=20&page=1{lang_q}",
            traktmostplayed_link=f"https://api.trakt.tv/{media}/played/weekly?limit=20&page=1{lang_q}",
            traktmostwatched_link=f"https://api.trakt.tv/{media}/watched/weekly?limit=20&page=1{lang_q}",
            traktanticipated_link=f"https://api.trakt.tv/{media}/anticipated?limit=20&page=1",
            trakt_list=object(),
            worker=lambda: None,
            movieDirectory=lambda *a, **kw: None,
            tvshowDirectory=lambda *a, **kw: None,
        )
        obj._get_trakt_genre_list = types.MethodType(get_helper, obj)
        obj.trakt_genre_list = types.MethodType(trakt_genre_list, obj)
        obj.trakt_genre_list_decade = types.MethodType(trakt_genre_list_decade, obj)
        return obj, captured

    def test_movies_popular_holiday_no_uselang(self):
        obj, captured = self._make_target("addons/plugin.video.umbrella/resources/lib/menus/movies.py", use_language=False)
        obj.trakt_genre_list(listType="popular", genre="Holiday", url="holiday", folderName="Popular Holiday Movies")
        self.assertEqual(len(captured), 1)
        hours, url = captured[0]
        self.assertEqual(hours, 24)
        self.assertEqual(
            url,
            "https://api.trakt.tv/movies/popular?limit=20&page=1&genres=holiday&languages=en",
        )
        self.assertNotIn("&language=", url)

    def test_movies_popular_holiday_with_uselang_no_duplicate(self):
        obj, captured = self._make_target("addons/plugin.video.umbrella/resources/lib/menus/movies.py", use_language=True)
        obj.trakt_genre_list(listType="popular", genre="Holiday", url="holiday", folderName="Popular Holiday Movies")
        self.assertEqual(len(captured), 1)
        _, url = captured[0]
        self.assertEqual(url.count("languages="), 1)
        self.assertEqual(
            url,
            "https://api.trakt.tv/movies/popular?limit=20&page=1&languages=en&genres=holiday",
        )

    def test_movies_decade_clamps_current_year_and_no_duplicate_languages(self):
        obj, captured = self._make_target("addons/plugin.video.umbrella/resources/lib/menus/movies.py", use_language=True)
        obj.trakt_genre_list_decade(decade="2020-2029", listType="popular", genre="Holiday", url="holiday", folderName="Popular Holiday Movies")
        self.assertEqual(len(captured), 1)
        _, url = captured[0]
        self.assertEqual(url.count("languages="), 1)
        cur_year = datetime.today().year
        expected_years = f"2020-{min(2029, cur_year)}"
        self.assertIn(f"&genres=holiday&years={expected_years}", url)

    def test_tvshows_uses_traktlang_not_tmdb_lang(self):
        obj, captured = self._make_target(
            "addons/plugin.video.umbrella/resources/lib/menus/tvshows.py",
            use_language=False,
            lang="ar-SA",
            traktlang="ar",
        )
        obj.trakt_genre_list(listType="popular", genre="Holiday", url="holiday", folderName="Popular Holiday TV Shows")
        self.assertEqual(len(captured), 1)
        _, url = captured[0]
        self.assertEqual(
            url,
            "https://api.trakt.tv/shows/popular?limit=20&page=1&genres=holiday&languages=ar,en",
        )
        self.assertNotIn("ar-SA", url)
        self.assertNotIn("&language=", url)

    def test_tvshows_anticipated_gets_languages(self):
        obj, captured = self._make_target(
            "addons/plugin.video.umbrella/resources/lib/menus/tvshows.py",
            use_language=True,
            lang="en",
            traktlang="en",
        )
        obj.trakt_genre_list(listType="anticipated", genre="Holiday", url="holiday", folderName="Anticipated Holiday TV Shows")
        self.assertEqual(len(captured), 1)
        _, url = captured[0]
        self.assertEqual(
            url,
            "https://api.trakt.tv/shows/anticipated?limit=20&page=1&genres=holiday&languages=en",
        )

    def test_trending_normal_list_uses_1h_ttl(self):
        now = 1000000.0
        cached_items = [{"title": f"M{i}"} for i in range(6)]

        # 45 minutes old -> cache hit (no fresh fetch)
        obj, captured = self._make_target(
            "addons/plugin.video.umbrella/resources/lib/menus/movies.py",
            cached_entry=(int(now - 45 * 60), cached_items),
            now=now,
        )
        res = obj.trakt_genre_list(listType="trending", genre="Holiday", url="holiday", folderName="Trending Holiday Movies")
        self.assertEqual(len(captured), 0)
        self.assertEqual(len(res), 6)

        # 65 minutes old -> expired, forces fresh fetch (duration=0)
        obj2, captured2 = self._make_target(
            "addons/plugin.video.umbrella/resources/lib/menus/movies.py",
            cached_entry=(int(now - 65 * 60), cached_items),
            now=now,
        )
        obj2.trakt_genre_list(listType="trending", genre="Holiday", url="holiday", folderName="Trending Holiday Movies")
        self.assertEqual(len(captured2), 1)
        self.assertEqual(captured2[0][0], 0)

    def test_trending_sparse_list_uses_15m_ttl(self):
        now = 1000000.0
        sparse_items = [{"title": "Only One"}]

        # 10 minutes old -> cache hit
        obj, captured = self._make_target(
            "addons/plugin.video.umbrella/resources/lib/menus/movies.py",
            cached_entry=(int(now - 10 * 60), sparse_items),
            now=now,
        )
        res = obj.trakt_genre_list(listType="trending", genre="Holiday", url="holiday", folderName="Trending Holiday Movies")
        self.assertEqual(len(captured), 0)
        self.assertEqual(len(res), 1)

        # 20 minutes old -> expired (0.25h = 15m), forces fresh fetch
        obj2, captured2 = self._make_target(
            "addons/plugin.video.umbrella/resources/lib/menus/movies.py",
            cached_entry=(int(now - 20 * 60), sparse_items),
            now=now,
        )
        obj2.trakt_genre_list(listType="trending", genre="Holiday", url="holiday", folderName="Trending Holiday Movies")
        self.assertEqual(len(captured2), 1)
        self.assertEqual(captured2[0][0], 0)

    def test_navigator_dynamic_decades(self):
        fn = _extract_method(
            "addons/plugin.video.umbrella/resources/lib/menus/navigator.py",
            "_trakt_decades",
            {"datetime": datetime},
        )
        d2026 = fn(2026)
        self.assertEqual(d2026[0], "2020-2029")
        self.assertEqual(d2026[-1], "1930-1939")
        self.assertEqual(len(d2026), 10)

        d2030 = fn(2030)
        self.assertEqual(d2030[0], "2030-2039")
        self.assertEqual(d2030[-1], "1930-1939")
        self.assertEqual(len(d2030), 11)


if __name__ == "__main__":
    unittest.main()
