# -*- coding: utf-8 -*-
import ast
from datetime import datetime, timedelta
import importlib.util
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OMEGA_PLUGIN = os.path.join(REPO_ROOT, "addons", "plugin.video.umbrella")


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestMetacacheBulkFetch(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "metacache.db")
        self._saved = {k: sys.modules.get(k) for k in (
            "resources",
            "resources.lib",
            "resources.lib.modules",
            "resources.lib.modules.control",
            "resources.lib.modules.lazy_modules",
            "resources.lib.modules.log_utils",
            "resources.lib.database",
            "resources.lib.database.cache",
        )}
        for pkg in ("resources", "resources.lib", "resources.lib.modules", "resources.lib.database"):
            sys.modules[pkg] = types.ModuleType(pkg)

        ctrl = types.ModuleType("resources.lib.modules.control")
        ctrl.existsPath = os.path.exists
        ctrl.dataPath = self.tmpdir.name
        ctrl.makeFile = lambda p: os.makedirs(p, exist_ok=True)
        ctrl.metacacheFile = self.db_path
        ctrl.setting = lambda *a, **kw: ""
        sys.modules["resources.lib.modules.control"] = ctrl

        lazy = types.ModuleType("resources.lib.modules.lazy_modules")
        lazy.trakt = types.SimpleNamespace(getTraktIndicatorsInfo=lambda: False)
        lazy.simkl = types.SimpleNamespace(getSimKLIndicatorsInfo=lambda: False)
        lazy.customtrakt = types.SimpleNamespace()
        sys.modules["resources.lib.modules.lazy_modules"] = lazy

        log_mod = types.ModuleType("resources.lib.modules.log_utils")
        log_mod.error = lambda *a, **kw: None
        sys.modules["resources.lib.modules.log_utils"] = log_mod

        cache_mod = types.ModuleType("resources.lib.database.cache")
        import json
        from ast import literal_eval
        prefix = "__UMBRELLA_JSON__:"
        cache_mod.encode_value = lambda obj: prefix + json.dumps(obj, separators=(",", ":"))
        cache_mod.decode_value = lambda raw: json.loads(raw[len(prefix):]) if isinstance(raw, str) and raw.startswith(prefix) else literal_eval(raw)
        sys.modules["resources.lib.database.cache"] = cache_mod

        self.metacache = _load_module(
            "metacache_test_mod",
            os.path.join(OMEGA_PLUGIN, "resources", "lib", "database", "metacache.py"),
        )

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        self.tmpdir.cleanup()

    def test_bulk_fetch_preserves_three_tier_precedence_and_avoids_per_item_queries(self):
        self.metacache.insert([
            {"imdb": "tt0001", "tmdb": "101", "tvdb": "201", "item": {"title": "Show A (TVDb 201)", "mediatype": "movie"}},
            {"imdb": "tt0001", "tmdb": "102", "tvdb": "202", "item": {"title": "Show A (TVDb 202)", "mediatype": "movie"}},
            {"imdb": "tt0002", "tmdb": "103", "tvdb": "", "item": {"title": "Movie IMDb+TMDb", "mediatype": "movie"}},
            {"imdb": "", "tmdb": "104", "tvdb": "", "item": {"title": "TMDb Only", "mediatype": "movie"}},
            {"imdb": "", "tmdb": "", "tvdb": "205", "item": {"title": "TVDb Only", "mediatype": "movie"}},
        ])

        items = [
            {"imdb": "tt0001", "tmdb": "", "tvdb": "202"},       # Tier 1: imdb+tvdb -> 202
            {"imdb": "tt0002", "tmdb": "103", "tvdb": "999"},    # Tier 2: imdb+tmdb -> Movie IMDb+TMDb
            {"imdb": "", "tmdb": "104", "tvdb": ""},             # Tier 3: tmdb only
            {"imdb": "", "tmdb": "", "tvdb": "205"},             # Tier 3: tvdb only
            {"imdb": "tt9999", "tmdb": "9999", "tvdb": "9999"},  # Cache miss
        ] + [{"imdb": "tt_miss_%d" % n, "tmdb": str(5000 + n), "tvdb": str(6000 + n)} for n in range(20)]

        select_count = [0]
        orig_get_cur = self.metacache.get_connection_cursor

        class _CountingCursor:
            def __init__(self, real):
                self._real = real

            def execute(self, sql, *args, **kwargs):
                if "FROM meta WHERE" in sql:
                    select_count[0] += 1
                return self._real.execute(sql, *args, **kwargs)

            def __getattr__(self, name):
                return getattr(self._real, name)

        self.metacache.get_connection_cursor = lambda con: _CountingCursor(orig_get_cur(con))
        try:
            res = self.metacache.fetch(items)
        finally:
            self.metacache.get_connection_cursor = orig_get_cur

        self.assertEqual(res[0]["title"], "Show A (TVDb 202)")
        self.assertTrue(res[0]["metacache"])
        self.assertEqual(res[1]["title"], "Movie IMDb+TMDb")
        self.assertTrue(res[1]["metacache"])
        self.assertEqual(res[2]["title"], "TMDb Only")
        self.assertTrue(res[2]["metacache"])
        self.assertEqual(res[3]["title"], "TVDb Only")
        self.assertTrue(res[3]["metacache"])
        self.assertNotIn("metacache", res[4])
        # 25 items must execute at most 3 indexed bulk SELECTs (imdb, tmdb, tvdb), never 25-75
        self.assertLessEqual(select_count[0], 3)


class TestControlSetInfoOptimization(unittest.TestCase):
    def _build_set_info_ns(self, kodi_ver=21):
        with open(os.path.join(OMEGA_PLUGIN, "resources", "lib", "modules", "control.py"), "r", encoding="utf-8") as fh:
            src = fh.read()
        tree = ast.parse(src)
        funcs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        actor_calls = []

        class _FakeActor:
            def __init__(self, name="", role="", thumbnail=""):
                actor_calls.append((name, role, thumbnail))

        ns = {
            "_set_info_kodi_ver": kodi_ver,
            "getKodiVersion": lambda: kodi_ver,
            "xbmc": types.SimpleNamespace(Actor=_FakeActor),
            "metadataClean": lambda m: dict(m),
        }
        for fn in ("convert_type", "to_list", "set_info"):
            mod_ast = ast.Module(body=[funcs[fn]], type_ignores=[])
            exec(compile(mod_ast, "control.py", "exec"), ns)
        return ns["set_info"], actor_calls

    def test_skips_empty_setters_and_preserves_zero_season_episode_and_caps_cast(self):
        set_info, actor_calls = self._build_set_info_ns(kodi_ver=21)

        class _FakeTag:
            def __init__(self):
                self.calls = []

            def __getattr__(self, name):
                def _rec(*args):
                    self.calls.append((name, args))
                return _rec

        class _FakeItem:
            def __init__(self):
                self.tag = _FakeTag()
                self.props = {}

            def getVideoInfoTag(self):
                return self.tag

            def getLabel(self):
                return "Fallback Label"

            def setProperty(self, k, v):
                self.props[k] = v

        # 1. Minimal meta: empty/zero fields must not trigger SWIG calls
        item1 = _FakeItem()
        set_info(item1, {"title": "Sparse", "mediatype": "movie", "playcount": 0, "year": 0, "genre": []})
        called_names = [c[0] for c in item1.tag.calls]
        self.assertEqual(called_names, ["setMediaType", "setTitle"])

        # 2. Specials episode=0, season=0 must still be set
        item2 = _FakeItem()
        set_info(item2, {"title": "Special", "mediatype": "episode", "season": 0, "episode": 0})
        self.assertIn(("setSeason", (0,)), item2.tag.calls)
        self.assertIn(("setEpisode", (0,)), item2.tag.calls)

        # 3. Widget skips setCast completely; browse menu caps at 25 actors
        big_cast = [{"name": "Actor %d" % i, "role": "Role %d" % i, "thumbnail": ""} for i in range(50)]
        item_w = _FakeItem()
        set_info(item_w, {"title": "W", "mediatype": "movie", "castandart": big_cast}, is_widget=True)
        self.assertEqual(len(actor_calls), 0)
        self.assertNotIn("setCast", [c[0] for c in item_w.tag.calls])

        item_m = _FakeItem()
        set_info(item_m, {"title": "M", "mediatype": "movie", "castandart": big_cast}, is_widget=False)
        self.assertEqual(len(actor_calls), 25)
        self.assertIn("setCast", [c[0] for c in item_m.tag.calls])


class TestSourcesAndProviderscacheHardening(unittest.TestCase):
    def test_providerscache_dict_rows_flag_and_rel_src_pruning(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db_path = os.path.join(tmpdir.name, "providers.db")

        saved = {k: sys.modules.get(k) for k in (
            "resources", "resources.lib", "resources.lib.modules", "resources.lib.modules.control",
            "resources.lib.database", "resources.lib.database.cache",
        )}
        for pkg in ("resources", "resources.lib", "resources.lib.modules", "resources.lib.database"):
            sys.modules[pkg] = types.ModuleType(pkg)

        ctrl = types.ModuleType("resources.lib.modules.control")
        ctrl.existsPath = os.path.exists
        ctrl.dataPath = tmpdir.name
        ctrl.makeFile = lambda p: os.makedirs(p, exist_ok=True)
        ctrl.providercacheFile = db_path
        sys.modules["resources.lib.modules.control"] = ctrl

        cache_mod = types.ModuleType("resources.lib.database.cache")
        import json
        from ast import literal_eval
        prefix = "__UMBRELLA_JSON__:"
        cache_mod.encode_value = lambda obj: prefix + json.dumps(obj, separators=(",", ":"))
        cache_mod.decode_value = lambda raw: json.loads(raw[len(prefix):]) if isinstance(raw, str) and raw.startswith(prefix) else literal_eval(raw)
        sys.modules["resources.lib.database.cache"] = cache_mod

        try:
            pc = _load_module(
                "providerscache_test_mod",
                os.path.join(OMEGA_PLUGIN, "resources", "lib", "database", "providerscache.py"),
            )
            con_tuple = pc.get_connection(dict_rows=False)
            try:
                con_tuple.execute("CREATE TABLE rel_src (source TEXT, imdb_id TEXT, season TEXT, episode TEXT, hosts TEXT, added TEXT)")
                now = datetime.now()
                old_ts = (now - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S.%f")
                fresh_ts = (now - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S.%f")
                con_tuple.execute("INSERT INTO rel_src VALUES (?, ?, ?, ?, ?, ?)", ("s1", "tt1", "", "", cache_mod.encode_value([{"a": 1}]), old_ts))
                con_tuple.execute("INSERT INTO rel_src VALUES (?, ?, ?, ?, ?, ?)", ("s2", "tt2", "", "", repr([{"b": 2}]), fresh_ts))
                con_tuple.commit()
                row_tuple = con_tuple.execute("SELECT * FROM rel_src WHERE source='s1'").fetchone()
                self.assertIsInstance(row_tuple, tuple)
                self.assertEqual(cache_mod.decode_value(row_tuple[4]), [{"a": 1}])
                row_legacy = con_tuple.execute("SELECT * FROM rel_src WHERE source='s2'").fetchone()
                self.assertEqual(cache_mod.decode_value(row_legacy[4]), [{"b": 2}])
                # ISO-date pruning removes 20-day-old row and keeps 2-day-old row
                cutoff = (now - timedelta(days=14)).strftime("%Y-%m-%d %H:%M:%S")
                con_tuple.execute("DELETE FROM rel_src WHERE added < ?", (cutoff,))
                con_tuple.commit()
                remaining = con_tuple.execute("SELECT source FROM rel_src").fetchall()
                self.assertEqual(remaining, [("s2",)])
            finally:
                con_tuple.close()

            con_dict = pc.get_connection(dict_rows=True)
            try:
                row_dict = con_dict.execute("SELECT source FROM rel_src").fetchone()
                self.assertIsInstance(row_dict, dict)
                self.assertEqual(row_dict["source"], "s2")
            finally:
                con_dict.close()
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def test_opensubs_uses_lazy_session_no_raw_requests(self):
        with open(os.path.join(OMEGA_PLUGIN, "resources", "lib", "modules", "opensubs.py"), "r", encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("LazySession()", src)
        self.assertNotIn("requests.get(", src)
        self.assertNotIn("requests.post(", src)


class TestCacheAndTraktsyncCodecs(unittest.TestCase):
    def test_cache_and_traktsync_decode_fork_upstream_and_legacy_formats(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)

        saved = {k: sys.modules.get(k) for k in (
            "xbmc", "xbmcvfs", "resources", "resources.lib",
            "resources.lib.modules", "resources.lib.modules.control",
            "resources.lib.modules.cleandate",
        )}
        for pkg in ("resources", "resources.lib", "resources.lib.modules"):
            sys.modules[pkg] = types.ModuleType(pkg)
        sys.modules["xbmc"] = types.ModuleType("xbmc")
        sys.modules["xbmcvfs"] = types.ModuleType("xbmcvfs")
        sys.modules["resources.lib.modules.cleandate"] = types.ModuleType("resources.lib.modules.cleandate")

        ctrl = types.ModuleType("resources.lib.modules.control")
        ctrl.existsPath = os.path.exists
        ctrl.dataPath = tmpdir.name
        ctrl.makeFile = lambda p: os.makedirs(p, exist_ok=True)
        ctrl.cacheFile = os.path.join(tmpdir.name, "cache.db")
        ctrl.traktSyncFile = os.path.join(tmpdir.name, "traktsync.db")
        ctrl.setting = lambda k: ""
        sys.modules["resources.lib.modules.control"] = ctrl

        try:
            cache_mod = _load_module(
                "cache_codec_test_mod",
                os.path.join(OMEGA_PLUGIN, "resources", "lib", "database", "cache.py"),
            )
            ts_mod = _load_module(
                "traktsync_codec_test_mod",
                os.path.join(OMEGA_PLUGIN, "resources", "lib", "database", "traktsync.py"),
            )

            self.assertEqual(cache_mod._JSON_PREFIX, "__UMBRELLA_JSON__:")
            self.assertEqual(ts_mod._JSON_PREFIX, "__UMBRELLA_JSON__:")

            sample = {"title": "Test", "ids": [1, 2, 3], "ok": True}
            enc = cache_mod.encode_value(sample)
            self.assertTrue(enc.startswith("__UMBRELLA_JSON__:"))
            self.assertEqual(cache_mod.decode_value(enc), sample)
            self.assertEqual(cache_mod.decode_value('json:{"title":"Test","ids":[1,2,3],"ok":true}'), sample)
            self.assertEqual(cache_mod.decode_value(repr(sample)), sample)

            shows_blob = [({"trakt": "1", "imdb": "tt1"}, 10, {1: [(1, 1), (1, 2)]})]
            enc_shows = ts_mod.encode_value(shows_blob)
            self.assertTrue(enc_shows.startswith("__UMBRELLA_TS_SHOWS__:"))
            self.assertEqual(ts_mod.decode_value(enc_shows), shows_blob)
            self.assertEqual(ts_mod.decode_value('json:["tt1","tt2"]'), ["tt1", "tt2"])
            self.assertEqual(ts_mod.decode_value(repr(shows_blob)), shows_blob)
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v


if __name__ == "__main__":
    unittest.main()
