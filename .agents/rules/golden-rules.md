---
trigger: always_on
description: Operational rules for developing, reviewing, and releasing changes on the plugin.video.umbrella fork.
---

# Development & Release Golden Rules

Operational rules for developing, reviewing, and releasing changes on the `plugin.video.umbrella` fork (`master` branch).

## 1. Always Work Off a Branch

- **Never commit directly to `master` for features or bug fixes.** Every code change starts on a fresh branch cut from the latest `master`.
- **Use clear branch prefixes:**
  - `feat/<short-name>` — new functionality (e.g., `feat/netflix-playnext-stillwatching`)
  - `fix/<short-name>` — bug fixes and regressions (e.g., `fix/v680612-audit-fixes`)
  - `refactor/<short-name>` — internal cleanup with no behavior change
  - `chore/<short-name>` — CI, tests, tooling, or docs
- **Keep one logical scope per branch.** Avoid bundling unrelated refactors with feature work or urgent bug fixes.
- **No release artifacts on feature/fix branches.** Do not bump `.github/fork_release.json`, edit `.github/fork_changelog.txt`, or commit rebuilt `.zip` / `addons.xml` / `addons.xml.md5` files on a feature branch. Keep PR diffs strictly to source code, XML/strings, and tests.
- **Clean up after merge.** Delete the feature branch once it is merged into `master`.

## 2. Pre-Merge Quality Gates (On the Branch)

Every branch must pass all checks before merging into `master`:

1. **Unit tests pass 100%:** Run `python3 -m unittest discover -s .github/tests -p "test_*.py" -v`.
   - Every new feature must include unit tests covering both the happy path and edge cases.
   - Every bug fix must include a regression test that fails without the fix and passes with it.
2. **Python 3.8 compatibility:** Kodi 21 Omega on Android / Nvidia Shield TV Pro runs Python 3.8. Every modified `.py` file must parse cleanly under `ast.parse(..., feature_version=(3, 8))` (no Python 3.9+ built-in generic annotations like `list[str]`, no `X | Y` union syntax without `from __future__ import annotations`, no `match`/`case`).
3. **XML, settings, and strings hygiene:**
   - Every modified skin or settings XML file must parse cleanly with `xml.etree.ElementTree`.
   - `addons/plugin.video.umbrella/resources/settings.xml` must have **zero** duplicate setting IDs.
   - Every new `label` or `help` string ID must exist in `resources/language/resource.language.en_gb/strings.po` with no new duplicate `msgctxt` IDs.
4. **Kodi runtime & lifecycle checks:**
   - Audit every `playerWindow` / `homeWindow` property touched by the change (all writers, readers, and clearers, including Stop, Error, and early-return paths).
   - Verify behavior under both **attached** and **detached** (`playlist.getposition() == -1`, e.g., Home widget) playback.
   - Account for Kodi callback timing races (e.g., `onAVStarted()` firing after `keepAlive()` has already started, or `keepAlive()` exiting on `playlist_skip` before `onPlayBackStopped()`).
5. **CI & Review:** Open a PR into `master`, confirm `.github/workflows/ci.yml` passes, and complete a full diff review before merging.

## 3. Merging to `master` Always Bumps & Rebuilds

`master` is the live repository feed consumed directly by Kodi clients (`repository.umbrella.markstodd`). It must always stay clean, tested, and in sync with its built zips.

When merging a reviewed branch into `master`:

1. **Merge the feature/fix branch** into `master` (PR merge) and pull the latest `master`.
2. **Cut a release branch** from `master` (e.g., `chore/rebuild-v<version>`).
3. **Bump the fork version** in `.github/fork_release.json` and prepend a concise release entry to `.github/fork_changelog.txt`.
4. **Rebuild all repository artifacts** from the repo root:
   ```bash
   python3 .github/scripts/rebuild_repo.py
   ```
   This injects the fork version, `<news>`, and changelog entries at zip-build time and updates `zips/plugin.video.umbrella/plugin.video.umbrella-<version>.zip`, `zips/addons.xml`, and `zips/addons.xml.md5` across `matrix`, `nexus`, and `omega`.
5. **Verify the release build before opening the PR:**
   - `zips/addons.xml.md5` matches the exact MD5 checksum of `zips/addons.xml`.
   - The newly built `.zip` contains zero `.pyc`, `.pyo`, or `__pycache__` entries.
   - Re-run the full unit test suite to confirm nothing regressed.
6. **Open a PR into `master`, merge, and clean up:** Push the release branch, confirm CI passes, merge into `master`, delete the release branch, and verify on-device (Shield TV Pro) via Kodi repository update.

## 4. Keep Source Metadata Clean for Upstream Syncs

- **Never hand-edit fork version suffixes or `<news>` blocks** into `addons/plugin.video.umbrella/addon.xml` or `addons/plugin.video.umbrella/changelog.txt`. Always manage fork releases through `.github/fork_release.json`, `.github/fork_changelog.txt`, and `rebuild_repo.py` so upstream syncs stay conflict-free.
- **Guard fork-owned optimizations during upstream merges.** Always inspect conflicts in fork-enhanced modules (`player.py`, `sources.py`, `metacache.py`, `fanarttv_cache.py`, `artwork.py`, `packcache.py`, `trakt_queue.py`) on a dedicated sync/merge branch before landing on `master`.

## 5. Quick Command Checklist

| Stage | Command |
| :--- | :--- |
| Start a branch | `git checkout master && git pull && git checkout -b feat/<short-name>` |
| Run full test suite | `python3 -m unittest discover -s .github/tests -p "test_*.py" -v` |
| Python 3.8 AST check | `python3 -c "import ast, pathlib; [ast.parse(p.read_text(), feature_version=(3, 8)) for p in pathlib.Path('addons/plugin.video.umbrella').rglob('*.py')]"` |
| Rebuild release zips | `python3 .github/scripts/rebuild_repo.py` |
| Verify `addons.xml.md5` | `md5sum zips/addons.xml && cat zips/addons.xml.md5` |
