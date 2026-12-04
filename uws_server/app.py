#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
"""
WSGI/ASGI script for UWS server
"""

import os
import sys

from a2wsgi import WSGIMiddleware

from opus_config.asgi import with_root_path

from uws_server import uws_server

curdir = os.path.dirname(__file__)
sys.path.append(curdir)

# Change working directory so relative paths (and template lookup) work again
os.chdir(curdir)

# WSGI app for e.g. Apache and mod_wsgi
# Do NOT use bottle.run() with mod_wsgi
application = uws_server.app

# ASGI wrapper for uvicorn: the requests are handled by a pool of threads
# Served under the path prefix of BASE_URL (e.g. /opus_server behind nginx)
asgi_app = with_root_path(
    WSGIMiddleware(application, workers=uws_server.settings.WSGI_THREADS),
    uws_server.settings.SERVER_ROOT_PATH,
)
