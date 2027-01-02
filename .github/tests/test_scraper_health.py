# -*- coding: utf-8 -*-
"""Unit tests for Adaptive Scraper Health, Scoring, Circuit Breaker, Canary Picker & Integration."""

import ast
import os
import random
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ADDON_ROOT = os.path.join(REPO_ROOT, "addons", "plugin.video.umbrella")
if ADDON_ROOT not in sys.path:
    sys.path.insert(0, ADDON_ROOT)

import json
from resources.lib.database import scraper_health as sh


def encode_value(obj):
    return "__UMBRELLA_JSON__:" + json.dumps(obj, separators=(",", ":"))


class TestScraperHealthScoringAndStateMachine(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "enabled": True,
            "tiered": False,
            "bg_probes": True,
            "t1_grace_ms": 2500,
            "halflife_hours": 168.0,
            "sinbin_max_hours": 72.0,
            "dead_max_hours": 168.0,
            "stale_check_hours": 12.0,
        }

    def test_fast_success_promotes_to_preferred_and_updates_ewma(self):
        now = 1_700_000_000.0
        rec = sh.new_record("external.torrentio")
        rec = sh.apply_outcome(rec, sh.OUTCOME_FAST_OK, elapsed_ms=400.0, result_count=12, now=now, config=self.cfg)
        self.assertEqual(rec["state"], sh.STATE_PREFERRED)
        self.assertAlmostEqual(rec["score"], 80.0, places=2)
        self.assertAlmostEqual(rec["ewma_ms"], 400.0, places=2)
        self.assertEqual(rec["queries"], 1)
        self.assertEqual(rec["hits"], 1)

        rec = sh.apply_outcome(rec, sh.OUTCOME_FAST_OK, elapsed_ms=800.0, result_count=5, now=now + 60, config=self.cfg)
        # EWMA = 0.25 * 800 + 0.75 * 400 = 500
        self.assertAlmostEqual(rec["ewma_ms"], 500.0, places=2)
        self.assertAlmostEqual(rec["score"], 90.0, places=1)

    def test_unverified_empty_cannot_promote_to_tier1(self):
        now = 1_700_000_000.0
        rec = sh.new_record("external.silentbroken")
        for i in range(5):
            rec = sh.apply_outcome(rec, sh.OUTCOME_UNVERIFIED_EMPTY, elapsed_ms=150.0, result_count=0, now=now + i * 10, config=self.cfg)
        self.assertEqual(rec["state"], sh.STATE_ACTIVE)
        self.assertAlmostEqual(rec["score"], 70.0, places=1)

    def test_hard_dead_trips_sinbin_then_dead_with_long_backoff(self):
        now = 1_700_000_000.0
        rec = sh.new_record("external.deadsite")
        # 1st hard dead: 70 - 50 = 20 -> SIN_BINNED
        rec = sh.apply_outcome(rec, sh.OUTCOME_HARD_DEAD, elapsed_ms=200.0, error_msg="HTTP 403 (Cloudflare)", now=now, config=self.cfg)
        self.assertEqual(rec["state"], sh.STATE_SIN_BINNED)
        self.assertEqual(rec["consecutive_fails"], 1)
        self.assertEqual(rec["trip_count"], 1)
        self.assertGreater(rec["cooldown_until"], now + 3000)

        # Failed recovery probe -> DEAD with longer backoff (48h on trip 2)
        t2 = rec["cooldown_until"] + 10
        rec = sh.apply_outcome(rec, sh.OUTCOME_HARD_DEAD, elapsed_ms=200.0, error_msg="HTTP 403 (Cloudflare)", now=t2, is_probe=True, config=self.cfg)
        self.assertEqual(rec["state"], sh.STATE_DEAD)
        self.assertEqual(rec["trip_count"], 2)
        cooldown_hours = (rec["cooldown_until"] - t2) / 3600.0
        self.assertGreaterEqual(cooldown_hours, 45.0)
        self.assertLessEqual(cooldown_hours, 51.0)

        # Repeated failures cap at dead_max_hours (168h / 7d, or up to 720h when configured)
        long_cfg = dict(self.cfg, dead_max_hours=336.0)
        for _ in range(5):
            t2 = rec["cooldown_until"] + 10
            rec = sh.apply_outcome(rec, sh.OUTCOME_HARD_DEAD, elapsed_ms=200.0, now=t2, is_probe=True, config=long_cfg)
        capped_hours = (rec["cooldown_until"] - t2) / 3600.0
        self.assertGreaterEqual(capped_hours, 315.0)
        self.assertLessEqual(capped_hours, 355.0)

    def test_rate_limit_429_does_not_mark_dead(self):
        now = 1_700_000_000.0
        rec = sh.new_record("external.ratelimited")
        for i in range(4):
            rec = sh.apply_outcome(rec, sh.OUTCOME_RATE_LIMITED, elapsed_ms=300.0, error_msg="HTTP 429", now=now + i * 60, config=self.cfg)
        self.assertEqual(rec["state"], sh.STATE_SIN_BINNED)
        self.assertGreaterEqual(rec["score"], 20.0)

    def test_halflife_decay_applies_to_healthy_but_never_bypasses_sinbin_or_dead(self):
        now = 1_700_000_000.0
        preferred = sh.new_record("external.fast")
        preferred.update({"score": 90.0, "state": sh.STATE_PREFERRED, "last_updated_ts": now})
        # After 1 half-life (168h), 90 decays halfway to 70 -> 80
        eff = sh.effective_score(preferred, now=now + 168 * 3600, halflife_hours=168.0)
        self.assertAlmostEqual(eff, 80.0, places=2)

        # DEAD at score 10 must NOT decay into ACTIVE after 1000 hours
        dead = sh.new_record("external.dead")
        dead.update({"score": 10.0, "state": sh.STATE_DEAD, "last_updated_ts": now})
        eff_dead = sh.effective_score(dead, now=now + 1000 * 3600, halflife_hours=168.0)
        self.assertAlmostEqual(eff_dead, 10.0, places=2)

    def test_recovery_probe_transitions_to_active_at_60_and_initial_seed_populates_tiers(self):
        now = 1_700_000_000.0
        # Initial seed: fast -> PREFERRED immediately, dead -> DEAD immediately
        fast_seed = sh.apply_outcome(
            sh.new_record("external.seedfast"), sh.OUTCOME_FAST_OK, elapsed_ms=320.0,
            result_count=8, now=now, is_probe=True, is_initial_seed=True, config=self.cfg
        )
        self.assertEqual(fast_seed["state"], sh.STATE_PREFERRED)
        self.assertAlmostEqual(fast_seed["score"], 85.0, places=1)

        dead_seed = sh.apply_outcome(
            sh.new_record("external.seeddead"), sh.OUTCOME_HARD_DEAD, elapsed_ms=120.0,
            error_msg="DNS error", now=now, is_probe=True, is_initial_seed=True, config=self.cfg
        )
        self.assertEqual(dead_seed["state"], sh.STATE_DEAD)
        self.assertGreater(dead_seed["cooldown_until"], now)

        # Later recovery probe succeeds -> ACTIVE at score 60 (must earn >=80 organically)
        recovered = sh.apply_outcome(
            dead_seed, sh.OUTCOME_FAST_OK, elapsed_ms=350.0, result_count=4,
            now=dead_seed["cooldown_until"] + 5, is_probe=True, is_initial_seed=False, config=self.cfg
        )
        self.assertEqual(recovered["state"], sh.STATE_ACTIVE)
        self.assertAlmostEqual(recovered["score"], 60.0, places=1)
        self.assertEqual(recovered["cooldown_until"], 0.0)
        self.assertEqual(recovered["trip_count"], 0)

    def test_zombie_zero_yield_capped_at_active(self):
        now = 1_700_000_000.0
        rec = sh.new_record("external.zombie")
        rec.update({"score": 95.0, "state": sh.STATE_ACTIVE, "queries": 35, "hits": 0, "last_updated_ts": now})
        rec = sh.apply_outcome(rec, sh.OUTCOME_FAST_OK, elapsed_ms=200.0, result_count=0, now=now + 60, config=self.cfg)
        self.assertEqual(rec["state"], sh.STATE_ACTIVE)


class TestAggregationOutageGuardAndPartitioning(unittest.TestCase):
    def test_episode_multi_thread_aggregation_prevents_triple_penalty(self):
        raw = [
            {"provider_id": "external.p1", "outcome": sh.OUTCOME_TIMEOUT, "elapsed_ms": 5000, "result_count": 0, "error_msg": "Timeout"},
            {"provider_id": "external.p1", "outcome": sh.OUTCOME_TIMEOUT, "elapsed_ms": 5000, "result_count": 0, "error_msg": "Timeout"},
            {"provider_id": "external.p1", "outcome": sh.OUTCOME_TIMEOUT, "elapsed_ms": 5000, "result_count": 0, "error_msg": "Timeout"},
            {"provider_id": "external.p2", "outcome": sh.OUTCOME_TIMEOUT, "elapsed_ms": 5000, "result_count": 0, "error_msg": "Timeout"},
            {"provider_id": "external.p2", "outcome": sh.OUTCOME_FAST_OK, "elapsed_ms": 400, "result_count": 3, "error_msg": ""},
        ]
        agg = sh.aggregate_provider_outcomes(raw)
        self.assertEqual(len(agg), 2)
        self.assertEqual(agg["external.p1"]["outcome"], sh.OUTCOME_TIMEOUT)
        # If one thread (e.g. single ep) succeeded cleanly, provider is clean overall
        self.assertEqual(agg["external.p2"]["outcome"], sh.OUTCOME_FAST_OK)
        self.assertEqual(agg["external.p2"]["result_count"], 3)

    def test_global_outage_guard_suppresses_penalties(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "health.db")
            now = 1_700_000_000.0
            initial = []
            for i in range(5):
                r = sh.new_record("external.prov%d" % i)
                r.update({"score": 88.0, "state": sh.STATE_PREFERRED, "queries": 10, "hits": 8, "last_updated_ts": now - 60})
                initial.append(r)
            sh.commit_batch(initial, db_path=db_path)

            # 4 out of 5 healthy providers fail (80% >= 60%) -> network blip!
            raw = [
                {"provider_id": "external.prov0", "outcome": sh.OUTCOME_TIMEOUT, "elapsed_ms": 5000, "result_count": 0},
                {"provider_id": "external.prov1", "outcome": sh.OUTCOME_ERROR, "elapsed_ms": 200, "result_count": 0},
                {"provider_id": "external.prov2", "outcome": sh.OUTCOME_HARD_DEAD, "elapsed_ms": 100, "result_count": 0},
                {"provider_id": "external.prov3", "outcome": sh.OUTCOME_TIMEOUT, "elapsed_ms": 5000, "result_count": 0},
                {"provider_id": "external.prov4", "outcome": sh.OUTCOME_FAST_OK, "elapsed_ms": 300, "result_count": 5},
            ]
            res = sh.record_scrape_results(raw, now=now, db_path=db_path)
            self.assertTrue(res["outage_guard"])
            after = sh.load_all(db_path=db_path)
            # Failed providers must NOT be penalized
            for i in range(4):
                self.assertEqual(after["external.prov%d" % i]["state"], sh.STATE_PREFERRED)
                self.assertEqual(after["external.prov%d" % i]["consecutive_fails"], 0)
            # Clean provider still got its update
            self.assertGreater(after["external.prov4"]["score"], 88.0)

    def test_partition_exempts_cloud_internal_honors_overrides_and_safety_valve(self):
        now = 1_700_000_000.0
        source_dict = [
            ("rd_cloud", object()),
            ("easynews", object()),
            ("fast_ext", object()),
            ("slow_ext", object()),
            ("binned_ext", object()),
            ("dead_ext", object()),
            ("pinned_dead", object()),
            ("excluded_fast", object()),
            ("unseen_ext", object()),
        ]
        origins = {
            "rd_cloud": "cloud",
            "easynews": "internal",
            "fast_ext": "external",
            "slow_ext": "external",
            "binned_ext": "external",
            "dead_ext": "external",
            "pinned_dead": "external",
            "excluded_fast": "external",
            "unseen_ext": "external",
        }
        health_map = {
            "external.fast_ext": dict(sh.new_record("external.fast_ext"), state=sh.STATE_PREFERRED, score=92.0, ewma_ms=350.0, queries=5, hits=5, last_updated_ts=now),
            "external.slow_ext": dict(sh.new_record("external.slow_ext"), state=sh.STATE_ACTIVE, score=68.0, ewma_ms=2200.0, queries=5, hits=4, last_updated_ts=now),
            "external.binned_ext": dict(sh.new_record("external.binned_ext"), state=sh.STATE_SIN_BINNED, score=25.0, cooldown_until=now + 3600),
            "external.dead_ext": dict(sh.new_record("external.dead_ext"), state=sh.STATE_DEAD, score=5.0, cooldown_until=now + 86400),
            "external.pinned_dead": dict(sh.new_record("external.pinned_dead"), state=sh.STATE_DEAD, score=5.0, override="pin"),
            "external.excluded_fast": dict(sh.new_record("external.excluded_fast"), state=sh.STATE_PREFERRED, score=99.0, override="exclude"),
        }
        plan = sh.partition_providers(source_dict, origins, health_map, now=now)
        t1_names = [i[0] for i in plan["tier1"]]
        t2_names = [i[0] for i in plan["tier2"]]

        self.assertIn("rd_cloud", t1_names)
        self.assertIn("easynews", t1_names)
        self.assertIn("fast_ext", t1_names)
        self.assertIn("pinned_dead", t1_names)
        self.assertIn("slow_ext", t2_names)
        self.assertIn("unseen_ext", t2_names)
        self.assertNotIn("binned_ext", t1_names + t2_names)
        self.assertNotIn("dead_ext", t1_names + t2_names)
        self.assertNotIn("excluded_fast", t1_names + t2_names)
        self.assertFalse(plan["stats"]["safety_valve"])

        # Safety valve when ALL external providers are binned/dead
        only_dead = [("binned_ext", object()), ("dead_ext", object())]
        valve_plan = sh.partition_providers(only_dead, origins, health_map, now=now)
        self.assertTrue(valve_plan["stats"]["safety_valve"])
        self.assertEqual(len(valve_plan["tier2"]), 2)


class TestHttpObserverCanaryAndBackgroundTargets(unittest.TestCase):
    def test_http_observer_thread_isolation_and_classification(self):
        with sh.observe_provider("external.cf_site") as obs:
            obs.record_response(403, {"server": "cloudflare", "cf-ray": "abc"}, "<html>Just a moment...</html>")
            # Another thread has no active observer
            other_obs = []
            t = threading.Thread(target=lambda: other_obs.append(getattr(sh._thread_obs, "current", None)))
            t.start()
            t.join()
            self.assertEqual(other_obs, [None])
            outcome, err = sh.classify_call_outcome(180.0, 0, obs=obs)
            self.assertEqual(outcome, sh.OUTCOME_HARD_DEAD)
            self.assertIn("Cloudflare", err)

        with sh.observe_provider("external.dns_dead") as obs2:
            obs2.record_exception(socket.gaierror(-2, "Name or service not known"))
            outcome, err = sh.classify_call_outcome(50.0, 0, obs=obs2)
            self.assertEqual(outcome, sh.OUTCOME_HARD_DEAD)
            self.assertIn("DNS", err)

        # Mirror fallback: first request 503, second request 200 OK -> FAST_OK
        with sh.observe_provider("external.mirror_ok") as obs3:
            obs3.record_response(503, {}, "")
            obs3.record_response(200, {}, "{}")
            outcome, _ = sh.classify_call_outcome(500.0, 0, obs=obs3)
            self.assertEqual(outcome, sh.OUTCOME_FAST_OK)

    def test_dynamic_canary_filters_1_to_10_years_and_falls_back_to_evergreen(self):
        with tempfile.TemporaryDirectory() as tmp:
            p_db = os.path.join(tmp, "providers.db")
            m_db = os.path.join(tmp, "metadata.db")

            # Empty / missing DBs -> evergreen fallback
            fallback = sh.pick_canary("movie", providercache_path=p_db, metacache_path=m_db, current_year=2026)
            self.assertIn("imdb", fallback)
            self.assertTrue(fallback["imdb"].startswith("tt"))

            # Populate providers.db + metadata.db with 3 movies: too new (2026), valid (2021), too old (2005)
            pcon = sqlite3.connect(p_db)
            pcon.execute("CREATE TABLE rel_src (source TEXT, imdb_id TEXT, season TEXT, episode TEXT, hosts TEXT, added TEXT)")
            pcon.executemany(
                "INSERT INTO rel_src VALUES (?, ?, '', '', ?, ?)",
                [
                    ("torrentio", "tt9990001", "[1]", "2026-12-30 10:00:00.000000"),
                    ("torrentio", "tt9990002", "[1]", "2026-12-30 11:00:00.000000"),
                    ("torrentio", "tt9990003", "[1]", "2026-12-30 12:00:00.000000"),
                ],
            )
            pcon.commit()
            pcon.close()

            mcon = sqlite3.connect(m_db)
            mcon.execute("CREATE TABLE meta (imdb TEXT, tmdb TEXT, tvdb TEXT, lang TEXT, user TEXT, item TEXT, time TEXT)")
            mcon.executemany(
                "INSERT INTO meta VALUES (?, '', '', 'en', '', ?, '1700000000')",
                [
                    ("tt9990001", encode_value({"title": "Too New Movie", "year": "2026"})),
                    ("tt9990002", encode_value({"title": "Sweet Spot Movie", "year": "2021"})),
                    ("tt9990003", encode_value({"title": "Too Old Movie", "year": "2005"})),
                ],
            )
            mcon.commit()
            mcon.close()

            cands = sh._load_dynamic_canaries("movie", providercache_path=p_db, metacache_path=m_db, current_year=2026)
            self.assertEqual(len(cands), 1)
            self.assertEqual(cands[0]["title"], "Sweet Spot Movie")
            self.assertEqual(cands[0]["imdb"], "tt9990002")

            # Forced RNG < 0.75 picks dynamic candidate
            picked = sh.pick_canary(
                "movie", providercache_path=p_db, metacache_path=m_db,
                current_year=2026, rng=random.Random(0)
            )
            self.assertIn(picked["title"], ("Sweet Spot Movie",) + tuple(c["title"] for c in sh.EVERGREEN_MOVIE_CANARIES))

    def test_background_probe_target_priority(self):
        now = 1_700_000_000.0
        dummy = object()
        enabled = [
            ("external.stale_ok", "stale_ok", dummy),
            ("external.expired_dead", "expired_dead", dummy),
            ("external.fresh_ok", "fresh_ok", dummy),
            ("external.brand_new", "brand_new", dummy),
            ("external.excluded_dead", "excluded_dead", dummy),
        ]
        health_map = {
            "external.stale_ok": dict(sh.new_record("external.stale_ok"), state=sh.STATE_PREFERRED, last_ok_ts=now - 20 * 3600),
            "external.expired_dead": dict(sh.new_record("external.expired_dead"), state=sh.STATE_DEAD, cooldown_until=now - 60),
            "external.fresh_ok": dict(sh.new_record("external.fresh_ok"), state=sh.STATE_PREFERRED, last_ok_ts=now - 600),
            "external.excluded_dead": dict(sh.new_record("external.excluded_dead"), state=sh.STATE_DEAD, cooldown_until=now - 60, override="exclude"),
        }
        targets = sh.select_background_probe_targets(enabled, health_map, now=now, max_count=3)
        self.assertEqual([t[0] for t in targets], ["external.brand_new", "external.expired_dead", "external.stale_ok"])
        self.assertEqual([t[3] for t in targets], ["seed", "recover", "stale"])

    def test_settings_xml_and_modified_python_syntax(self):
        settings_path = os.path.join(ADDON_ROOT, "resources", "settings.xml")
        tree = ET.parse(settings_path)
        root = tree.getroot()
        cache_cat = root.find(".//category[@id='cache']")
        self.assertIsNotNone(cache_cat)
        ids = {el.attrib.get("id") for el in cache_cat.findall(".//setting")}
        for expected in (
            "scraper.health.enabled",
            "scraper.health.bg_probes",
            "scraper.health.tiered",
            "scraper.health.t1_grace_ms",
            "scraper.health.halflife_hours",
            "scraper.health.sinbin_max_hours",
            "scraper.health.dead_max_hours",
            "scraper.health.stale_check_hours",
            "scraper.health.action.seed",
            "scraper.health.action.status",
            "scraper.health.action.reprobe",
            "scraper.health.action.reset",
        ):
            self.assertIn(expected, ids)

        for rel in (
            "service.py",
            "resources/lib/database/scraper_health.py",
            "resources/lib/modules/control.py",
            "resources/lib/modules/sources.py",
            "resources/lib/modules/router.py",
            "resources/lib/menus/navigator.py",
        ):
            full = os.path.join(ADDON_ROOT, rel)
            with open(full, "r", encoding="utf-8") as fh:
                ast.parse(fh.read(), filename=full)


class TestWakeFromSleepAndConnectivityGuards(unittest.TestCase):
    def setUp(self):
        self.sh = sys.modules["resources.lib.database.scraper_health"]
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "scraper_health.db")
        self.sh._last_bg_probe_ts = 0.0

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_bg_probe_skips_when_offline_preflight(self):
        from unittest import mock
        with mock.patch.object(self.sh, "load_external_providers") as load_ext, \
             mock.patch.object(self.sh, "commit_batch") as commit_mock:
            count = self.sh.run_background_probe_tick(
                db_path=self.db_path,
                connectivity_check=lambda: False,
            )
            self.assertEqual(count, 0)
            load_ext.assert_not_called()
            commit_mock.assert_not_called()

    def test_bg_probe_aborts_and_restores_half_open_on_mid_tick_offline(self):
        from unittest import mock
        pid = "ext:torrentio"
        orig_rec = self.sh.new_record(pid)
        orig_rec["state"] = self.sh.STATE_SIN_BINNED
        orig_rec["sinbin_until"] = 0.0
        self.sh.commit_batch([orig_rec], db_path=self.db_path)

        conn_results = iter([True, False])
        with mock.patch.object(self.sh, "load_external_providers", return_value=[("torrentio", object())]), \
             mock.patch.object(self.sh, "select_background_probe_targets", return_value=[(pid, "torrentio", object(), "recover")]), \
             mock.patch.object(self.sh, "probe_single_provider", return_value={
                 "outcome": next(iter(self.sh.FAILURE_OUTCOMES)),
                 "elapsed_ms": 120.0,
                 "result_count": 0,
                 "error_msg": "NameResolutionError",
             }):
            count = self.sh.run_background_probe_tick(
                db_path=self.db_path,
                connectivity_check=lambda: next(conn_results),
            )
            self.assertEqual(count, 0)

        restored = self.sh.load_all(db_path=self.db_path)[pid]
        self.assertEqual(restored["state"], self.sh.STATE_SIN_BINNED)

    def test_bg_probe_commits_genuine_dns_failure_when_online(self):
        from unittest import mock
        pid = "ext:torrentio"
        orig_rec = self.sh.new_record(pid)
        orig_rec["state"] = self.sh.STATE_SIN_BINNED
        orig_rec["sinbin_until"] = 0.0
        self.sh.commit_batch([orig_rec], db_path=self.db_path)

        with mock.patch.object(self.sh, "is_bg_probes_enabled", return_value=True), \
             mock.patch.object(self.sh, "_is_kodi_busy_for_probes", return_value=False), \
             mock.patch.object(self.sh, "load_external_providers", return_value=[("torrentio", object())]), \
             mock.patch.object(self.sh, "select_background_probe_targets", return_value=[(pid, "torrentio", object(), "recover")]), \
             mock.patch.object(self.sh, "probe_single_provider", return_value={
                 "outcome": next(iter(self.sh.FAILURE_OUTCOMES)),
                 "elapsed_ms": 120.0,
                 "result_count": 0,
                 "error_msg": "NameResolutionError",
             }):
            count = self.sh.run_background_probe_tick(
                db_path=self.db_path,
                connectivity_check=lambda: True,
            )
            self.assertEqual(count, 1)

        updated = self.sh.load_all(db_path=self.db_path)[pid]
        self.assertIn(updated["state"], (self.sh.STATE_SIN_BINNED, self.sh.STATE_DEAD))

    def test_heal_only_on_all_providers_heals_clean_and_ignores_failures(self):
        sources_path = os.path.join(ADDON_ROOT, "resources", "lib", "modules", "sources.py")
        with open(sources_path, "r", encoding="utf-8") as fh:
            src_code = fh.read()
        self.assertIn("self._health_heal_only = True", src_code)
        self.assertIn("if getattr(self, '_health_heal_only', False):", src_code)

        pid_clean = "ext:torrentio"
        pid_fail = "ext:comet"
        rec_clean = self.sh.new_record(pid_clean)
        rec_clean["state"] = self.sh.STATE_SIN_BINNED
        rec_fail = self.sh.new_record(pid_fail)
        rec_fail["state"] = self.sh.STATE_ACTIVE
        self.sh.commit_batch([rec_clean, rec_fail], db_path=self.db_path)

        clean_outcome = next(o for o in sorted(self.sh.CLEAN_OUTCOMES) if "EMPTY" not in o)
        records = [
            {"provider_id": pid_clean, "outcome": clean_outcome, "elapsed_ms": 300.0, "result_count": 5, "error_msg": ""},
            {"provider_id": pid_fail, "outcome": next(iter(self.sh.FAILURE_OUTCOMES)), "elapsed_ms": 100.0, "result_count": 0, "error_msg": "dns"},
        ]
        clean_only = [r for r in records if r["outcome"] in self.sh.CLEAN_OUTCOMES]
        self.assertEqual(len(clean_only), 1)
        self.assertEqual(clean_only[0]["provider_id"], pid_clean)
        hmap = self.sh.load_all(db_path=self.db_path)
        healed = self.sh.apply_outcome(
            hmap[pid_clean],
            outcome=clean_outcome,
            elapsed_ms=300.0,
            result_count=5,
            error_msg="",
        )
        self.sh.commit_batch([healed], db_path=self.db_path)

        after = self.sh.load_all(db_path=self.db_path)
        self.assertIn(after[pid_clean]["state"], (self.sh.STATE_ACTIVE, self.sh.STATE_PREFERRED))
        self.assertEqual(after[pid_fail]["state"], self.sh.STATE_ACTIVE)

    def test_live_heal_only_recovers_low_score_dead_provider(self):
        now = time.time()
        rec = {
            "provider_id": "dead_low_score",
            "state": self.sh.STATE_DEAD,
            "score": 15.0,
            "ewma_ms": 500.0,
            "consecutive_fails": 4,
            "clean_streak": 0,
            "trip_count": 3,
            "cooldown_until": now + 43200.0,
            "last_updated_ts": now - 100.0,
            "last_ok_ts": now - 5000.0,
            "last_probe_ts": now - 1000.0,
            "queries": 10,
            "hits": 2,
            "last_error": "timeout",
        }
        healed = self.sh.apply_outcome(
            rec,
            outcome=self.sh.OUTCOME_FAST_OK,
            elapsed_ms=250.0,
            result_count=3,
            error_msg="",
            is_probe=False,
        )
        self.assertEqual(healed["state"], self.sh.STATE_ACTIVE)
        self.assertGreaterEqual(healed["score"], 60.0)
        self.assertEqual(healed["cooldown_until"], 0.0)
        self.assertEqual(healed["trip_count"], 2)

    def test_service_wake_grace_window_syntax_and_logic(self):
        svc_path = os.path.join(ADDON_ROOT, "service.py")
        with open(svc_path, "r", encoding="utf-8") as fh:
            svc_code = fh.read()
        ast.parse(svc_code, filename=svc_path, feature_version=(3, 8))
        self.assertIn("if gap > 15.0:", svc_code)
        self.assertIn("wake_grace_until = time.monotonic() + 60.0", svc_code)
        self.assertIn("if due_poll and time.monotonic() >= wake_grace_until and not control.monitor.abortRequested():", svc_code)


if __name__ == "__main__":
    unittest.main()
