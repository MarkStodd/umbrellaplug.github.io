# -*- coding: utf-8 -*-
import ast
import importlib.util
import os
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


class TestServiceSettingsMigrationFlag(IsolatedKodiTestCase):
    def setUp(self):
        super().setUp()
        self.mod = _load_module(
            "service_settings",
            os.path.join(OMEGA_PLUGIN, "resources", "lib", "modules", "service_settings.py"),
        )
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        super().tearDown()
        self.tmpdir.cleanup()

    def test_migrate_returns_false_when_already_migrated_and_true_when_written(self):
        class _FakeAddon:
            def __init__(self):
                self.written = {}

            def setSetting(self, k, v):
                self.written[k] = v

        settings_path = os.path.join(self.tmpdir.name, "settings.xml")
        with open(settings_path, "w", encoding="utf-8") as fh:
            fh.write('<settings><setting id="indicators.alt">1</setting></settings>')

        addon1 = _FakeAddon()
        self.assertTrue(self.mod.migrate(addon1, self.tmpdir.name))
        self.assertEqual(len(addon1.written), 4)

        with open(settings_path, "w", encoding="utf-8") as fh:
            fh.write(
                "<settings>"
                '<setting id="services.directProgress.scrape">false</setting>'
                '<setting id="services.progressFlatten">true</setting>'
                '<setting id="services.paginate.lists">true</setting>'
                '<setting id="services.general.notifications">true</setting>'
                "</settings>"
            )

        addon2 = _FakeAddon()
        self.assertFalse(self.mod.migrate(addon2, self.tmpdir.name))
        self.assertEqual(addon2.written, {})


class TestSwrMaxStaleLifetime(IsolatedKodiTestCase):
    def setUp(self):
        super().setUp()
        self._saved_modules = {k: sys.modules.get(k) for k in (
            "resources",
            "resources.lib",
            "resources.lib.modules",
            "resources.lib.modules.control",
            "resources.lib.modules.log_utils",
            "resources.lib.database",
            "resources.lib.database.cache",
            "resources.lib.database.trakt_queue",
        )}
        self.tmpdir = tempfile.TemporaryDirectory()
        self.props = {}
        self.enqueued = []

        class _Win:
            def __init__(self, props):
                self._props = props

            def getProperty(self, k):
                return self._props.get(k, "")

            def setProperty(self, k, v):
                self._props[k] = str(v)

            def clearProperty(self, k):
                self._props.pop(k, None)

        control_mod = types.ModuleType("resources.lib.modules.control")
        control_mod.dataPath = self.tmpdir.name
        control_mod.homeWindow = _Win(self.props)
        control_mod.existsPath = os.path.exists
        control_mod.makeDirs = lambda p: os.makedirs(p, exist_ok=True)
        control_mod.joinPath = os.path.join
        control_mod.condVisibility = lambda _: False

        log_mod = types.ModuleType("resources.lib.modules.log_utils")
        log_mod.LOGINFO = 1
        log_mod.LOGWARNING = 2
        log_mod.log = lambda *a, **kw: None
        log_mod.error = lambda *a, **kw: None

        self.cache_state = {"cached_at": 0, "existing": None, "coalesced": [{"title": "Fresh"}]}
        cache_mod = types.ModuleType("resources.lib.database.cache")
        cache_mod.cache_existing_with_date = lambda *a, **kw: (
            self.cache_state["cached_at"],
            self.cache_state["existing"],
        )

        def _get_coalesced(*a, **kw):
            self.coalesced_calls += 1
            return self.cache_state["coalesced"]

        self.coalesced_calls = 0
        cache_mod.get_coalesced = _get_coalesced

        for pkg in (
            "resources",
            "resources.lib",
            "resources.lib.modules",
            "resources.lib.database",
        ):
            sys.modules[pkg] = types.ModuleType(pkg)
        sys.modules["resources.lib.modules.control"] = control_mod
        sys.modules["resources.lib.modules.log_utils"] = log_mod
        sys.modules["resources.lib.database.cache"] = cache_mod

        self.tq = _load_module(
            "resources.lib.database.trakt_queue",
            os.path.join(OMEGA_PLUGIN, "resources", "lib", "database", "trakt_queue.py"),
        )
        self.tq.enqueue_refresh = lambda kind, payload=None: self.enqueued.append((kind, payload)) or True

    def tearDown(self):
        super().tearDown()
        for k, v in self._saved_modules.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        self.tmpdir.cleanup()

    def test_trending_and_user_list_swr_respect_max_stale_cap(self):
        class _Owner:
            trakttrending_hours = 1
            trakt_user = "tester"

            def _fetch_trakt_trending_enriched(self, *a, **kw):
                return []

        owner = _Owner()
        now = time.time()

        # 2 hours old (> 1h TTL, < 7d max-stale): serves stale and enqueues refresh
        self.cache_state["cached_at"] = now - 7200
        self.cache_state["existing"] = [{"title": "StaleButRecent"}]
        res = self.tq.get_trakt_trending_swr(owner, "trakt_trending_movies", "http://example/m")
        self.assertEqual(res, [{"title": "StaleButRecent"}])
        self.assertEqual(self.coalesced_calls, 0)
        self.assertEqual(len(self.enqueued), 1)

        # 8 days old (> 7d max-stale): bypasses stale cache and fetches fresh via get_coalesced
        self.cache_state["cached_at"] = now - (8 * 86400)
        res2 = self.tq.get_trakt_trending_swr(owner, "trakt_trending_movies", "http://example/m2")
        self.assertEqual(res2, [{"title": "Fresh"}])
        self.assertEqual(self.coalesced_calls, 1)

        # User list 8 days old (> 7d max-stale): also bypasses stale cache
        res3 = self.tq.get_trakt_user_list_swr(owner, "trakt_user_list_movies", "http://example/u")
        self.assertEqual(res3, [{"title": "Fresh"}])
        self.assertEqual(self.coalesced_calls, 2)


class TestServiceBootDeferral(IsolatedKodiTestCase):
    def test_sync_my_accounts_and_rli_deferred_from_main(self):
        service_path = os.path.join(OMEGA_PLUGIN, "service.py")
        with open(service_path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=service_path)

        funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }
        main_calls = [
            node.func.value.func.id
            for node in ast.walk(funcs["main"])
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "run"
            and isinstance(node.func.value, ast.Call)
            and isinstance(node.func.value.func, ast.Name)
        ]
        delayed_calls = [
            node.func.value.func.id
            for node in ast.walk(funcs["_delayed_startup_checks"])
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "run"
            and isinstance(node.func.value, ast.Call)
            and isinstance(node.func.value.func, ast.Name)
        ]

        self.assertNotIn("SyncMyAccounts", main_calls)
        self.assertNotIn("ReuseLanguageInvokerCheck", main_calls)
        self.assertIn("SyncMyAccounts", delayed_calls)
        self.assertIn("ReuseLanguageInvokerCheck", delayed_calls)
