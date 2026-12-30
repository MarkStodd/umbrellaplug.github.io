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
import xml.etree.ElementTree as ET
import zipfile

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OMEGA_PLUGIN = os.path.join(REPO_ROOT, "addons", "plugin.video.umbrella")


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestSearchHistory(unittest.TestCase):
    def setUp(self):
        self.sh = _load_module(
            "search_history",
            os.path.join(OMEGA_PLUGIN, "resources", "lib", "modules", "search_history.py"),
        )
        self.con = sqlite3.connect(":memory:")
        self.cur = self.con.cursor()

    def tearDown(self):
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


class TestSubtitleSrtParser(unittest.TestCase):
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


class TestTraktQueueCausalOrdering(unittest.TestCase):
    def setUp(self):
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


class TestRebuildRepo(unittest.TestCase):
    def setUp(self):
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
