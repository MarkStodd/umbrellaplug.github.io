#!/usr/bin/env python3
"""Rebuild Kodi repository zips, addons.xml, and addons.xml.md5 for matrix/nexus/omega.

Run from the repository root after modifying plugin.video.umbrella or merging upstream.
Optionally accepts --suffix .N (or FORK_VERSION_SUFFIX env var, or .github/fork_version_suffix)
to inject a fork patch suffix at zip-build time without dirtying source addon.xml files.
"""

import argparse
import hashlib
import os
import re
import xml.etree.ElementTree as ET
import zipfile

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
KODI_BRANCHES = ("matrix", "nexus", "omega")
ADDON_ID = "plugin.video.umbrella"
EXCLUDE_DIRS = {"__pycache__", ".git", ".pytest_cache"}
EXCLUDE_EXTS = (".pyc", ".pyo", ".DS_Store")
EXCLUDE_NAMES = {"Thumbs.db", "thumbs.db", "desktop.ini"}
SUFFIX_FILE = os.path.join(REPO_ROOT, ".github", "fork_version_suffix")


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
        r'\g<1>%s\g<3>' % new_version,
        text,
        count=1,
    )
    if count != 1:
        raise ValueError("Failed to patch version attribute in addon.xml")
    return updated.encode("utf-8")


def build_addon_zip(src_dir, zip_path, target_version=None):
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    tmp_path = zip_path + ".tmp"
    addon_xml_abs = os.path.abspath(os.path.join(src_dir, "addon.xml"))
    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for dirpath, dirnames, filenames in os.walk(src_dir):
            dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
            for fname in sorted(filenames):
                if fname in EXCLUDE_NAMES or fname.endswith(EXCLUDE_EXTS):
                    continue
                full_path = os.path.join(dirpath, fname)
                arcname = os.path.relpath(full_path, os.path.dirname(src_dir)).replace(os.sep, "/")
                if target_version and os.path.abspath(full_path) == addon_xml_abs:
                    with open(full_path, "rb") as fh:
                        patched = patch_addon_xml_version(fh.read(), target_version)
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
    with open(addons_xml_path, "wb") as fh:
        fh.write(xml_bytes)
    md5_hex = hashlib.md5(xml_bytes).hexdigest()
    md5_path = os.path.join(zips_dir, "addons.xml.md5")
    with open(md5_path, "w", encoding="utf-8") as fh:
        fh.write(md5_hex)
    return md5_hex


def rebuild_branch(branch, suffix=""):
    src_dir = os.path.join(REPO_ROOT, branch, ADDON_ID)
    zips_dir = os.path.join(REPO_ROOT, branch, "zips")
    if not os.path.isdir(src_dir) or not os.path.isdir(zips_dir):
        return
    addon_xml_src = os.path.join(src_dir, "addon.xml")
    base_version = get_addon_version(addon_xml_src)
    version = apply_version_suffix(base_version, suffix)
    addon_zips_dir = os.path.join(zips_dir, ADDON_ID)
    os.makedirs(addon_zips_dir, exist_ok=True)
    # Remove any older plugin.video.umbrella-*.zip so only the current version is served.
    target_zip_name = "%s-%s.zip" % (ADDON_ID, version)
    for fname in os.listdir(addon_zips_dir):
        if fname.startswith(ADDON_ID + "-") and fname.endswith(".zip") and fname != target_zip_name:
            os.remove(os.path.join(addon_zips_dir, fname))
    zip_path = os.path.join(addon_zips_dir, target_zip_name)
    build_addon_zip(src_dir, zip_path, target_version=version if version != base_version else None)
    with open(addon_xml_src, "rb") as fh:
        xml_bytes = fh.read()
    if version != base_version:
        xml_bytes = patch_addon_xml_version(xml_bytes, version)
    with open(os.path.join(addon_zips_dir, "addon.xml"), "wb") as fh:
        fh.write(xml_bytes)
    md5_hex = rebuild_addons_xml(zips_dir)
    print("Rebuilt %s: %s (addons.xml md5=%s)" % (branch, target_zip_name, md5_hex))


def main():
    parser = argparse.ArgumentParser(description="Rebuild Kodi repository zips and addons.xml")
    parser.add_argument("--suffix", default=None, help="Optional fork version suffix (e.g. .3)")
    args = parser.parse_args()
    suffix = read_fork_suffix(args.suffix)
    for branch in KODI_BRANCHES:
        rebuild_branch(branch, suffix=suffix)


if __name__ == "__main__":
    main()
