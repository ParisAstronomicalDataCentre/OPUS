#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
"""
ASGI helpers for the uvicorn entry points (app_server.py, app_client.py)
"""


def with_root_path(app, root_path):
    """Serve the ASGI app under the path prefix given by the settings (e.g. /opus_client), so that the
    URLs built by the app (url_for, redirects) include it, whatever the --root-path option of uvicorn.

    The reverse proxy (nginx) strips the prefix: the app receives e.g. /jobs for /opus_client/jobs.
    """
    if not root_path:
        return app

    async def asgi_app(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            # ASGI: path includes root_path (uvicorn >= 0.26 prepends its own --root-path)
            path, old = scope["path"], scope.get("root_path", "")
            if old and path.startswith(old):
                path = path[len(old):]
            scope = dict(scope, root_path=root_path, path=root_path + path)
        await app(scope, receive, send)

    return asgi_app
