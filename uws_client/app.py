#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
"""
WSGI/ASGI script for UWS client
"""

import os
import sys

from a2wsgi import WSGIMiddleware

from opus_config.asgi import with_root_path

from uws_client import uws_client

curdir = os.path.dirname(__file__)
sys.path.append(curdir)

# Change working directory so relative paths (and template lookup) work again
os.chdir(curdir)

# WSGI app for e.g. Apache and mod_wsgi
application = uws_client.app

# ASGI wrapper for uvicorn: the requests are handled by a pool of threads
# Served under the path prefix of UWS_CLIENT_ENDPOINT (e.g. /opus_client behind nginx)
asgi_app = with_root_path(
    WSGIMiddleware(application, workers=uws_client.settings.WSGI_THREADS),
    uws_client.settings.CLIENT_ROOT_PATH,
)
