# -*- coding: utf-8 -*-
import ast
import importlib.util
import os
import re
import sqlite3
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OMEGA_PLUGIN = os.path.join(REPO_ROOT, "omega", "plugin.video.umbrella")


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


class TestSubtitleSrtParser(unittest.TestCase):
    def _parse_srt(self, text, media_length):
        # Load regexes and method directly via AST/exec to avoid Kodi module imports.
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
                    elif isinstance(item, ast.FunctionDef) and item.name == "_extract_playnext_from_srt_text":
                        body.append(item)
                cls_node = ast.ClassDef(
                    name="Subtitles", bases=[], keywords=[], body=body, decorator_list=[]
                )
                mod = ast.fix_missing_locations(ast.Module(body=[cls_node], type_ignores=[]))
                exec(compile(mod, player_path, "exec"), ns)
                return ns["Subtitles"]._extract_playnext_from_srt_text(text, media_length)
        raise AssertionError("Subtitles._extract_playnext_from_srt_text not found")

    def test_skips_watermarks_and_credits(self):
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
        self.assertEqual(self._parse_srt(srt, 2520), 105)

    def test_rejects_out_of_range(self):
        srt = """1
00:10:00,000 --> 00:10:05,000
Early line.
"""
        self.assertIsNone(self._parse_srt(srt, 2520))  # > 600s remaining
        self.assertIsNone(self._parse_srt(srt, 300))   # < 0s remaining


class TestRebuildRepo(unittest.TestCase):
    def setUp(self):
        self.rr = _load_module(
            "rebuild_repo",
            os.path.join(REPO_ROOT, ".github", "scripts", "rebuild_repo.py"),
        )

    def test_apply_version_suffix(self):
        self.assertEqual(self.rr.apply_version_suffix("6.8.04", ""), "6.8.04")
        self.assertEqual(self.rr.apply_version_suffix("6.8.04", ".3"), "6.8.04.3")
        self.assertEqual(self.rr.apply_version_suffix("6.8.04", "3"), "6.8.04.3")
        self.assertEqual(self.rr.apply_version_suffix("6.8.04.3", ".3"), "6.8.04.3")

    def test_patch_addon_xml_version(self):
        raw = b'<?xml version="1.0"?><addon id="plugin.video.umbrella" version="6.8.04"></addon>'
        patched = self.rr.patch_addon_xml_version(raw, "6.8.04.3")
        self.assertIn(b'version="6.8.04.3"', patched)


if __name__ == "__main__":
    unittest.main()
