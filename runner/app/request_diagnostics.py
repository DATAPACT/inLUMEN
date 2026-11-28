"""Request timing and correlation without bodies, credentials or query strings.

The runner and the code generation service add this ASGI middleware to their
FastAPI apps. Each request gets one JSON line on the ``inlumen.requests`` logger
with its request id, method, route template, status and duration.

Source file. The copies in runner/app/request_diagnostics.py and
codegen/app/request_diagnostics.py are written by scripts/sync_shared.py; edit
this file and run the script.
"""
import json
import logging
import re
import time
import uuid

LOGGER = logging.getLogger('inlumen.requests')
LOGGER.setLevel(logging.INFO)
if not LOGGER.handlers:
    LOGGER.addHandler(logging.StreamHandler())
LOGGER.propagate = False


class RequestDiagnosticsMiddleware:
    """Give each HTTP request an id, set response headers and log one line.

    A caller-supplied ``X-Request-Id`` is kept when it is 1 to 64 letters,
    digits or hyphens; otherwise a new id is made. The id is stored in
    ``scope["state"]["request_id"]`` and returned in the response. Responses
    also get ``Cache-Control: no-store`` and ``X-Content-Type-Options: nosniff``,
    replacing any values the app set. The logged route is the route template,
    not the URL, so path values and query strings are not logged.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = dict(scope.get('headers', []))
        supplied = headers.get(b'x-request-id', b'').decode('ascii', errors='ignore')
        request_id = supplied if re.fullmatch(r'[A-Za-z0-9-]{1,64}', supplied) else uuid.uuid4().hex
        scope.setdefault('state', {})['request_id'] = request_id
        started, status = time.monotonic(), 500

        async def wrapped_send(message):
            nonlocal status
            if message['type'] == 'http.response.start':
                status = message['status']
                message['headers'] = [(key, value) for key, value in message.get('headers', [])
                                      if key.lower() not in {b'x-request-id', b'cache-control', b'x-content-type-options'}]
                message['headers'].extend([(b'x-request-id', request_id.encode()),
                                          (b'cache-control', b'no-store'),
                                          (b'x-content-type-options', b'nosniff')])
            await send(message)

        try:
            await self.app(scope, receive, wrapped_send)
        finally:
            LOGGER.info(json.dumps({'event': 'http_request', 'request_id': request_id,
                'method': scope['method'], 'route': getattr(scope.get('route'), 'path', 'unmatched'),
                'status': status, 'duration_ms': round((time.monotonic() - started) * 1000, 1)}))
