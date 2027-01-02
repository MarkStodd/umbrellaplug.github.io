# -*- coding: utf-8 -*-
"""Shared Kodi module stubs and isolated TestCase base class for unit tests."""

import importlib.util
import os
import sys
import types
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ADDON_ROOT = os.path.join(REPO_ROOT, "addons", "plugin.video.umbrella")


class FakeWindow:
    """In-memory stand-in for xbmcgui.Window."""

    def __init__(self, initial=None):
        self._props = dict(initial or {})

    def getProperty(self, key):
        return self._props.get(key, "")

    def setProperty(self, key, value):
        self._props[key] = str(value)

    def clearProperty(self, key):
        self._props.pop(key, None)

    def clearProperties(self):
        self._props.clear()


def make_kodi_stubs(windows=None):
    """Return a dict of minimal Kodi/requests stub modules."""
    win_map = windows if windows is not None else {}

    xbmc = types.ModuleType("xbmc")
    xbmc.LOGDEBUG = 0
    xbmc.LOGINFO = 1
    xbmc.LOGWARNING = 2
    xbmc.LOGERROR = 3
    xbmc.log = lambda *a, **kw: None
    xbmc.sleep = lambda *a, **kw: None
    xbmc.executebuiltin = lambda *a, **kw: None
    xbmc.getCondVisibility = lambda *a, **kw: False
    xbmc.getInfoLabel = lambda *a, **kw: ""

    class _Monitor:
        def abortRequested(self):
            return False

        def waitForAbort(self, timeout=0):
            return False

    xbmc.Monitor = _Monitor

    class _Player:
        def isPlaying(self):
            return False

        def isPlayingVideo(self):
            return False

    xbmc.Player = _Player

    xbmcaddon = types.ModuleType("xbmcaddon")

    class _Addon:
        def __init__(self, *a, **kw):
            pass

        def getSetting(self, k):
            return ""

        def setSetting(self, k, v):
            pass

        def getAddonInfo(self, k):
            return ADDON_ROOT if k == "path" else "plugin.video.umbrella"

        def getLocalizedString(self, sid):
            return ""

    xbmcaddon.Addon = _Addon

    xbmcgui = types.ModuleType("xbmcgui")
    xbmcgui.Window = lambda wid=10000: win_map.setdefault(wid, FakeWindow())
    xbmcgui.ListItem = lambda *a, **kw: types.SimpleNamespace(
        setProperty=lambda *x, **y: None,
        setInfo=lambda *x, **y: None,
        setArt=lambda *x, **y: None,
    )

    class _Dialog:
        def notification(self, *a, **kw):
            pass

        def ok(self, *a, **kw):
            return True

        def yesno(self, *a, **kw):
            return False

    xbmcgui.Dialog = _Dialog

    xbmcplugin = types.ModuleType("xbmcplugin")
    xbmcplugin.addDirectoryItem = lambda *a, **kw: True
    xbmcplugin.endOfDirectory = lambda *a, **kw: None
    xbmcplugin.setContent = lambda *a, **kw: None

    xbmcvfs = types.ModuleType("xbmcvfs")
    xbmcvfs.translatePath = lambda p: p
    xbmcvfs.exists = os.path.exists
    xbmcvfs.mkdirs = lambda p: os.makedirs(p, exist_ok=True)
    xbmcvfs.File = open

    requests = types.ModuleType("requests")

    class _Session:
        def __init__(self):
            self.headers = {}

        def get(self, *a, **kw):
            raise RuntimeError("stubbed requests.Session.get")

        def post(self, *a, **kw):
            raise RuntimeError("stubbed requests.Session.post")

    requests.Session = _Session
    requests.exceptions = types.SimpleNamespace(
        RequestException=Exception,
        Timeout=TimeoutError,
        ConnectionError=ConnectionError,
    )

    return {
        "xbmc": xbmc,
        "xbmcaddon": xbmcaddon,
        "xbmcgui": xbmcgui,
        "xbmcplugin": xbmcplugin,
        "xbmcvfs": xbmcvfs,
        "requests": requests,
    }


def load_module(name, path):
    """Load a Python module directly from a file path."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class IsolatedKodiTestCase(unittest.TestCase):
    """Base TestCase that isolates sys.modules and parent package attributes."""

    install_default_kodi_stubs = False

    def setUp(self):
        super().setUp()
        self._orig_modules = sys.modules.copy()
        if ADDON_ROOT not in sys.path:
            sys.path.insert(0, ADDON_ROOT)
        if self.install_default_kodi_stubs:
            for name, mod in make_kodi_stubs().items():
                sys.modules.setdefault(name, mod)

    def tearDown(self):
        for key in list(sys.modules.keys()):
            if key not in self._orig_modules:
                mod = sys.modules.pop(key, None)
                if "." in key:
                    parent_name, child_name = key.rsplit(".", 1)
                    parent = sys.modules.get(parent_name)
                    if parent is not None and getattr(parent, child_name, None) is mod:
                        delattr(parent, child_name)
        for key, val in self._orig_modules.items():
            if sys.modules.get(key) is not val:
                sys.modules[key] = val
        super().tearDown()
