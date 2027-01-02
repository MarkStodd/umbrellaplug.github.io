# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""

import sys, time
from resources.lib.modules import router
from xbmc import getCondVisibility, getInfoLabel
from xbmcgui import Window
if __name__ == '__main__':
	try: Window(10000).setProperty('umbrella.ui_nav_at', str(time.time()))
	except Exception: pass
	router.router(sys.argv[2])
	if 'umbrella' not in getInfoLabel('Container.PluginName') and not getCondVisibility('Window.IsActive(videos)'): sys.exit(1) #TikiPeter RLI-Fix Test
