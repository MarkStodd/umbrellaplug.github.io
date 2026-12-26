# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
"""

import sys
from resources.lib.modules import router
from xbmc import getCondVisibility, getInfoLabel
if __name__ == '__main__':
	router.router(sys.argv[2])
	if 'umbrella' not in getInfoLabel('Container.PluginName') and not getCondVisibility('Window.IsActive(videos)'): sys.exit(1) #TikiPeter RLI-Fix Test
