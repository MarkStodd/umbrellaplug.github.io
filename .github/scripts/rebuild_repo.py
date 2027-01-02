#!/usr/bin/env python3
"""Rebuild Kodi repository zips, addons.xml, and addons.xml.md5 for matrix/nexus/omega.

Run from the repository root after modifying plugin.video.umbrella or merging upstream.
Reads .github/fork_release.json and .github/fork_changelog.txt (or optional --suffix /
FORK_VERSION_SUFFIX) to inject the fork version suffix, <news> block, and changelog.txt
entries at zip-build time while leaving source addon.xml and changelog.txt 100% clean
for conflict-free upstream merges.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
import zipfile

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
KODI_BRANCHES = ("matrix", "nexus", "omega")
ADDON_ID = "plugin.video.umbrella"
EXCLUDE_DIRS = {"__pycache__", ".git", ".pytest_cache"}
EXCLUDE_EXTS = (".pyc", ".pyo", ".DS_Store")
EXCLUDE_NAMES = {"Thumbs.db", "thumbs.db", "desktop.ini"}
RELEASE_FILE = os.path.join(REPO_ROOT, ".github", "fork_release.json")
CHANGELOG_FILE = os.path.join(REPO_ROOT, ".github", "fork_changelog.txt")
SUFFIX_FILE = os.path.join(REPO_ROOT, ".github", "fork_version_suffix")


def _atomic_write_bytes(path, data):
    tmp_path = path + ".tmp"
    with open(tmp_path, "wb") as fh:
        fh.write(data)
    os.replace(tmp_path, path)


def _atomic_write_text(path, text):
    _atomic_write_bytes(path, text.encode("utf-8"))


def read_release_config(path=RELEASE_FILE):
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            if isinstance(data, dict):
                return data
    return {}


def sync_release_json(base_version, path=RELEASE_FILE):
    """Update fork_release.json atomically when upstream bumps base_version."""
    cfg = read_release_config(path)
    if not cfg:
        cfg = {"base_version": base_version, "suffix": ".1", "default_new_base_suffix": ".1"}
        _atomic_write_text(path, json.dumps(cfg, indent=2) + "\n")
        return cfg, True
    cfg_base = str(cfg.get("base_version") or "").strip()
    if cfg_base != base_version:
        default_suffix = str(cfg.get("default_new_base_suffix") or ".1").strip()
        cfg["base_version"] = base_version
        cfg["suffix"] = default_suffix
        _atomic_write_text(path, json.dumps(cfg, indent=2) + "\n")
        return cfg, True
    return cfg, False


def read_fork_changelog(path=CHANGELOG_FILE):
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    return ""


def truncate_news(fork_changelog, max_releases=5):
    """Keep only the most recent release entries for addon.xml <news>."""
    if not fork_changelog or not fork_changelog.strip():
        return ""
    text = fork_changelog.strip()
    if max_releases <= 0:
        return ""
    if "[B]" in text:
        blocks = [b.strip() for b in re.split(r"(?m)^(?=\[B\])", text) if b.strip()]
    else:
        blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    return "\n\n".join(blocks[:max_releases])


def read_fork_suffix(cli_suffix=None):
    if cli_suffix is not None:
        return cli_suffix.strip()
    env_val = os.environ.get("FORK_VERSION_SUFFIX")
    if env_val is not None:
        return env_val.strip()
    if os.path.isfile(SUFFIX_FILE):
        with open(SUFFIX_FILE, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    return ""


def resolve_fork_suffix(base_version, cli_suffix=None, release_cfg=None):
    """Resolve fork suffix for base_version.

    Priority: explicit --suffix > FORK_VERSION_SUFFIX env > fork_release.json > legacy fork_version_suffix.
    When upstream bumps base_version past fork_release.json's base_version, automatically resets
    to default_new_base_suffix (e.g. '.1') so upstream 6.8.05 builds as 6.8.05.1.
    """
    if cli_suffix is not None:
        return cli_suffix.strip()
    env_val = os.environ.get("FORK_VERSION_SUFFIX")
    if env_val is not None:
        return env_val.strip()
    cfg = read_release_config() if release_cfg is None else release_cfg
    if cfg:
        cfg_base = str(cfg.get("base_version") or "").strip()
        if cfg_base and base_version == cfg_base:
            return str(cfg.get("suffix") or "").strip()
        return str(cfg.get("default_new_base_suffix") or ".1").strip()
    return read_fork_suffix(None)


def get_addon_version(addon_xml_path):
    tree = ET.parse(addon_xml_path)
    root = tree.getroot()
    version = root.attrib.get("version")
    if not version:
        raise ValueError("Missing version attribute in %s" % addon_xml_path)
    return version.strip()


def apply_version_suffix(base_version, suffix):
    if not suffix:
        return base_version
    norm = suffix if suffix.startswith(".") else "." + suffix
    if base_version.endswith(norm):
        return base_version
    return base_version + norm


def patch_addon_xml_version(xml_bytes, new_version):
    text = xml_bytes.decode("utf-8")
    updated, count = re.subn(
        r'(<addon\b[^>]*\bversion=")([^"]+)(")',
        lambda m: "%s%s%s" % (m.group(1), new_version, m.group(3)),
        text,
        count=1,
    )
    if count != 1:
        raise ValueError("Failed to patch version attribute in addon.xml")
    return updated.encode("utf-8")


def patch_addon_xml(xml_bytes, new_version=None, fork_news=None):
    out = xml_bytes
    if new_version:
        out = patch_addon_xml_version(out, new_version)
    if fork_news and fork_news.strip():
        text = out.decode("utf-8")
        escaped_news = xml_escape(fork_news.strip())
        first_line = escaped_news.splitlines()[0]

        def _inject_news(match):
            existing = match.group(2).strip()
            if first_line in existing:
                return match.group(0)
            combined = escaped_news + ("\n\n" + existing if existing else "")
            return "%s\n%s\n%s" % (match.group(1), combined, match.group(3))

        text, count = re.subn(
            r"(<news\b[^>]*>)(.*?)(</news>)",
            _inject_news,
            text,
            count=1,
            flags=re.DOTALL,
        )
        if count == 0:
            def _inject_self_closing(match):
                attrs = match.group(1).rstrip()
                return "<news%s>\n%s\n</news>" % (attrs, escaped_news)

            text, count = re.subn(
                r"<news\b([^>]*)/>",
                _inject_self_closing,
                text,
                count=1,
            )
        if count != 1:
            raise ValueError("Failed to patch <news> element in addon.xml")
        out = text.encode("utf-8")
    # Validate well-formed XML before writing to zip or addons.xml.
    ET.fromstring(out)
    return out


def prepend_changelog(changelog_bytes, fork_changelog):
    if not fork_changelog or not fork_changelog.strip():
        return changelog_bytes
    existing = changelog_bytes.decode("utf-8")
    header = fork_changelog.strip()
    first_line = header.splitlines()[0]
    if existing.lstrip().startswith(first_line):
        return changelog_bytes
    combined = header + "\n\n" + existing.lstrip()
    return combined.encode("utf-8")


def build_addon_zip(src_dir, zip_path, target_version=None, fork_news=None, fork_changelog=None):
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    tmp_path = zip_path + ".tmp"
    addon_xml_abs = os.path.abspath(os.path.join(src_dir, "addon.xml"))
    changelog_abs = os.path.abspath(os.path.join(src_dir, "changelog.txt"))
    fullchangelog_abs = os.path.abspath(os.path.join(src_dir, "fullchangelog.txt"))
    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for dirpath, dirnames, filenames in os.walk(src_dir):
            dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
            for fname in sorted(filenames):
                if fname in EXCLUDE_NAMES or fname.endswith(EXCLUDE_EXTS):
                    continue
                full_path = os.path.join(dirpath, fname)
                full_abs = os.path.abspath(full_path)
                arcname = os.path.relpath(full_path, os.path.dirname(src_dir)).replace(os.sep, "/")
                if (target_version or fork_news) and full_abs == addon_xml_abs:
                    with open(full_path, "rb") as fh:
                        patched = patch_addon_xml(fh.read(), new_version=target_version, fork_news=fork_news)
                    zf.writestr(arcname, patched)
                elif fork_changelog and full_abs in (changelog_abs, fullchangelog_abs):
                    with open(full_path, "rb") as fh:
                        patched = prepend_changelog(fh.read(), fork_changelog)
                    zf.writestr(arcname, patched)
                else:
                    zf.write(full_path, arcname)
    os.replace(tmp_path, zip_path)


def rebuild_addons_xml(zips_dir):
    addons_root = ET.Element("addons")
    for entry in sorted(os.listdir(zips_dir)):
        entry_path = os.path.join(zips_dir, entry)
        addon_xml = os.path.join(entry_path, "addon.xml")
        if os.path.isdir(entry_path) and os.path.isfile(addon_xml):
            tree = ET.parse(addon_xml)
            addons_root.append(tree.getroot())
    xml_bytes = ET.tostring(addons_root, encoding="utf-8", xml_declaration=True)
    addons_xml_path = os.path.join(zips_dir, "addons.xml")
    _atomic_write_bytes(addons_xml_path, xml_bytes)
    md5_hex = hashlib.md5(xml_bytes).hexdigest()
    md5_path = os.path.join(zips_dir, "addons.xml.md5")
    _atomic_write_text(md5_path, md5_hex)
    return md5_hex


def rebuild_branch(branch=None, suffix=None, release_cfg=None, fork_changelog=None):
    src_dir = os.path.join(REPO_ROOT, branch, ADDON_ID) if branch else os.path.join(REPO_ROOT, "addons", ADDON_ID)
    zips_dir = os.path.join(REPO_ROOT, branch, "zips") if branch else os.path.join(REPO_ROOT, "zips")
    if not os.path.isdir(src_dir) or not os.path.isdir(zips_dir):
        return
    addon_xml_src = os.path.join(src_dir, "addon.xml")
    base_version = get_addon_version(addon_xml_src)
    resolved_suffix = resolve_fork_suffix(base_version, cli_suffix=suffix, release_cfg=release_cfg)
    version = apply_version_suffix(base_version, resolved_suffix)
    changelog_text = read_fork_changelog() if fork_changelog is None else fork_changelog
    news_text = truncate_news(changelog_text)
    addon_zips_dir = os.path.join(zips_dir, ADDON_ID)
    os.makedirs(addon_zips_dir, exist_ok=True)
    # Remove any older plugin.video.umbrella-*.zip so only the current version is served.
    target_zip_name = "%s-%s.zip" % (ADDON_ID, version)
    for fname in os.listdir(addon_zips_dir):
        if fname.startswith(ADDON_ID + "-") and fname.endswith(".zip") and fname != target_zip_name:
            os.remove(os.path.join(addon_zips_dir, fname))
    zip_path = os.path.join(addon_zips_dir, target_zip_name)
    build_addon_zip(
        src_dir,
        zip_path,
        target_version=version if version != base_version else None,
        fork_news=news_text,
        fork_changelog=changelog_text,
    )
    with open(addon_xml_src, "rb") as fh:
        xml_bytes = fh.read()
    xml_bytes = patch_addon_xml(
        xml_bytes,
        new_version=version if version != base_version else None,
        fork_news=news_text,
    )
    with open(os.path.join(addon_zips_dir, "addon.xml"), "wb") as fh:
        fh.write(xml_bytes)
    changelog_src = os.path.join(src_dir, "changelog.txt")
    if os.path.isfile(changelog_src):
        with open(changelog_src, "rb") as fh:
            cl_bytes = prepend_changelog(fh.read(), changelog_text) if changelog_text else fh.read()
        with open(os.path.join(addon_zips_dir, "changelog.txt"), "wb") as fh:
            fh.write(cl_bytes)
    for fname in ("icon.png", "fanart.jpg"):
        src_asset = os.path.join(src_dir, fname)
        if os.path.isfile(src_asset):
            with open(src_asset, "rb") as sfh, open(os.path.join(addon_zips_dir, fname), "wb") as dfh:
                dfh.write(sfh.read())
    src_screenshots = os.path.join(src_dir, "resources", "screenshots")
    if os.path.isdir(src_screenshots):
        dst_screenshots = os.path.join(addon_zips_dir, "resources", "screenshots")
        if os.path.isdir(dst_screenshots):
            shutil.rmtree(dst_screenshots)
        os.makedirs(os.path.dirname(dst_screenshots), exist_ok=True)
        shutil.copytree(src_screenshots, dst_screenshots)
    md5_hex = rebuild_addons_xml(zips_dir)
    label = branch or "zips"
    print("Rebuilt %s: %s (addons.xml md5=%s)" % (label, target_zip_name, md5_hex))


def rebuild_fork_repo_addon():
    """Rebuild repository.umbrella.markstodd zip into root, zips/, and legacy redirect dirs."""
    repo_id = "repository.umbrella.markstodd"
    src_dir = os.path.join(REPO_ROOT, "addons", repo_id)
    addon_xml_src = os.path.join(src_dir, "addon.xml")
    if not os.path.isfile(addon_xml_src):
        return
    version = get_addon_version(addon_xml_src)
    zip_name = "%s-%s.zip" % (repo_id, version)
    for fname in os.listdir(REPO_ROOT):
        if fname.startswith(repo_id + "-") and fname.endswith(".zip") and fname != zip_name:
            os.remove(os.path.join(REPO_ROOT, fname))
    root_zip = os.path.join(REPO_ROOT, zip_name)
    build_addon_zip(src_dir, root_zip)
    with open(root_zip, "rb") as fh:
        zip_bytes = fh.read()
    with open(addon_xml_src, "rb") as fh:
        xml_bytes = fh.read()
    target_zips_dirs = [os.path.join(REPO_ROOT, "zips")] + [
        os.path.join(REPO_ROOT, b, "zips") for b in KODI_BRANCHES
    ]
    for zdir in target_zips_dirs:
        if not os.path.isdir(zdir):
            continue
        out_dir = os.path.join(zdir, repo_id)
        os.makedirs(out_dir, exist_ok=True)
        for fname in os.listdir(out_dir):
            if fname.startswith(repo_id + "-") and fname.endswith(".zip") and fname != zip_name:
                os.remove(os.path.join(out_dir, fname))
        with open(os.path.join(out_dir, zip_name), "wb") as fh:
            fh.write(zip_bytes)
        with open(os.path.join(out_dir, "addon.xml"), "wb") as fh:
            fh.write(xml_bytes)
        for fname in ("icon.png", "fanart.jpg"):
            src_asset = os.path.join(src_dir, fname)
            if os.path.isfile(src_asset):
                with open(src_asset, "rb") as sfh, open(os.path.join(out_dir, fname), "wb") as dfh:
                    dfh.write(sfh.read())
        rebuild_addons_xml(zdir)
    print("Rebuilt fork repo addon: %s" % zip_name)


def main():
    parser = argparse.ArgumentParser(description="Rebuild Kodi repository zips and addons.xml")
    parser.add_argument("--suffix", default=None, help="Optional fork version suffix (e.g. .4)")
    parser.add_argument(
        "--sync-release-json",
        action="store_true",
        help="Update .github/fork_release.json when upstream bumps base_version",
    )
    args = parser.parse_args()
    release_cfg = read_release_config()
    if args.sync_release_json:
        addon_xml = os.path.join(REPO_ROOT, "addons", ADDON_ID, "addon.xml")
        if not os.path.isfile(addon_xml):
            for branch in KODI_BRANCHES:
                cand = os.path.join(REPO_ROOT, branch, ADDON_ID, "addon.xml")
                if os.path.isfile(cand):
                    addon_xml = cand
                    break
        if os.path.isfile(addon_xml):
            base_version = get_addon_version(addon_xml)
            release_cfg, updated = sync_release_json(base_version, RELEASE_FILE)
            if updated:
                print("Synced fork_release.json to base_version=%s suffix=%s" % (
                    release_cfg["base_version"], release_cfg["suffix"]
                ))
    fork_changelog = read_fork_changelog()
    if os.path.isdir(os.path.join(REPO_ROOT, "addons", ADDON_ID)):
        rebuild_branch(None, suffix=args.suffix, release_cfg=release_cfg, fork_changelog=fork_changelog)
        rebuild_fork_repo_addon()
    else:
        for branch in KODI_BRANCHES:
            rebuild_branch(branch, suffix=args.suffix, release_cfg=release_cfg, fork_changelog=fork_changelog)


if __name__ == "__main__":
    main()
