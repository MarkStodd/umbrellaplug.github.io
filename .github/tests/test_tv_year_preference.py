# -*- coding: utf-8 -*-
import importlib.util
import os
import sys
import types
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OMEGA_PLUGIN = os.path.join(REPO_ROOT, "addons", "plugin.video.umbrella")
SOURCES_PATH = os.path.join(OMEGA_PLUGIN, "resources", "lib", "modules", "sources.py")


def _load_sources_module():
    saved = {}
    mod_names = (
        "resources",
        "resources.lib",
        "resources.lib.database",
        "resources.lib.database.metacache",
        "resources.lib.database.providerscache",
        "resources.lib.database.scraper_health",
        "resources.lib.database.cache",
        "resources.lib.modules",
        "resources.lib.modules.cleandate",
        "resources.lib.modules.control",
        "resources.lib.modules.debrid",
        "resources.lib.modules.log_utils",
        "resources.lib.modules.string_tools",
        "resources.lib.modules.source_preferences",
        "resources.lib.modules.playback_metadata",
        "resources.lib.modules.source_utils",
        "resources.lib.modules.playable_url",
        "resources.lib.modules.episode_mapping",
        "resources.lib.cloud_scrapers",
        "resources.lib.internal_scrapers",
    )
    for name in mod_names:
        saved[name] = sys.modules.get(name)

    for pkg in (
        "resources",
        "resources.lib",
        "resources.lib.database",
        "resources.lib.modules",
        "resources.lib.cloud_scrapers",
        "resources.lib.internal_scrapers",
    ):
        sys.modules[pkg] = types.ModuleType(pkg)

    ctrl = types.ModuleType("resources.lib.modules.control")
    ctrl.homeWindow = types.SimpleNamespace(clearProperty=lambda *a: None, getProperty=lambda *a: "", setProperty=lambda *a: None)
    ctrl.playerWindow = types.SimpleNamespace()
    ctrl.lang = lambda *a: ""
    settings = {"hosts.quality": "0", "sources.sort.order": "0"}
    ctrl.setting = lambda k, default="": settings.get(k, default)
    ctrl.providercacheFile = ""
    ctrl.busy = lambda: None
    ctrl.hide = lambda: None
    ctrl.sleep = lambda *a: None
    ctrl.monitor = types.SimpleNamespace(abortRequested=lambda: False)
    sys.modules["resources.lib.modules.control"] = ctrl

    for name in ("metacache", "providerscache", "scraper_health"):
        sys.modules["resources.lib.database." + name] = types.ModuleType("resources.lib.database." + name)

    cache_mod = types.ModuleType("resources.lib.database.cache")
    cache_mod.encode_value = lambda x: x
    cache_mod.decode_value = lambda x: x
    sys.modules["resources.lib.database.cache"] = cache_mod

    for name in ("cleandate", "debrid", "string_tools", "source_preferences"):
        sys.modules["resources.lib.modules." + name] = types.ModuleType("resources.lib.modules." + name)

    log_mod = types.ModuleType("resources.lib.modules.log_utils")
    log_mod.LOGDEBUG = 0
    log_mod.LOGWARNING = 1
    log_mod.log = lambda *a, **kw: None
    log_mod.error = lambda *a, **kw: None
    sys.modules["resources.lib.modules.log_utils"] = log_mod

    pm_mod = types.ModuleType("resources.lib.modules.playback_metadata")
    pm_mod.normalize = lambda x: x
    pm_mod.loads_meta = lambda x: x
    sys.modules["resources.lib.modules.playback_metadata"] = pm_mod

    su_mod = types.ModuleType("resources.lib.modules.source_utils")
    su_mod.supported_video_extensions = lambda: []
    su_mod.getFileType = lambda **kw: ""
    su_mod.aliases_check = lambda *a: []
    sys.modules["resources.lib.modules.source_utils"] = su_mod

    pu_mod = types.ModuleType("resources.lib.modules.playable_url")
    pu_mod.playable_url = lambda *a: ""
    sys.modules["resources.lib.modules.playable_url"] = pu_mod

    em_mod = types.ModuleType("resources.lib.modules.episode_mapping")
    em_mod.filter_special_sources = lambda srcs, *a: srcs
    sys.modules["resources.lib.modules.episode_mapping"] = em_mod

    cs_mod = types.ModuleType("resources.lib.cloud_scrapers")
    cs_mod.cloudSources = object
    sys.modules["resources.lib.cloud_scrapers"] = cs_mod

    is_mod = types.ModuleType("resources.lib.internal_scrapers")
    is_mod.internalSources = object
    sys.modules["resources.lib.internal_scrapers"] = is_mod

    spec = importlib.util.spec_from_file_location("sources_tv_year_test_mod", SOURCES_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def _cleanup():
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    return mod, settings, _cleanup


def _make_source(name, quality="1080p", size=1.0, provider="piratebay", info=""):
    return {
        "name": name,
        "quality": quality,
        "size": size,
        "provider": provider,
        "source": "torrent",
        "url": "http://example.com/" + name,
        "direct": False,
        "local": True,
        "info": info,
    }


def _run_sources_filter(mod, srcs, tvshowtitle="Show Name", year="2026", mediatype="episode"):
    obj = mod.Sources.__new__(mod.Sources)
    obj.isPrescrape = True
    obj.mediatype = mediatype
    obj.tvshowtitle = tvshowtitle
    obj.year = year
    obj.meta = {}
    obj.scrape_tmdb = ""
    obj.debrid_resolvers = []
    obj.prem_providers = []
    obj.sources = list(srcs)
    return obj.sourcesFilter()


class TestTvYearTierHelper(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod, cls.settings, cls._cleanup = _load_sources_module()

    @classmethod
    def tearDownClass(cls):
        cls._cleanup()

    def test_exact_year_before_episode_marker(self):
        fn = self.mod.tv_year_tier
        self.assertEqual(fn("Show.Name.2026.S01E01.1080p.WEB-DL", "2026"), 0)
        self.assertEqual(fn("Show Name (2026) S01E01 2160p", "2026"), 0)
        self.assertEqual(fn("Show.Name.2026.Season.1.Complete", "2026"), 0)
        self.assertEqual(fn("Show.Name.2026.Complete.Series", "2026"), 0)

    def test_no_year_before_episode_marker_ignores_airdate_and_resolution(self):
        fn = self.mod.tv_year_tier
        self.assertEqual(fn("Show.Name.S01E01.2026.10.21.1080p", "2026"), 1)
        self.assertEqual(fn("Show.Name.S01E01.2160p.HEVC", "2026"), 1)
        self.assertEqual(fn("Show.Name.Complete.2016.1080p", "2026"), 1)
        self.assertEqual(fn("", "2026"), 1)
        self.assertEqual(fn("Show.Name.2026.S01E01", ""), 1)

    def test_conflicting_year_before_episode_marker(self):
        fn = self.mod.tv_year_tier
        self.assertEqual(fn("Show.Name.2016.S01E01.4K", "2026"), 2)
        self.assertEqual(fn("Show.Name.1999.Season.2.1080p", "2026"), 2)

    def test_title_year_excluded_from_conflict_check(self):
        fn = self.mod.tv_year_tier
        self.assertEqual(fn("1923.S01E01.1080p", "2022", tvshowtitle="1923"), 1)
        self.assertEqual(fn("1923.2022.S01E01.1080p", "2022", tvshowtitle="1923"), 0)


class TestSourcesFilterTvYearSorting(unittest.TestCase):
    def setUp(self):
        self.mod, self.settings, self._cleanup = _load_sources_module()

    def tearDown(self):
        self._cleanup()

    def test_reboot_collision_orders_tier0_then_tier1_then_tier2(self):
        srcs = [
            _make_source("Show.Name.2016.S01E01.2160p", quality="4K", size=8.0),
            _make_source("Show.Name.S01E01.1080p", quality="1080p", size=3.0),
            _make_source("Show.Name.2026.S01E01.720p", quality="720p", size=1.5),
            _make_source("Show.Name.2026.S01E01.1080p", quality="1080p", size=4.0),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle="Show Name", year="2026")
        self.assertEqual(
            [s["name"] for s in result],
            [
                "Show.Name.2026.S01E01.1080p",
                "Show.Name.2026.S01E01.720p",
                "Show.Name.S01E01.1080p",
                "Show.Name.2016.S01E01.2160p",
            ],
        )

    def test_ambiguity_gate_normal_show_preserves_quality_over_imdb_provider(self):
        srcs = [
            _make_source("Normal.Show.S01E01.720p", quality="720p", size=1.0, provider="torrentio"),
            _make_source("Normal.Show.S01E01.2160p", quality="4K", size=8.0, provider="eztv"),
            _make_source("Normal.Show.S01E01.1080p", quality="1080p", size=3.0, provider="mediafusion"),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle="Normal Show", year="2020")
        self.assertEqual(
            [s["name"] for s in result],
            [
                "Normal.Show.S01E01.2160p",
                "Normal.Show.S01E01.1080p",
                "Normal.Show.S01E01.720p",
            ],
        )

    def test_imdb_provider_promoted_to_tier0_during_collision_unless_conflicting(self):
        srcs = [
            _make_source("Reboot.2026.S01E01.720p", quality="720p", size=1.5, provider="eztv"),
            _make_source("Reboot.S01E01.2160p", quality="4K", size=9.0, provider="torrentio"),
            _make_source("Reboot.S01E01.1080p", quality="1080p", size=3.0, provider="eztv"),
            _make_source("Reboot.2016.S01E01.2160p", quality="4K", size=10.0, provider="comet"),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle="Reboot", year="2026")
        self.assertEqual(
            [s["name"] for s in result],
            [
                "Reboot.S01E01.2160p",       # IMDb-matched 4K promoted to Tier 0 -> beats 720p Tier 0
                "Reboot.2026.S01E01.720p",   # Title-scraped Tier 0
                "Reboot.S01E01.1080p",       # Yearless non-IMDb Tier 1
                "Reboot.2016.S01E01.2160p",  # Conflicting year stays Tier 2 even on IMDb provider
            ],
        )

    def test_movie_scrape_does_not_apply_tv_year_sorting(self):
        srcs = [
            _make_source("Movie.2016.2160p", quality="4K", size=10.0),
            _make_source("Movie.2026.720p", quality="720p", size=2.0),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle=None, year="2026", mediatype="movie")
        self.assertEqual(
            [s["name"] for s in result],
            ["Movie.2016.2160p", "Movie.2026.720p"],
        )

    def test_dolby_audio_sort_still_respects_tv_year_tier(self):
        self.settings["source.prefer.dolby.audio"] = "true"
        srcs = [
            _make_source("Reboot.2016.S01E01.2160p", quality="4K", size=9.0, info="ATMOS"),
            _make_source("Reboot.2026.S01E01.1080p", quality="1080p", size=3.0, info="AAC"),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle="Reboot", year="2026")
        self.assertEqual(
            [s["name"] for s in result],
            ["Reboot.2026.S01E01.1080p", "Reboot.2016.S01E01.2160p"],
        )

    def test_codec_and_hdr_priority_preserves_tv_year_tier(self):
        self.settings["source.prioritize.av1"] = "true"
        self.settings["source.prioritize.hevc"] = "true"
        self.settings["source.prioritize.hdrdv"] = "true"
        srcs = [
            _make_source("Reboot.2016.S01E01.2160p", quality="4K", size=9.0, info="AV1 / HEVC / DOLBY-VISION / HDR "),
            _make_source("Reboot.2026.S01E01.1080p", quality="1080p", size=3.0, info="H264"),
        ]
        result = _run_sources_filter(self.mod, srcs, tvshowtitle="Reboot", year="2026")
        self.assertEqual(
            [s["name"] for s in result],
            ["Reboot.2026.S01E01.1080p", "Reboot.2016.S01E01.2160p"],
        )


if __name__ == "__main__":
    unittest.main()
