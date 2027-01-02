# -*- coding: utf-8 -*-
import ast
import importlib.util
import os
import re
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from kodi_stubs import IsolatedKodiTestCase
import xml.etree.ElementTree as ET
import zipfile

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OMEGA_PLUGIN = os.path.join(REPO_ROOT, "addons", "plugin.video.umbrella")


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestSearchHistory(IsolatedKodiTestCase):
    def setUp(self):
        super().setUp()
        self.sh = _load_module(
            "search_history",
            os.path.join(OMEGA_PLUGIN, "resources", "lib", "modules", "search_history.py"),
        )
        self.con = sqlite3.connect(":memory:")
        self.cur = self.con.cursor()

    def tearDown(self):
        super().tearDown()
        self.con.close()

    def test_migration_and_move_on_research(self):
        # Legacy schema without searched_at column
        self.cur.execute("CREATE TABLE movies (ID Integer PRIMARY KEY AUTOINCREMENT, term)")
        self.cur.execute("INSERT INTO movies (term) VALUES ('The Matrix')")
        self.cur.execute("INSERT INTO movies (term) VALUES ('Alien')")
        self.cur.execute("INSERT INTO movies (term) VALUES ('Alien')")  # legacy duplicate
        self.con.commit()

        # Re-search 'Alien' -> updates searched_at and removes duplicate
        self.sh.upsert_term(self.cur, "movies", "Alien", now_ts=1735400000)
        self.sh.upsert_term(self.cur, "movies", "Batman", now_ts=1735500000)
        self.con.commit()

        # Alphabetical ignores leading 'The '
        alpha = self.sh.fetch_display_entries(self.cur, "movies", sort_mode="0", date_headers=False)
        self.assertEqual([t for _, _, t in alpha], ["Alien", "Batman", "The Matrix"])

        # Most Recent with date headers puts Batman first, Alien second, legacy Matrix under Earlier
        recent = self.sh.fetch_display_entries(
            self.cur, "movies", sort_mode="1", date_headers=True, date_fmt="%Y-%m-%d"
        )
        kinds_terms = [(k, lbl) for k, lbl, _ in recent]
        self.assertEqual(kinds_terms[0][0], "header")
        self.assertEqual(kinds_terms[1], ("term", "Batman"))
        self.assertEqual(kinds_terms[2][0], "header")
        self.assertEqual(kinds_terms[3], ("term", "Alien"))
        self.assertEqual(kinds_terms[4], ("header", "Earlier"))
        self.assertEqual(kinds_terms[5], ("term", "The Matrix"))

    def test_case_insensitive_upsert_and_combined_table(self):
        self.sh.upsert_term(self.cur, "combined", "batman", now_ts=1735400000)
        self.sh.upsert_term(self.cur, "combined", "BATMAN", now_ts=1735400010)
        self.sh.upsert_term(self.cur, "combined", "Batman", now_ts=1735500000)
        self.con.commit()

        rows = self.cur.execute("SELECT term, searched_at FROM combined").fetchall()
        self.assertEqual(rows, [("Batman", 1735500000)])

        # Legacy case-variant duplicates already in table also collapse cleanly on read.
        self.cur.execute("INSERT INTO combined (term, searched_at) VALUES ('batman', 1735400000)")
        self.con.commit()
        entries = self.sh.fetch_display_entries(self.cur, "combined", sort_mode="1", date_headers=False)
        self.assertEqual([t for _, _, t in entries], ["Batman"])


class TestSubtitleSrtParser(IsolatedKodiTestCase):
    def _load_subtitles_cls(self):
        # Load regexes and static methods directly via AST/exec to avoid Kodi module imports.
        player_path = os.path.join(OMEGA_PLUGIN, "resources", "lib", "modules", "player.py")
        with open(player_path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=player_path)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "Subtitles":
                ns = {"re": re}
                body = []
                for item in node.body:
                    if isinstance(item, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id in ("_SUB_CREDIT_RE", "_SRT_TIME_RE")
                        for t in item.targets
                    ):
                        body.append(item)
                    elif isinstance(item, ast.FunctionDef) and item.name in (
                        "_extract_playnext_from_srt_text",
                        "_read_srt_text",
                    ):
                        body.append(item)
                cls_node = ast.ClassDef(
                    name="Subtitles", bases=[], keywords=[], body=body, decorator_list=[]
                )
                mod = ast.fix_missing_locations(ast.Module(body=[cls_node], type_ignores=[]))
                exec(compile(mod, player_path, "exec"), ns)
                return ns["Subtitles"]
        raise AssertionError("Subtitles class not found")

    def test_skips_watermarks_and_credits(self):
        Subtitles = self._load_subtitles_cls()
        srt = """1
00:40:10,000 --> 00:40:15,000
Let's go home.

2
00:41:50,000 --> 00:41:55,000
Synced by OpenSubtitles.org

3
00:41:56,000 --> 00:41:59,000
Visit https://example.com for more subtitles
"""
        # Media length 42:00 (2520s), last real dialogue ends at 40:15 (2415s) -> 105s remaining
        self.assertEqual(Subtitles._extract_playnext_from_srt_text(srt, 2520), 105)

    def test_rejects_out_of_range(self):
        Subtitles = self._load_subtitles_cls()
        srt = """1
00:10:00,000 --> 00:10:05,000
Early line.
"""
        self.assertIsNone(Subtitles._extract_playnext_from_srt_text(srt, 2520))  # > 600s remaining
        self.assertIsNone(Subtitles._extract_playnext_from_srt_text(srt, 300))   # < 0s remaining

    def test_read_srt_text_cp1252_and_utf8_bom(self):
        Subtitles = self._load_subtitles_cls()
        with tempfile.TemporaryDirectory() as tmp:
            cp1252_path = os.path.join(tmp, "ansi.srt")
            # Smart quotes + accented characters encoded as Windows-1252 (invalid UTF-8)
            raw_cp1252 = "1\r\n00:40:10,000 --> 00:40:15,000\r\n\u201cCaf\u00e9 \u2014 let\u2019s go!\u201d\r\n".encode("cp1252")
            with open(cp1252_path, "wb") as fh:
                fh.write(raw_cp1252)
            decoded = Subtitles._read_srt_text(cp1252_path)
            self.assertIn("Caf\u00e9", decoded)
            self.assertEqual(Subtitles._extract_playnext_from_srt_text(decoded, 2520), 105)

            bom_path = os.path.join(tmp, "bom.srt")
            with open(bom_path, "wb") as fh:
                fh.write("\ufeff1\n00:40:10,000 --> 00:40:15,000\nHello\n".encode("utf-8"))
            decoded_bom = Subtitles._read_srt_text(bom_path)
            self.assertFalse(decoded_bom.startswith("\ufeff"))
            self.assertEqual(Subtitles._extract_playnext_from_srt_text(decoded_bom, 2520), 105)


class TestTraktQueueCausalOrdering(IsolatedKodiTestCase):
    def setUp(self):
        super().setUp()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "traktqueue.db")
        self._saved_modules = {
            k: sys.modules.get(k)
            for k in (
                "resources",
                "resources.lib",
                "resources.lib.modules",
                "resources.lib.modules.control",
                "resources.lib.modules.log_utils",
                "resources.lib.modules.trakt",
                "resources.lib.database",
                "resources.lib.database.traktsync",
            )
        }

        pkg_res = types.ModuleType("resources")
        pkg_lib = types.ModuleType("resources.lib")
        pkg_mod = types.ModuleType("resources.lib.modules")
        pkg_db = types.ModuleType("resources.lib.database")

        ctrl = types.ModuleType("resources.lib.modules.control")
        ctrl.dataPath = self.tmpdir.name
        ctrl.existsPath = os.path.exists
        ctrl.makeFile = lambda p: os.makedirs(p, exist_ok=True)
        ctrl.joinPath = os.path.join
        ctrl.setting = lambda k: "false"
        ctrl.notification = lambda *a, **kw: None
        ctrl.trigger_widget_refresh = lambda *a, **kw: None
        ctrl.condVisibility = lambda *a, **kw: False
        ctrl.homeWindow = types.SimpleNamespace(
            getProperty=lambda k: "", setProperty=lambda k, v: None, clearProperty=lambda k: None
        )

        log_utils = types.ModuleType("resources.lib.modules.log_utils")
        log_utils.LOGDEBUG = 0
        log_utils.LOGWARNING = 1
        log_utils.log = lambda *a, **kw: None
        log_utils.error = lambda *a, **kw: None

        self.posted_batches = []
        self.fail_first_batch = False

        trakt_mod = types.ModuleType("resources.lib.modules.trakt")
        trakt_mod.getTraktCredentialsInfo = lambda: True
        trakt_mod.isReadOnly = lambda: False

        traktsync_mod = types.ModuleType("resources.lib.database.traktsync")
        traktsync_mod.delete_season_indicators = lambda *a, **kw: None

        sys.modules["resources"] = pkg_res
        sys.modules["resources.lib"] = pkg_lib
        sys.modules["resources.lib.modules"] = pkg_mod
        sys.modules["resources.lib.modules.control"] = ctrl
        sys.modules["resources.lib.modules.log_utils"] = log_utils
        sys.modules["resources.lib.modules.trakt"] = trakt_mod
        sys.modules["resources.lib.database"] = pkg_db
        sys.modules["resources.lib.database.traktsync"] = traktsync_mod

        self.tq = _load_module(
            "trakt_queue_test",
            os.path.join(OMEGA_PLUGIN, "resources", "lib", "database", "trakt_queue.py"),
        )
        self.tq._POST_SPACING_SEC = 0.0
        self.tq._refresh_local_after_sync = lambda *a, **kw: None

    def tearDown(self):
        super().tearDown()
        for k, v in self._saved_modules.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        self.tmpdir.cleanup()

    def test_partial_id_barrier_and_backoff_prevents_leapfrog(self):
        # Row 1: watch S01E01 with both imdb + tvdb, but backed off into the future.
        # Row 2: unwatch S01E01 with ONLY tvdb (partial ID) — MUST be blocked by Row 1!
        # Row 3: watch S01E01 for a different show (imdb=tt999) — MUST still flush.
        con = self.tq._connect()
        now = time.time()
        con.execute(
            """INSERT INTO pending_writes
               (action, content_type, imdb, tvdb, tmdb, season, episode, progress, name, notify, created_at, updated_at, next_retry_at, attempts)
               VALUES (?, ?, ?, ?, '', ?, ?, 0, '', 0, ?, ?, ?, 1)""",
            ("watch", "episode", "tt111", "1001", 1, 1, now - 10, now - 10, now + 300),
        )
        con.execute(
            """INSERT INTO pending_writes
               (action, content_type, imdb, tvdb, tmdb, season, episode, progress, name, notify, created_at, updated_at, next_retry_at, attempts)
               VALUES (?, ?, ?, ?, '', ?, ?, 0, '', 0, ?, ?, 0, 0)""",
            ("unwatch", "episode", "", "1001", 1, 1, now - 5, now - 5),
        )
        con.execute(
            """INSERT INTO pending_writes
               (action, content_type, imdb, tvdb, tmdb, season, episode, progress, name, notify, created_at, updated_at, next_retry_at, attempts)
               VALUES (?, ?, ?, ?, '', ?, ?, 0, '', 0, ?, ?, 0, 0)""",
            ("watch", "episode", "tt999", "9009", 1, 1, now - 4, now - 4),
        )
        con.commit()
        con.close()

        sent = []
        self.tq._send_episode_batch = lambda trakt, action, imdb, tvdb, rows, monitor=None: (
            sent.append((action, imdb, tvdb, [(r["season"], r["episode"]) for r in rows])) or "ok"
        )

        res = self.tq.flush_pending(debounce_seconds=0)
        self.assertEqual(res["synced"], 1)
        self.assertEqual(sent, [("watch", "tt999", "9009", [(1, 1)])])
        # Both rows for show 1001 remain intact in queue
        remaining = self.tq._fetch_all_rows()
        self.assertEqual(len(remaining), 2)
        self.assertEqual([r["action"] for r in remaining], ["watch", "unwatch"])

    def test_transient_failure_blocks_later_same_show_op_in_same_flush(self):
        # Row 1: watch S01E01 (imdb=tt222, tvdb=2002) -> fails transiently ('retry')
        # Row 2: unwatch S01E01 (imdb=tt222, tvdb='') -> MUST NOT run in same flush
        con = self.tq._connect()
        now = time.time()
        con.execute(
            """INSERT INTO pending_writes
               (action, content_type, imdb, tvdb, tmdb, season, episode, progress, name, notify, created_at, updated_at, next_retry_at, attempts)
               VALUES (?, ?, ?, ?, '', ?, ?, 0, '', 0, ?, ?, 0, 0)""",
            ("watch", "episode", "tt222", "2002", 1, 1, now - 10, now - 10),
        )
        con.execute(
            """INSERT INTO pending_writes
               (action, content_type, imdb, tvdb, tmdb, season, episode, progress, name, notify, created_at, updated_at, next_retry_at, attempts)
               VALUES (?, ?, ?, ?, '', ?, ?, 0, '', 0, ?, ?, 0, 0)""",
            ("unwatch", "episode", "tt222", "", 1, 1, now - 5, now - 5),
        )
        con.commit()
        con.close()

        calls = []

        def fake_send(trakt, action, imdb, tvdb, rows, monitor=None):
            calls.append((action, imdb, tvdb))
            return "retry"

        self.tq._send_episode_batch = fake_send
        res = self.tq.flush_pending(debounce_seconds=0)
        self.assertEqual(res["synced"], 0)
        self.assertEqual(res["failed"], 1)
        # Only the first watch was attempted; the follow-up unwatch was blocked.
        self.assertEqual(calls, [("watch", "tt222", "2002")])


class TestRebuildRepo(IsolatedKodiTestCase):
    def setUp(self):
        super().setUp()
        self.rr = _load_module(
            "rebuild_repo",
            os.path.join(REPO_ROOT, ".github", "scripts", "rebuild_repo.py"),
        )

    def test_apply_version_suffix(self):
        self.assertEqual(self.rr.apply_version_suffix("6.8.04", ""), "6.8.04")
        self.assertEqual(self.rr.apply_version_suffix("6.8.04", ".4"), "6.8.04.4")
        self.assertEqual(self.rr.apply_version_suffix("6.8.04", "4"), "6.8.04.4")
        self.assertEqual(self.rr.apply_version_suffix("6.8.04.4", ".4"), "6.8.04.4")

    def test_resolve_fork_suffix_auto_resets_on_new_upstream_base(self):
        cfg = {"base_version": "6.8.04", "suffix": ".4", "default_new_base_suffix": ".1"}
        self.assertEqual(self.rr.resolve_fork_suffix("6.8.04", release_cfg=cfg), ".4")
        self.assertEqual(self.rr.resolve_fork_suffix("6.8.05", release_cfg=cfg), ".1")
        self.assertEqual(self.rr.resolve_fork_suffix("6.8.05", cli_suffix=".9", release_cfg=cfg), ".9")

    def test_patch_addon_xml_version_and_escaped_news(self):
        raw = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<addon id="plugin.video.umbrella" version="6.8.04">'
            b'<extension point="xbmc.addon.metadata">'
            b'<news>\n[B]Update - v6.8.04[/B]\n--Upstream note.\n</news>'
            b'</extension></addon>'
        )
        fork_notes = "[B]Update - v6.8.04.4[/B]\n--[Fix] Caching & WAL <hardening>."
        patched = self.rr.patch_addon_xml(raw, new_version="6.8.04.4", fork_news=fork_notes)
        root = ET.fromstring(patched)
        self.assertEqual(root.attrib["version"], "6.8.04.4")
        news_text = root.find(".//news").text
        self.assertIn("v6.8.04.4", news_text)
        self.assertIn("Caching & WAL <hardening>.", news_text)
        self.assertIn("Upstream note.", news_text)
        # Idempotent if applied twice
        patched_twice = self.rr.patch_addon_xml(patched, new_version="6.8.04.4", fork_news=fork_notes)
        self.assertEqual(patched_twice.count(b"v6.8.04.4"), patched.count(b"v6.8.04.4"))

    def test_prepend_changelog_and_zip_injection(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "plugin.video.umbrella")
            os.makedirs(src)
            with open(os.path.join(src, "addon.xml"), "wb") as fh:
                fh.write(
                    b'<addon id="plugin.video.umbrella" version="6.8.04">'
                    b'<extension point="xbmc.addon.metadata"><news>Upstream</news></extension></addon>'
                )
            with open(os.path.join(src, "changelog.txt"), "w", encoding="utf-8") as fh:
                fh.write("[B]Update - v6.8.04[/B]\n--Upstream\n")
            with open(os.path.join(src, "fullchangelog.txt"), "w", encoding="utf-8") as fh:
                fh.write("[B]Update - v6.8.04[/B]\n--Upstream full\n")
            zip_path = os.path.join(tmp, "out.zip")
            fork_cl = "[B]Update - v6.8.04.4[/B]\n--Fork & fix"
            self.rr.build_addon_zip(
                src, zip_path, target_version="6.8.04.4", fork_news=fork_cl, fork_changelog=fork_cl
            )
            with zipfile.ZipFile(zip_path) as zf:
                axml = zf.read("plugin.video.umbrella/addon.xml")
                cl = zf.read("plugin.video.umbrella/changelog.txt").decode("utf-8")
                fcl = zf.read("plugin.video.umbrella/fullchangelog.txt").decode("utf-8")
            self.assertEqual(ET.fromstring(axml).attrib["version"], "6.8.04.4")
            self.assertTrue(cl.startswith("[B]Update - v6.8.04.4[/B]"))
            self.assertIn("[B]Update - v6.8.04[/B]", cl)
            self.assertTrue(fcl.startswith("[B]Update - v6.8.04.4[/B]"))
            self.assertIn("[B]Update - v6.8.04[/B]", fcl)


if __name__ == "__main__":
    unittest.main()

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
from kodi_stubs import IsolatedKodiTestCase

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OMEGA_PLUGIN = os.path.join(REPO_ROOT, "addons", "plugin.video.umbrella")


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestMetacacheBulkFetch(IsolatedKodiTestCase):
    def setUp(self):
        super().setUp()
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
        super().tearDown()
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


class TestControlSetInfoOptimization(IsolatedKodiTestCase):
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


class TestSourcesAndProviderscacheHardening(IsolatedKodiTestCase):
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


class TestCacheAndTraktsyncCodecs(IsolatedKodiTestCase):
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

# -*- coding: utf-8 -*-
"""Regression tests for v6.8.06.15 technical review fixes."""

import collections
import hashlib
import importlib.util
import inspect
import json
import os
import pathlib
import re
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
from kodi_stubs import IsolatedKodiTestCase
import xml.etree.ElementTree as ET
import zipfile
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
ADDON_ROOT = os.path.join(REPO_ROOT, 'addons', 'plugin.video.umbrella')
if ADDON_ROOT not in sys.path:
	sys.path.insert(0, ADDON_ROOT)

from test_debrid_and_sources import _ensure_requests_stubs
_ensure_requests_stubs()


def _make_fake_window():
	props = {}

	class _Win:
		def getProperty(self, key):
			return props.get(key, '')

		def setProperty(self, key, val):
			props[key] = str(val)

		def clearProperty(self, key):
			props.pop(key, None)

	return _Win(), props


def _load_rebuild_repo():
	path = os.path.join(REPO_ROOT, '.github', 'scripts', 'rebuild_repo.py')
	spec = importlib.util.spec_from_file_location('rebuild_repo_under_test', path)
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod


class _IsolatedAddonTestCase(IsolatedKodiTestCase):
	"""Provide minimal Kodi stubs while keeping sys.modules & parent attrs clean."""

	def setUp(self):
		self._saved_modules = dict(sys.modules)
		self._saved_parent_attrs = []
		self.settings = {}
		self.home_window, self.home_props = _make_fake_window()
		self.player_window, self.player_props = _make_fake_window()

		xbmc = types.ModuleType('xbmc')
		xbmc.LOGDEBUG = 0
		xbmc.LOGINFO = 1
		xbmc.LOGWARNING = 2
		xbmc.LOGERROR = 3
		xbmc.sleep = lambda ms: None
		xbmc.log = lambda *a, **kw: None
		xbmc.executebuiltin = lambda *a, **kw: None
		xbmc.executeJSONRPC = lambda *a, **kw: '{}'
		xbmc.getCondVisibility = lambda c: False
		xbmc.getInfoLabel = lambda c: ''
		xbmc.getSkinDir = lambda: 'skin.estuary'
		xbmc.convertLanguage = lambda v, *a: str(v or '')[:2].lower()
		xbmc.getSupportedMedia = lambda kind: '.mkv|.mp4|.avi'
		xbmc.ISO_639_1 = 0
		xbmc.ISO_639_2 = 1

		class _FakeMonitor:
			def abortRequested(self):
				return False

			def waitForAbort(self, sec=-1):
				return False

		class _FakePlayer:
			def isPlaying(self):
				return False

			def isPlayingVideo(self):
				return False

			def getPlayingFile(self):
				return ''

		xbmc.Monitor = _FakeMonitor
		xbmc.Player = _FakePlayer
		xbmc.Keyboard = MagicMock()
		xbmc.PLAYLIST_VIDEO = 1
		xbmc.PLAYLIST_MUSIC = 0
		xbmc.PlayList = lambda *a: MagicMock()

		xbmcgui = types.ModuleType('xbmcgui')
		xbmcgui.Window = lambda *a, **kw: _make_fake_window()[0]
		xbmcgui.WindowXMLDialog = type('WindowXMLDialog', (), {})
		xbmcgui.Dialog = MagicMock()
		xbmcgui.DialogProgress = MagicMock()
		xbmcgui.DialogProgressBG = MagicMock()
		xbmcgui.ListItem = MagicMock()
		xbmcgui.INPUT_NUMERIC = 1
		xbmcgui.INPUT_ALPHANUM = 0
		xbmcgui.getCurrentWindowDialogId = lambda: 0
		xbmcgui.getCurrentWindowId = lambda: 10000

		self.fake_addon = MagicMock()
		self.fake_addon.getSetting = lambda k: self.settings.get(k, '')
		self.fake_addon.setSetting = lambda k, v: self.settings.__setitem__(k, str(v))
		self.fake_addon.getAddonInfo = lambda k: '6.8.06' if k == 'version' else '/tmp/umbrella'

		xbmcaddon = types.ModuleType('xbmcaddon')
		xbmcaddon.Addon = lambda *a, **kw: self.fake_addon

		xbmcplugin = MagicMock()
		xbmcvfs = types.ModuleType('xbmcvfs')
		xbmcvfs.translatePath = lambda p: p
		xbmcvfs.exists = os.path.exists
		xbmcvfs.mkdirs = lambda p: os.makedirs(p, exist_ok=True)
		xbmcvfs.mkdir = lambda p: os.makedirs(p, exist_ok=True)
		xbmcvfs.rmdir = lambda p: None
		xbmcvfs.delete = lambda p: None
		xbmcvfs.makeLegalFilename = lambda p: p
		xbmcvfs.listdir = lambda p: ([], [])
		xbmcvfs.File = MagicMock()

		for name, mod in (
			('xbmc', xbmc),
			('xbmcgui', xbmcgui),
			('xbmcaddon', xbmcaddon),
			('xbmcplugin', xbmcplugin),
			('xbmcvfs', xbmcvfs),
		):
			sys.modules[name] = mod

		self.xbmc = xbmc
		self.xbmcaddon = xbmcaddon

		# Clear cached resources.* modules so every test imports against our stubs.
		for name in list(sys.modules.keys()):
			if name == 'resources' or name.startswith('resources.'):
				sys.modules.pop(name, None)

	def tearDown(self):
		for parent, attr, existed, old_val in self._saved_parent_attrs:
			if existed:
				setattr(parent, attr, old_val)
			else:
				try:
					delattr(parent, attr)
				except AttributeError:
					pass
		sys.modules.clear()
		sys.modules.update(self._saved_modules)


class TestDebridReviewFixes(_IsolatedAddonTestCase):
	def test_realdebrid_dynamic_urls_delete_helpers_and_preresolve(self):
		from resources.lib.debrid import realdebrid as rd_mod
		self.settings['realdebrid.alternateapi'] = 'false'
		self.assertEqual(rd_mod._rest_base_url(), 'https://api.real-debrid.com/rest/1.0/')
		self.settings['realdebrid.alternateapi'] = 'true'
		self.assertEqual(rd_mod._rest_base_url(), 'https://app.real-debrid.com/rest/1.0/')

		rd = rd_mod.RealDebrid()
		rd.token = 'tok123'
		calls = []

		def fake_delete(url, timeout=15):
			calls.append(url)
			return MagicMock(status_code=500 if '/bad3?' in url else 204)

		with patch.object(rd_mod, 'session') as mock_sess, \
			patch.object(rd_mod, 'getLS', return_value='Remove %s'), \
			patch.object(rd_mod.control, 'yesnoDialog', return_value=True), \
			patch.object(rd, '_get', return_value={'id': 1}), \
			patch.object(rd_mod.control, 'notification'), \
			patch.object(rd_mod.control, 'refresh'), \
			patch.object(rd_mod.log_utils, 'log') as mock_log:
			mock_sess.delete.side_effect = fake_delete
			rd.delete_torrent('ok1')
			rd.delete_download('ok2', 'file.mkv')
			rd.delete_user_torrent('bad3', 'bad.mkv')

		self.assertEqual(len(calls), 3)
		for url in calls:
			self.assertIn('?auth_token=tok123', url)
			self.assertNotIn('&auth_token=', url)
		# Failed HTTP 500 logs a warning
		self.assertTrue(any('HTTP 500' in str(c) for c in mock_log.call_args_list))

		# resolve_magnet deletes torrent during preResolving even when store_to_cloud is True
		rd.store_to_cloud = True
		with patch.object(rd_mod.control, 'homeWindow', self.home_window), \
			patch.object(rd, 'rd_check_max'), \
			patch.object(rd, 'add_magnet', return_value='tid99'), \
			patch.object(rd, 'add_torrent_select', return_value=True), \
			patch.object(rd, 'user_cloud_info_check', return_value={
				'files': [{'id': 1, 'path': '/Movie.2026.mkv', 'bytes': 1000, 'selected': 1}],
				'links': ['https://rd/link'],
			}), \
			patch.object(rd, 'torrents_activeCount', return_value={'list': []}), \
			patch.object(rd, 'unrestrict_link', return_value='https://cdn.rd/movie.mkv'), \
			patch.object(rd, 'delete_torrent') as mock_del:
			self.home_window.setProperty('umbrella.preResolving', 'true')
			url = rd.resolve_magnet('magnet:?xt=urn:btih:abc', 'abc', None, None, 'Movie 2026')
			self.assertEqual(url, 'https://cdn.rd/movie.mkv')
			mock_del.assert_called_once_with('tid99')

	def test_premiumize_preresolve_and_retry_stale_flag(self):
		from resources.lib.debrid import premiumize as pm_mod
		pm = pm_mod.Premiumize()
		pm.token = 'pmtok'
		pm.store_to_cloud = True

		with patch.object(pm_mod, 'session') as mock_sess:
			mock_sess.post.return_value = MagicMock(text='{"status":"success"}')
			pm._post(pm_mod.transfer_directdl_url, {'src': 'magnet:?x'})
			self.assertTrue(mock_sess.post.call_args[1].get('retry_stale'))
			pm._post(pm_mod.transfer_create_url, {'src': 'magnet:?x'})
			self.assertFalse(mock_sess.post.call_args[1].get('retry_stale'))

		with patch.object(pm_mod.control, 'homeWindow', self.home_window), \
			patch.object(pm, '_post', return_value={'status': 'success', 'content': [
				{'path': 'Show.S01E01.mkv', 'link': 'https://cdn.pm/e1.mkv', 'size': 5000}
			]}), \
			patch.object(pm, 'create_transfer') as mock_create:
			self.home_window.setProperty('umbrella.preResolving', 'true')
			url = pm.resolve_magnet('magnet:?xt=urn:btih:def', 'def', '1', '1', 'Pilot')
			self.assertTrue(url.startswith('https://cdn.pm/e1.mkv'))
			mock_create.assert_not_called()

	def test_alldebrid_cleanup_on_missing_info_failure_and_preresolve(self):
		from resources.lib.debrid import alldebrid as ad_mod
		ad = ad_mod.AllDebrid()
		ad.store_to_cloud = True

		# Case 1: list_transfer returns empty/None -> deletes transfer_id
		with patch.object(ad_mod.control, 'homeWindow', self.home_window), \
			patch.object(ad, 'create_transfer', return_value=77), \
			patch.object(ad, 'list_transfer', return_value=None), \
			patch.object(ad, 'delete_transfer') as mock_del:
			self.assertIsNone(ad.resolve_magnet('magnet:?x', 'h', None, None, 'Movie'))
			mock_del.assert_called_once_with(77)

		# Case 2: media_id missing -> deletes transfer_id
		with patch.object(ad_mod.control, 'homeWindow', self.home_window), \
			patch.object(ad, 'create_transfer', return_value=78), \
			patch.object(ad, 'list_transfer', return_value={'status': 'Ready', 'files': []}), \
			patch.object(ad, '_get_magnet_files', return_value=[{'n': 'sample.txt', 's': 10, 'l': 'l'}]), \
			patch.object(ad, 'delete_transfer') as mock_del:
			self.assertIsNone(ad.resolve_magnet('magnet:?x', 'h', None, None, 'Movie'))
			mock_del.assert_called_once_with(78)

		# Case 3: preResolving == 'true' deletes even with store_to_cloud = True
		with patch.object(ad_mod.control, 'homeWindow', self.home_window), \
			patch.object(ad, 'create_transfer', return_value=79), \
			patch.object(ad, 'list_transfer', return_value={'status': 'Ready', 'files': []}), \
			patch.object(ad, '_get_magnet_files', return_value=[{'n': 'Movie.2026.mkv', 's': 10000, 'l': 'https://ad/1'}]), \
			patch.object(ad, 'unrestrict_link', return_value='https://cdn.ad/movie.mkv'), \
			patch.object(ad, 'delete_transfer') as mock_del:
			self.home_window.setProperty('umbrella.preResolving', 'true')
			url = ad.resolve_magnet('magnet:?x', 'h', None, None, 'Movie')
			self.assertEqual(url, 'https://cdn.ad/movie.mkv')
			mock_del.assert_called_once_with(79)

	def test_torbox_and_easydebrid_per_request_headers_and_cleanup(self):
		from resources.lib.debrid import torbox as tb_mod
		from resources.lib.debrid import easydebrid as ed_mod

		tb = tb_mod.TorBox()
		tb.api_key = 'tb-secret'
		tb_mod.session.headers.clear()
		fake_resp = MagicMock(text='ok')
		fake_resp.json.return_value = {'data': {}}
		with patch.object(tb_mod.session, 'request', return_value=fake_resp) as mock_req:
			tb._request('GET', '/torrents/mylist')
			self.assertEqual(mock_req.call_args[1]['headers'], {'Authorization': 'Bearer tb-secret'})
			self.assertNotIn('Authorization', tb_mod.session.headers)

		ed = ed_mod.EasyDebrid()
		ed.api_key = 'ed-secret'
		ed_mod.session.headers.clear()
		with patch.object(ed_mod.session, 'request', return_value=fake_resp) as mock_req:
			ed._request('GET', '/user/details')
			self.assertEqual(mock_req.call_args[1]['headers'], {'Authorization': 'Bearer ed-secret'})
			self.assertNotIn('Authorization', ed_mod.session.headers)

		# TorBox deletes torrent on first empty selected_files (no video extensions)
		tb.store_to_cloud = True
		cache_hit = {'data': [{'hash': 'h'}]}
		with patch.object(tb_mod.control, 'homeWindow', self.home_window), \
			patch.object(tb, 'check_cache_single', return_value=cache_hit), \
			patch.object(tb, 'add_magnet', return_value={'success': True, 'data': {'torrent_id': 42}}), \
			patch.object(tb, '_torrent_files', return_value=[{'id': 1, 'short_name': 'readme.nfo', 'size': 10}]), \
			patch.object(tb, 'delete_torrent') as mock_del:
			self.assertIsNone(tb.resolve_magnet('magnet:?x', 'h', None, None, 'Movie'))
			mock_del.assert_called_once_with(42)

		# TorBox deletes torrent on second empty selected_files (episode filter mismatch)
		with patch.object(tb_mod.control, 'homeWindow', self.home_window), \
			patch.object(tb, 'check_cache_single', return_value=cache_hit), \
			patch.object(tb, 'add_magnet', return_value={'success': True, 'data': {'torrent_id': 43}}), \
			patch.object(tb, '_torrent_files', return_value=[{'id': 1, 'short_name': 'Show.S01E01.mkv', 'size': 1000}]), \
			patch.object(tb, 'delete_torrent') as mock_del:
			self.assertIsNone(tb.resolve_magnet('magnet:?x', 'h', '1', '9', 'Ep 9'))
			mock_del.assert_called_once_with(43)

		# TorBox deletes torrent during preResolving even when store_to_cloud is True
		deleted = []
		done = threading.Event()
		def fake_del(tid):
			deleted.append(tid)
			done.set()

		with patch.object(tb_mod.control, 'homeWindow', self.home_window), \
			patch.object(tb, 'check_cache_single', return_value=cache_hit), \
			patch.object(tb, 'add_magnet', return_value={'success': True, 'data': {'torrent_id': 44}}), \
			patch.object(tb, '_torrent_files', return_value=[{'id': 1, 'short_name': 'Movie.2026.mkv', 'size': 1000}]), \
			patch.object(tb, 'unrestrict_link', return_value='https://cdn.tb/movie.mkv'), \
			patch.object(tb, 'delete_torrent', side_effect=fake_del):
			self.home_window.setProperty('umbrella.preResolving', 'true')
			url = tb.resolve_magnet('magnet:?x', 'h', None, None, 'Movie')
			self.assertEqual(url, 'https://cdn.tb/movie.mkv')
			self.assertTrue(done.wait(2.0))
			self.assertEqual(deleted, [44])

		# display_magnet_pack keeps non-empty packs alive for sources.py dialog selection
		tb.store_to_cloud = False
		with patch.object(tb, 'add_magnet', return_value={'success': True, 'data': {'torrent_id': 55}}), \
			patch.object(tb, '_torrent_files', return_value=[{'id': 1, 'short_name': 'Show.S01E01.mkv', 'size': 1073741824}]), \
			patch.object(tb, 'delete_torrent') as mock_del:
			pack = tb.display_magnet_pack('magnet:?x', 'h')
			self.assertEqual(len(pack), 1)
			self.assertEqual(pack[0]['link'], '55,1')
			mock_del.assert_not_called()

		# display_magnet_pack deletes torrent when no playable video files remain
		with patch.object(tb, 'add_magnet', return_value={'success': True, 'data': {'torrent_id': 56}}), \
			patch.object(tb, '_torrent_files', return_value=[{'id': 1, 'short_name': 'readme.nfo', 'size': 10}]), \
			patch.object(tb, 'delete_torrent') as mock_del:
			self.assertEqual(tb.display_magnet_pack('magnet:?x', 'h'), [])
			mock_del.assert_called_once_with(56)


class TestConcurrencySettingsAndServiceFixes(_IsolatedAddonTestCase):
	def test_control_setSetting_syncs_cache_and_notification_sound(self):
		from resources.lib.modules import control
		control.homeWindow = self.home_window
		control._settings_cache = {'foo': 'old'}
		control._settings_cache_raw = 'v0'
		self.home_window.setProperty('umbrella_settings', json.dumps({'foo': 'old'}))
		self.home_window.setProperty('umbrella_settings_ver', 'v0')

		# Track property update ordering on clearProperty -> setProperty
		events = []
		orig_clear = self.home_window.clearProperty
		orig_set = self.home_window.setProperty
		self.home_window.clearProperty = lambda k: (events.append(('clear', k)), orig_clear(k))
		self.home_window.setProperty = lambda k, v: (events.append(('set', k)), orig_set(k, v))

		control.setSetting('foo', 'bar')
		self.assertEqual(control._settings_cache['foo'], 'bar')
		self.assertEqual(json.loads(self.home_window.getProperty('umbrella_settings'))['foo'], 'bar')
		self.assertNotEqual(self.home_window.getProperty('umbrella_settings_ver'), 'v0')
		self.assertEqual(events, [
			('clear', 'umbrella_settings_ver'),
			('set', 'umbrella_settings'),
			('set', 'umbrella_settings_ver'),
		])

		# Starting from _UNSET with homeWindow populated seeds from homeWindow
		control._settings_cache = control._UNSET
		control._settings_cache_raw = None
		control.setSetting('foo', 'baz')
		self.assertEqual(control._settings_cache['foo'], 'baz')
		self.assertEqual(json.loads(self.home_window.getProperty('umbrella_settings'))['foo'], 'baz')

		# notification.sound evaluated dynamically (default parameter is None)
		sig = inspect.signature(control.notification)
		self.assertIsNone(sig.parameters['sound'].default)
		with patch.object(control, 'setting', return_value='true'), \
			patch.object(control, 'dialog') as mock_dlg:
			control.notification(title='T', message='M')
			self.assertTrue(mock_dlg.notification.call_args[0][4])
		with patch.object(control, 'setting', return_value='false'), \
			patch.object(control, 'dialog') as mock_dlg:
			control.notification(title='T', message='M')
			self.assertFalse(mock_dlg.notification.call_args[0][4])

		# Cold-miss regression: clear_settings_cache_properties() -> setting() -> make_settings_dict()
		# -> refresh_playAction() -> setting('play.mode.tv') must not self-deadlock on _settings_lock.
		import tempfile
		with tempfile.NamedTemporaryFile('w', suffix='.xml', delete=False, encoding='utf-8') as tf:
			tf.write('<settings><setting id="play.mode.tv">1</setting></settings>')
			tmp_settings = tf.name
		try:
			with patch.object(control, 'settingsFile', tmp_settings):
				control.clear_settings_cache_properties()
				self.assertEqual(control.setting('play.mode.tv'), '1')
				self.assertEqual(self.home_window.getProperty('umbrella.autoPlaytv.enabled'), 'true')
		finally:
			os.unlink(tmp_settings)

	def test_playcount_dynamic_helpers_and_season_memo_cap(self):
		from resources.lib.modules import playcount
		with patch.object(playcount, 'trakt') as mock_trakt:
			mock_trakt.getTraktIndicatorsInfo.return_value = False
			self.assertFalse(playcount._trakt_ind())
			mock_trakt.getTraktIndicatorsInfo.return_value = True
			self.assertTrue(playcount._trakt_ind())

		playcount._SEASON_MEMO.clear()
		with patch.object(playcount, '_trakt_ind', return_value=False), \
			patch.object(playcount, '_simkl_ind', return_value=False), \
			patch.object(playcount, '_mdblist_ind', return_value=True), \
			patch.object(playcount, '_season_indicators', return_value={'s': 1}):
			for i in range(playcount._SEASON_MEMO_MAX + 10):
				playcount.getSeasonIndicators('tt%d' % i, '')
		self.assertLessEqual(len(playcount._SEASON_MEMO), playcount._SEASON_MEMO_MAX)
		memo_imdbs = {k[0] for k in playcount._SEASON_MEMO}
		self.assertNotIn('tt0', memo_imdbs)
		self.assertIn('tt%d' % (playcount._SEASON_MEMO_MAX + 9), memo_imdbs)

	def test_trakt_query_strings_and_scrobbleReset_busy_guard(self):
		from resources.lib.modules import trakt
		for fn in (trakt.getEpisodeSummary, trakt.getSeasons, trakt.SearchEpisode):
			fn_src = inspect.getsource(fn)
			self.assertIn("?extended=full", fn_src, fn.__name__)
			self.assertNotIn("&extended=full", fn_src, fn.__name__)
		with patch.object(trakt, 'getTraktAsJson', return_value=[]), \
			patch.object(trakt, 'getTraktCredentialsInfo', return_value=True), \
			patch.object(trakt.control, 'busy') as mock_busy, \
			patch.object(trakt.control, 'hide') as mock_hide, \
			patch.object(trakt.control.player, 'isPlaying', return_value=True):
			trakt.scrobbleReset('tt1234567', refresh=False)
			mock_busy.assert_not_called()
			mock_hide.assert_not_called()

		# Fresh Trakt OAuth: getTrakt('users/me', auth_token='tok') must send Authorization
		# even when trakt.user.name is empty (getTraktCredentialsInfo() == False).
		mock_resp = MagicMock()
		mock_resp.status_code = 200
		with patch.object(trakt, 'getTraktCredentialsInfo', return_value=False), \
			patch.object(trakt.session, 'get', return_value=mock_resp) as mock_get:
			res = trakt.getTrakt('users/me', auth_token='tok')
			self.assertIs(res, mock_resp)
			sent_headers = mock_get.call_args[1]['headers']
			self.assertEqual(sent_headers.get('Authorization'), 'Bearer tok')

	def test_service_background_refresh_worker_due_poll_and_wake_grace(self):
		class _AbortMon:
			def abortRequested(self):
				return True

			def waitForAbort(self, sec=-1):
				return True

		self.xbmc.Monitor = _AbortMon
		sys.modules.pop('service', None)
		import service as svc_mod

		# Drive 4 iterations synchronously:
		# iter 0 (mono=0): due_poll + dirty='1' -> refresh + probe
		# iter 1 (mono=10): dirty='2' -> refresh only (must NOT reset last_poll)
		#   wake gap of +44s after iter 1 -> wake_grace_until=70, refresh_grace_until=25
		# iter 2 (mono=20): dirty='3' within refresh_grace_until -> deferred!
		# iter 3 (mono=30): due_poll fires (last_poll stayed 0.0!) and past refresh_grace -> refresh runs; probe still in 60s wake grace!
		state = {'waits': 0, 'mono': 0.0, 'boot': 100.0, 'dirty': '1'}
		refresh_calls = []
		probe_calls = []

		class _TestMonitor:
			def abortRequested(self):
				return state['waits'] >= 5

			def waitForAbort(self, sec=-1):
				state['waits'] += 1
				if state['waits'] == 2:
					state['mono'] = 10.0
					state['dirty'] = '2'
				elif state['waits'] == 3:
					# Simulate 44s Android sleep-wake gap
					state['boot'] += 44.0
					state['mono'] = 20.0
					state['dirty'] = '3'
				elif state['waits'] == 4:
					state['mono'] = 36.0
				return state['waits'] >= 5

		fake_tq = types.ModuleType('resources.lib.database.trakt_queue')
		fake_tq.run_pending_refreshes = lambda monitor=None: refresh_calls.append(state['waits'])
		fake_sh = types.ModuleType('resources.lib.database.scraper_health')
		fake_sh.run_background_probe_tick = lambda monitor=None: probe_calls.append(state['waits'])

		fake_win = MagicMock()
		fake_win.getProperty.side_effect = lambda k: state['dirty'] if k == 'umbrella.bg_refresh.dirty' else ''

		with patch.dict(sys.modules, {'resources.lib.database.trakt_queue': fake_tq, 'resources.lib.database.scraper_health': fake_sh}), \
			patch.object(svc_mod.control, 'monitor', _TestMonitor()), \
			patch.object(svc_mod, 'window', fake_win), \
			patch.object(svc_mod.control, 'condVisibility', return_value=True), \
			patch.object(svc_mod.control, 'acquire_bg_gate', return_value=True, create=True), \
			patch.object(svc_mod.control, 'release_bg_gate', create=True), \
			patch.object(svc_mod.control, 'is_ui_busy_or_settling', return_value=(False, ''), create=True), \
			patch.object(svc_mod.time, 'monotonic', side_effect=lambda: state['mono']), \
			patch.object(svc_mod.time, 'clock_gettime', side_effect=lambda _: state['boot'], create=True):
			svc_mod.BackgroundRefreshWorker().run()

		# Refresh ran on iter 0 (wait 1), iter 1 (wait 2), deferred on iter 2 (wait 3), ran on iter 3 (wait 4)
		self.assertEqual(refresh_calls, [1, 2, 4])
		# Probe ran ONLY on iter 0 (wait 1) — NOT iter 1, NOT iter 2, and still deferred by 60s wake grace on iter 3!
		self.assertEqual(probe_calls, [1])


class TestSourcesReviewFixes(_IsolatedAddonTestCase):
	def test_sourcesFilter_size_edges_sort_clamp_dolby_quality_and_prescrape_hide(self):
		self.settings['cache.providers'] = '1'
		from resources.lib.modules import sources as sources_mod
		src = sources_mod.Sources()
		src.isPrescrape = True
		src.mediatype = 'movie'
		base_sources = [
			{'name': 'A', 'quality': '1080p', 'provider': 'easynews', 'size': None, 'info': 'HEVC / DD+', 'direct': True, 'source': 'direct', 'debrid': '', 'url': 'http://a'},
			{'name': 'B', 'quality': '4K', 'provider': 'easynews', 'size': '', 'info': 'AVC', 'direct': True, 'source': 'direct', 'debrid': '', 'url': 'http://b'},
			{'name': 'C', 'quality': '1080p', 'provider': 'easynews', 'size': 2.5, 'info': 'HEVC / ATMOS', 'direct': True, 'source': 'direct', 'debrid': '', 'url': 'http://c'},
			{'name': 'D', 'quality': '1080p', 'provider': 'easynews', 'size': 0, 'info': 'HEVC', 'direct': True, 'source': 'direct', 'debrid': '', 'url': 'http://d'},
			{'name': 'E', 'quality': '1080p', 'provider': 'easynews', 'size': 1.2, 'info': 'AVC', 'direct': True, 'source': 'direct', 'debrid': '', 'url': 'http://e'},
		]
		src.debrid_resolvers = []
		src.prem_providers = [('easynews', 1)]
		src.sources = [dict(x) for x in base_sources]
		cfg = {
			'easynews.enable': 'true',
			'source.prefer.smaller': 'true',
			'sources.sort.order': '99',
			'source.prioritize.hevc': 'true',
			'source.prefer.dolby.audio': 'false',
			'remove.hevc': 'false',
			'remove.av1': 'false',
			'remove.hdr': 'false',
			'remove.dolby.vision': 'false',
			'hosts.quality': '0',
			'cloud.sources.first': 'false',
			'debrid.only': 'false',
		}
		with patch.object(sources_mod, 'getSetting', side_effect=lambda k, d='': cfg.get(k, d)), \
			patch.object(sources_mod.control, 'hide') as mock_hide:
			res = src.sourcesFilter()
			mock_hide.assert_not_called()
			# Clamped sort_order 99 -> 0: quality first (4K before 1080p) preserved after HEVC partition
			self.assertEqual(res[0]['name'], 'B')
			# Among 1080p with HEVC prioritized and prefer.smaller=true:
			# HEVC positive size C precedes HEVC unknown sizes A/D; AVC item E comes after HEVC group
			names_1080 = [x['name'] for x in res if x['quality'] == '1080p']
			self.assertEqual(names_1080[0], 'C')
			self.assertEqual(set(names_1080[1:3]), {'A', 'D'})
			self.assertEqual(names_1080[3], 'E')

		# Without HEVC priority, prefer.smaller puts all positive sizes (E, C) before unknown (A, D)
		cfg['source.prioritize.hevc'] = 'false'
		src.sources = [dict(x) for x in base_sources]
		with patch.object(sources_mod, 'getSetting', side_effect=lambda k, d='': cfg.get(k, d)):
			res_no_hevc = src.sourcesFilter()
			names_1080_plain = [x['name'] for x in res_no_hevc if x['quality'] == '1080p']
			self.assertEqual(names_1080_plain[:2], ['E', 'C'])
			self.assertEqual(set(names_1080_plain[2:]), {'A', 'D'})

		# Invalid string sort_order + dolby audio across all 6 sort orders 0..5
		cfg['sources.sort.order'] = 'bad'
		cfg['source.prefer.dolby.audio'] = 'true'
		src.sources = [dict(x) for x in base_sources]
		with patch.object(sources_mod, 'getSetting', side_effect=lambda k, d='': cfg.get(k, d)):
			self.assertEqual(len(src.sourcesFilter()), 5)
		for order in ('0', '1', '2', '3', '4', '5'):
			cfg['sources.sort.order'] = order
			src.sources = [dict(x) for x in base_sources]
			with patch.object(sources_mod, 'getSetting', side_effect=lambda k, d='': cfg.get(k, d)):
				out = src.sourcesFilter()
				self.assertEqual(len(out), 5, f'sort order {order} failed')

	def test_calc_pack_size_zero_divider_no_crash(self):
		self.settings['cache.providers'] = '1'
		from resources.lib.modules import sources as sources_mod
		src = sources_mod.Sources()
		src.sources = [{'name': 'Pack', 'package': 'season', 'dsize': 10.0, 'season_episode_counts': {'1': 0}}]
		src.mediatype = 'episode'
		src.season = '1'
		out = src.calc_pack_size()
		self.assertIsNotNone(out)

	def test_preResolve_does_not_clobber_metaProperty_and_passes_meta(self):
		self.settings['cache.providers'] = '1'
		from resources.lib.modules import sources as sources_mod
		src = sources_mod.Sources()
		src.metaProperty = 'umbrella.meta'
		next_sources = [{'url': 'magnet:?xt=urn:btih:abc', 'debrid': 'Premiumize.me', 'source': 'torrent', 'quality': '1080p'}]
		next_meta = {'imdb': 'tt1111111', 'season': 1, 'episode': 2, 'title': 'Next'}
		with patch.object(sources_mod, 'homeWindow', self.home_window), \
			patch.object(sources_mod, 'playerWindow', self.player_window), \
			patch.object(sources_mod, 'getSetting', return_value='0'), \
			patch.object(src, 'sourcesResolve', return_value='https://cdn.pm/next.mkv') as mock_resolve:
			src.preResolve(next_sources, next_meta)
			self.assertEqual(self.home_props.get('umbrella.meta', ''), '')
			self.assertEqual(mock_resolve.call_args[1].get('meta'), next_meta)


class TestOpenSubsDbAndHygieneFixes(_IsolatedAddonTestCase):
	def test_opensubs_auth_error_and_downloadSubs_missing_link(self):
		from resources.lib.modules import opensubs
		self.settings['opensubsusername'] = 'user'
		self.settings['opensubspassword'] = 'pass'
		os_inst = opensubs.Opensubs()

		with patch.object(opensubs.session, 'post', side_effect=RuntimeError('boom')):
			self.assertFalse(os_inst.auth())

		no_link_resp = MagicMock()
		no_link_resp.json.return_value = {'message': 'no link'}
		with patch.object(opensubs.session, 'post', return_value=no_link_resp):
			self.assertEqual(os_inst.downloadSubs(123, 'ep.srt'), (None, None))

		with patch.object(opensubs.session, 'post', side_effect=RuntimeError('boom')):
			self.assertEqual(os_inst.downloadSubs(123, 'ep.srt'), (None, None))

	def test_scraper_health_abort_merge_and_bounded_dns(self):
		from resources.lib.database import scraper_health as sh
		# Bounded DNS lookup returns False quickly when getaddrinfo blocks
		release = threading.Event()

		def hanging_dns(*a, **kw):
			release.wait(2.0)
			return []

		fake_sock = MagicMock()
		fake_sock.__enter__.return_value = fake_sock
		try:
			with patch.object(sh.socket, 'create_connection', return_value=fake_sock), \
				patch.object(sh.socket, 'getaddrinfo', side_effect=hanging_dns):
				t0 = time.monotonic()
				self.assertFalse(sh.has_live_connectivity(timeout_sec=0.1))
				self.assertLess(time.monotonic() - t0, 1.0)
		finally:
			release.set()

		# Abort after probe skips post-probe conn_fn()
		with tempfile.TemporaryDirectory() as tmp:
			db_path = os.path.join(tmp, 'health.db')
			sh._last_bg_probe_ts = 0.0
			now = time.time()
			base = sh.new_record('p1')
			base.update({'state': sh.STATE_SIN_BINNED, 'queries': 1, 'hits': 0, 'last_updated_ts': now - 10})
			sh.commit_batch([base], db_path=db_path)

			abort_state = {'flag': False}

			class _Mon:
				def abortRequested(self):
					return abort_state['flag']

			def fake_probe(pid, call_cls, timeout_sec=4.5, monitor=None):
				abort_state['flag'] = True
				return {'outcome': 'TIMEOUT', 'elapsed_ms': 100.0, 'result_count': 0, 'error_msg': 'timeout'}

			conn_calls = {'n': 0}
			def conn_fn():
				conn_calls['n'] += 1
				return True

			with patch.object(sh, 'is_bg_probes_enabled', return_value=True), \
				patch.object(sh, '_is_kodi_busy_for_probes', return_value=False), \
				patch.object(sh, 'load_external_providers', return_value=[('p1', 'P1', object)]), \
				patch.object(sh, 'select_background_probe_targets', return_value=[('p1', 'P1', object, 'recover')]), \
				patch.object(sh, 'probe_single_provider', side_effect=fake_probe):
				sh.run_background_probe_tick(monitor=_Mon(), db_path=db_path, max_probes=1, connectivity_check=conn_fn)
			self.assertEqual(conn_calls['n'], 1)
			self.assertEqual(sh.load_all(db_path=db_path)['p1']['state'], sh.STATE_SIN_BINNED)

			# Concurrent override and newer queries/hits preserved on merge
			sh._last_bg_probe_ts = 0.0
			base2 = sh.new_record('p1')
			base2.update({'state': sh.STATE_SIN_BINNED, 'queries': 2, 'hits': 1, 'last_updated_ts': now - 10})
			sh.commit_batch([base2], db_path=db_path)

			def mutating_probe(pid, call_cls, timeout_sec=4.5, monitor=None):
				cur = dict(sh.load_all(db_path=db_path)['p1'])
				cur['state'] = sh.STATE_ACTIVE
				cur['override'] = 'disabled'
				cur['queries'] = 10
				cur['hits'] = 7
				cur['last_updated_ts'] = now + 5
				sh.commit_batch([cur], db_path=db_path)
				return {'outcome': 'RESULTS', 'elapsed_ms': 120.0, 'result_count': 3, 'error_msg': ''}

			with patch.object(sh, 'is_bg_probes_enabled', return_value=True), \
				patch.object(sh, '_is_kodi_busy_for_probes', return_value=False), \
				patch.object(sh, 'load_external_providers', return_value=[('p1', 'P1', object)]), \
				patch.object(sh, 'select_background_probe_targets', return_value=[('p1', 'P1', object, 'recover')]), \
				patch.object(sh, 'probe_single_provider', side_effect=mutating_probe):
				sh.run_background_probe_tick(monitor=None, db_path=db_path, max_probes=1, connectivity_check=lambda: True)
			final = sh.load_all(db_path=db_path)['p1']
			self.assertEqual(final['override'], 'disabled')
			self.assertEqual(final['queries'], 10)
			self.assertEqual(final['hits'], 7)

	def test_artwork_wal_show_delete_and_allowlist(self):
		from resources.lib.database import artwork
		with tempfile.TemporaryDirectory() as tmp:
			db_path = os.path.join(tmp, 'artwork.db')
			with patch.object(artwork, 'artworkFile', db_path), \
				patch.object(artwork, 'dataPath', tmp):
				con = artwork.get_connection()
				try:
					jm = con.execute('PRAGMA journal_mode').fetchone()[0].lower()
					sync = con.execute('PRAGMA synchronous').fetchone()[0]
					self.assertEqual(jm, 'wal')
					self.assertEqual(sync, 1)
				finally:
					con.close()

				# Verify delete_artwork('show', ...) targets shows table, not movies
				con = sqlite3.connect(db_path)
				con.execute('CREATE TABLE IF NOT EXISTS shows (imdb TEXT, tmdb TEXT, tvdb TEXT, poster TEXT, fanart TEXT)')
				con.execute('CREATE TABLE IF NOT EXISTS movies (imdb TEXT, tmdb TEXT, poster TEXT, fanart TEXT)')
				con.execute("INSERT INTO shows VALUES ('tt1', '1', '1', 'p1', 'f1')")
				con.execute("INSERT INTO movies VALUES ('tt1', '1', 'p1', 'f1')")
				con.commit()
				con.close()

				with patch.object(artwork.control, 'okDialog'), \
					patch.object(artwork.control, 'yesnoDialog', return_value=True), \
					patch.object(artwork.control, 'refresh'):
					artwork.delete_artwork(media_type='show', imdb='tt1', tmdb='1', tvdb='1')

				con = sqlite3.connect(db_path)
				self.assertEqual(con.execute('SELECT COUNT(*) FROM shows').fetchone()[0], 0)
				self.assertEqual(con.execute('SELECT COUNT(*) FROM movies').fetchone()[0], 1)
				con.close()

				# delete_artwork_one_item accepts both artworkType and artwork_type, rejects bad columns
				con = sqlite3.connect(db_path)
				con.execute("INSERT INTO movies VALUES ('tt2', '2', 'p2', 'f2')")
				con.commit()
				con.close()
				artwork.delete_artwork_one_item(media_type='movie', imdb='tt2', artwork_type='poster')
				artwork.delete_artwork_one_item(media_type='movie', imdb='tt2', artworkType='fanart')
				artwork.delete_artwork_one_item(media_type='movie', imdb='tt2', artworkType='poster; DROP TABLE movies;--')
				con = sqlite3.connect(db_path)
				row = con.execute("SELECT poster, fanart FROM movies WHERE imdb='tt2'").fetchone()
				con.close()
				self.assertEqual(row, (None, None))

	def test_cache_same_length_update_invalidates_mem_cache(self):
		from resources.lib.database import cache
		with tempfile.TemporaryDirectory() as tmp:
			db_path = os.path.join(tmp, 'cache.db')
			with patch.object(cache.control, 'cacheFile', db_path), \
				patch.object(cache.control, 'dataPath', tmp), \
				patch.object(cache.control, 'homeWindow', self.home_window):
				def fn():
					return {'val': 'AAAA'}

				self.assertEqual(cache.get(fn, 1), {'val': 'AAAA'})
				con = sqlite3.connect(db_path)
				key = con.execute('SELECT key FROM cache LIMIT 1').fetchone()[0]
				con.close()
				self.assertTrue(cache.cache_update_value(key, repr({'val': 'BBBB'})))
				self.assertEqual(cache.get(fn, 1), {'val': 'BBBB'})

	def test_trakt_queue_fractional_ttl_and_movie_pending_guard(self):
		from resources.lib.database import trakt_queue as tq
		with tempfile.TemporaryDirectory() as tmp:
			db_path = os.path.join(tmp, 'tq.db')
			with patch.object(tq.control, 'dataPath', tmp), \
				patch.object(tq.control, 'homeWindow', self.home_window), \
				patch.object(tq.control, 'joinPath', os.path.join):
				# Fractional ttl_hours=0.25 (900s) triggers refresh when age is 1000s
				old_ts = time.time() - 1000
				with patch('resources.lib.database.cache.cache_existing_with_date', return_value=(old_ts, [{'title': 'M'}])), \
					patch.object(tq, 'enqueue_refresh') as mock_enq:
					owner = MagicMock()
					tq.get_trakt_trending_swr(owner, 'movies', 'https://api.trakt.tv/movies/trending', ttl_hours=0.25)
					mock_enq.assert_called_once()

				# Movie pending guard skips update_syncMovies if another pending row exists for same movie
				con = sqlite3.connect(db_path)
				con.row_factory = sqlite3.Row
				con.execute(tq._SCHEMA)
				now = time.time() - 60
				con.execute(
					"INSERT INTO pending_writes (action, content_type, imdb, tvdb, tmdb, season, episode, progress, name, created_at, updated_at, attempts, next_retry_at, notify) "
					"VALUES ('watch', 'movie', 'tt4444444', '', '', -1, -1, 0, 'M', ?, ?, 0, 0, 0)", (now, now)
				)
				con.execute(
					"INSERT INTO pending_writes (action, content_type, imdb, tvdb, tmdb, season, episode, progress, name, created_at, updated_at, attempts, next_retry_at, notify) "
					"VALUES ('unwatch', 'movie', 'tt4444444', '', '', -1, -1, 0, 'M', ?, ?, 0, 0, 0)", (now + 1, now + 1)
				)
				con.commit()
				con.close()

				with patch.object(tq, '_db_path', return_value=db_path), \
					patch.object(tq, '_POST_SPACING_SEC', 0.0), \
					patch('resources.lib.modules.trakt.getTraktCredentialsInfo', return_value=True), \
					patch('resources.lib.modules.trakt.isReadOnly', return_value=False), \
					patch('resources.lib.modules.trakt.is_offline_backoff', return_value=False), \
					patch('resources.lib.modules.trakt.markMovieAsWatched', return_value=True), \
					patch('resources.lib.modules.trakt.markMovieAsNotWatched', return_value=False), \
					patch('resources.lib.modules.trakt.update_syncMovies') as mock_sync:
					tq.flush_pending(debounce_seconds=0)
					mock_sync.assert_not_called()

	def test_rebuild_repo_in_tempdir(self):
		rr = _load_rebuild_repo()
		entries = '\n\n'.join([f'[B]Update - v1.0.{i}[/B]\n--[Fix] Entry {i}' for i in range(8, 0, -1)])
		truncated = rr.truncate_news(entries, max_releases=5)
		self.assertEqual(truncated.count('[B]Update -'), 5)
		self.assertIn('v1.0.8', truncated)
		self.assertNotIn('v1.0.3', truncated)

		xml_attrs = b'<addon id="plugin.video.umbrella" version="6.8.06"><extension point="xbmc.addon.metadata"><news lang="en">Old</news></extension></addon>'
		out_attrs = rr.patch_addon_xml(xml_attrs, fork_news='[B]New[/B]\n--Fix')
		self.assertIn(b'lang="en"', out_attrs)
		self.assertIn(b'[B]New[/B]', out_attrs)
		ET.fromstring(out_attrs)

		xml_self = b'<addon id="plugin.video.umbrella" version="6.8.06"><extension point="xbmc.addon.metadata"><news/></extension></addon>'
		out_self = rr.patch_addon_xml(xml_self, fork_news='[B]Self[/B]\n--Fix')
		self.assertIn(b'[B]Self[/B]', out_self)
		ET.fromstring(out_self)

		with tempfile.TemporaryDirectory() as tmp:
			src_dir = os.path.join(tmp, 'addons', 'plugin.video.umbrella')
			repo_src = os.path.join(tmp, 'addons', 'repository.umbrella.markstodd')
			zips_dir = os.path.join(tmp, 'zips')
			os.makedirs(os.path.join(src_dir, 'resources', 'screenshots'), exist_ok=True)
			os.makedirs(repo_src, exist_ok=True)
			os.makedirs(zips_dir, exist_ok=True)
			with open(os.path.join(src_dir, 'addon.xml'), 'wb') as fh:
				fh.write(xml_self)
			with open(os.path.join(src_dir, 'changelog.txt'), 'w', encoding='utf-8') as fh:
				fh.write('Old changelog\n')
			with open(os.path.join(src_dir, 'resources', 'screenshots', 's1.png'), 'wb') as fh:
				fh.write(b'PNG')
			with open(os.path.join(repo_src, 'addon.xml'), 'wb') as fh:
				fh.write(b'<addon id="repository.umbrella.markstodd" version="2.2.8"><extension point="xbmc.addon.metadata"/></addon>')
			stale_root_zip = os.path.join(tmp, 'repository.umbrella.markstodd-2.2.7.zip')
			with open(stale_root_zip, 'wb') as fh:
				fh.write(b'stale')

			rel_path = os.path.join(tmp, 'fork_release.json')
			with open(rel_path, 'w', encoding='utf-8') as fh:
				json.dump({'base_version': '6.8.05', 'suffix': '.9', 'default_new_base_suffix': '.1'}, fh)
			cfg, changed = rr.sync_release_json('6.8.06', rel_path)
			self.assertTrue(changed)
			self.assertEqual(cfg['base_version'], '6.8.06')
			self.assertEqual(cfg['suffix'], '.1')
			self.assertFalse(os.path.exists(rel_path + '.tmp'))

			with patch.object(rr, 'REPO_ROOT', tmp):
				rr.rebuild_branch(None, release_cfg=cfg, fork_changelog=entries)
				rr.rebuild_fork_repo_addon()

			self.assertTrue(os.path.isfile(os.path.join(zips_dir, 'plugin.video.umbrella', 'resources', 'screenshots', 's1.png')))
			self.assertFalse(os.path.exists(stale_root_zip))
			self.assertTrue(os.path.isfile(os.path.join(tmp, 'repository.umbrella.markstodd-2.2.8.zip')))
			xml_bytes = pathlib.Path(zips_dir, 'addons.xml').read_bytes()
			md5_txt = pathlib.Path(zips_dir, 'addons.xml.md5').read_text(encoding='utf-8')
			self.assertEqual(hashlib.md5(xml_bytes).hexdigest(), md5_txt)
			self.assertFalse(os.path.exists(os.path.join(zips_dir, 'addons.xml.tmp')))
			zip_path = os.path.join(zips_dir, 'plugin.video.umbrella', 'plugin.video.umbrella-6.8.06.1.zip')
			with zipfile.ZipFile(zip_path) as zf:
				self.assertIn('v1.0.1', zf.read('plugin.video.umbrella/changelog.txt').decode('utf-8'))
				news_xml = zf.read('plugin.video.umbrella/addon.xml').decode('utf-8')
				self.assertIn('v1.0.8', news_xml)
				self.assertNotIn('v1.0.3', news_xml)

	def test_hygiene_tvshows_blind_scrape_and_strings_po(self):
		tv_src = pathlib.Path(ADDON_ROOT, 'resources', 'lib', 'menus', 'tvshows.py').read_text(encoding='utf-8')
		self.assertIn("link_addon = link_addon + '&with_origin_country=%s'", tv_src)
		ET.parse(os.path.join(ADDON_ROOT, 'resources', 'skins', 'Default', '1080i', 'blind_scrape.xml'))
		po_text = pathlib.Path(ADDON_ROOT, 'resources', 'language', 'resource.language.en_gb', 'strings.po').read_text(encoding='utf-8')
		ids = re.findall(r'^msgctxt\s+"(#\d+)"', po_text, flags=re.M)
		dups = [k for k, v in collections.Counter(ids).items() if v > 1]
		self.assertEqual(dups, [])
