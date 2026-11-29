"""Setup shared by the backend Flask apps: CORS headers, request diagnostics
and the JSON form of error responses.

The request diagnostics log no prompts, bodies or credentials. The error log
holds the exception text, which is never sent to the client for a 5xx response.

Used by inlumen_api, analytics_api, graph.neo4j_api and storage.minio_api
(the storage app installs CORS and error handlers but not the request
diagnostics). Error bodies under /api/v1 reuse public_api._error_response.
"""
import json
import logging
import re
import time
import traceback
import uuid

import pydantic
import requests
from flask import g, has_request_context, jsonify, request
from werkzeug.exceptions import HTTPException

from runtime_config import add_cors_headers

def configure_logging() -> None:
    """Send records of level INFO and above to stderr as the message text alone.

    The one place that sets up logging for the backend. Each app module
    (inlumen_api, analytics_api, graph.neo4j_api, storage.minio_api) calls it
    when it is loaded. Calling it again changes nothing: logging.basicConfig
    adds a handler only while the root logger has none.
    """
    logging.basicConfig(level=logging.INFO, format='%(message)s')


LOGGER = logging.getLogger('inlumen.requests')
LOGGER.setLevel(logging.INFO)
if not LOGGER.handlers:
    LOGGER.addHandler(logging.StreamHandler())
LOGGER.propagate = False

INTERNAL_ERROR_MESSAGE = 'Internal server error'

# scheme://user:password@ in a URL; the user name and password are masked.
_URL_CREDENTIALS = re.compile(r'([A-Za-z][A-Za-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@')

# Upstream 4xx answers that describe a problem with the user's request. An
# upstream 401 or 403 means the services are configured wrongly; it stays a
# server error, so that the browser does not take it for its own login.
_PASSED_ON_STATUSES = {400, 404, 409, 413, 422, 429}


class UpstreamRejected(Exception):
    """An internal service (codegen, runner, graph, storage) refused the
    request with a 4xx answer whose message is meant for the user.

    internal_error_response() answers it with that status and message instead
    of a fixed 5xx.
    """

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message

    @staticmethod
    def passes_on(status_code: int) -> bool:
        """True for the upstream 4xx statuses that are passed on to the client."""
        return status_code in _PASSED_ON_STATUSES


def upstream_detail(body: str, limit: int = 2000) -> str:
    """The readable part of an upstream error body: a string "detail",
    "error" or "message" field of a JSON object (first non-empty one), else
    the text itself, shortened to ``limit`` characters."""
    try:
        payload = json.loads(body)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        for key in ('detail', 'error', 'message'):
            if isinstance(payload.get(key), str) and payload[key].strip():
                return payload[key].strip()[:limit]
    return body.strip()[:limit]


def mask_credentials(text: str) -> str:
    """Replace the user name and password of scheme://user:password@ URLs."""
    return _URL_CREDENTIALS.sub(r'\1***:***@', text)


def current_request_id() -> str:
    """The id of the current request; set by install_request_observability.

    An app without that hook (the storage app) gets an id here, so that every
    error response and its log line carry one.
    """
    if not has_request_context():
        return uuid.uuid4().hex
    request_id = getattr(g, 'request_id', None)
    if not request_id:
        supplied = request.headers.get('X-Request-ID', '')
        request_id = supplied if re.fullmatch(r'[A-Za-z0-9-]{1,64}', supplied) else uuid.uuid4().hex
        g.request_id = request_id
    return request_id


def log_exception(exc: BaseException, status_code: int = 500) -> str:
    """Log an exception with its text and traceback; return the request id.

    Credentials in URLs (scheme://user:password@) are masked in both.
    """
    request_id = current_request_id()
    trace = ''.join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    LOGGER.error(json.dumps({
        'event': 'http_error', 'request_id': request_id,
        'method': request.method if has_request_context() else None,
        'route': str(request.url_rule) if has_request_context() and request.url_rule else 'unmatched',
        'status': status_code, 'error_type': type(exc).__name__,
        'error': mask_credentials(str(exc))[:2000],
        'traceback': mask_credentials(trace)[-8000:],
    }))
    return request_id


def internal_error_response(exc: BaseException, message: str = INTERNAL_ERROR_MESSAGE,
                            status_code: int = 500, code: str = 'internal_error', **fields):
    """Log an exception and return a fixed JSON message with the request id.

    The exception text stays in the server log. `status_code` and `code` let a
    route keep the status it answered before; `fields` adds keys that a client
    already reads (for example the storage app's "status").

    An UpstreamRejected exception is answered with its own 4xx status and
    message, because that message is meant for the user.
    """
    if isinstance(exc, UpstreamRejected):
        request_id = current_request_id()
        response = jsonify({**fields, 'error': exc.message, 'code': 'upstream_rejected', 'request_id': request_id})
        response.status_code = exc.status_code
        response.headers['X-Request-ID'] = request_id
        return response
    request_id = log_exception(exc, status_code)
    response = jsonify({**fields, 'error': message, 'code': code, 'request_id': request_id})
    response.status_code = status_code
    response.headers['X-Request-ID'] = request_id
    return response


# ValueError subclasses raised by libraries. Routes that answer a ValueError
# with its text (a validation message written for the user) catch these first:
# their text is not written for the user, and can hold an internal address
# (requests InvalidURL, MissingSchema) or internal data (pydantic).
LIBRARY_VALUE_ERRORS = (requests.exceptions.RequestException, pydantic.ValidationError)
LIBRARY_ERROR_MESSAGE = 'The request could not be processed.'


def library_error_response(exc: BaseException, status_code: int):
    """Answer a library ValueError with a fixed message and the route's 4xx status.

    The exception text and traceback are logged (see internal_error_response).
    """
    return internal_error_response(exc, LIBRARY_ERROR_MESSAGE, status_code=status_code, code='invalid_request')


PUBLIC_API_PREFIX = '/api/v1'


def _is_public_api_request() -> bool:
    path = request.path if has_request_context() else ''
    return path == PUBLIC_API_PREFIX or path.startswith(PUBLIC_API_PREFIX + '/')


def _public_api_error(response, code: str, message: str):
    """Give a response the public API's documented ErrorResponse body,
    {"error": {"code", "message"}}; the request id goes in the header."""
    from public_api import _error_response  # Imported here: the storage app does not load the public API.

    body, _status = _error_response(response.status_code, code, message)
    response.set_data(body.get_data())
    response.content_type = 'application/json'
    response.headers['X-Request-ID'] = current_request_id()
    return response


def _http_error_code(exc: HTTPException) -> str:
    return re.sub(r'[^a-z0-9]+', '_', exc.name.lower()).strip('_')


def install_error_handlers(app):
    """Answer every uncaught error in JSON: {"error", "code", "request_id"}.

    An HTTPException keeps its status code and headers (for example Allow on
    a 405). Any other exception becomes a 500 with a fixed message; its text
    is only logged. Error handlers of a blueprint still come first.

    Under /api/v1 the answer has the public API's documented ErrorResponse
    form instead, also for unknown paths and wrong methods, which no
    blueprint handler sees. The request id is then in the X-Request-ID header.
    """
    @app.errorhandler(HTTPException)
    def http_error(exc):
        if exc.response is not None or exc.code is None:
            return exc
        if _is_public_api_request():
            response = exc.get_response()
            if exc.code >= 500:
                log_exception(exc, exc.code)
                return _public_api_error(response, 'internal_error', INTERNAL_ERROR_MESSAGE)
            return _public_api_error(response, _http_error_code(exc), exc.description or exc.name)
        if exc.code >= 500:
            return internal_error_response(exc, status_code=exc.code)
        request_id = current_request_id()
        response = exc.get_response()
        response.set_data(json.dumps({
            'error': exc.name,
            'code': _http_error_code(exc),
            'detail': exc.description,
            'request_id': request_id,
        }))
        response.content_type = 'application/json'
        response.headers['X-Request-ID'] = request_id
        return response

    @app.errorhandler(Exception)
    def unexpected_error(exc):
        if _is_public_api_request():
            log_exception(exc)
            response = app.response_class(status=500)
            return _public_api_error(response, 'internal_error', INTERNAL_ERROR_MESSAGE)
        return internal_error_response(exc)


def install_request_observability(app):
    """Set a request id per request, add safety headers and log one line per request.

    Also sets MAX_CONTENT_LENGTH to 100 MiB. The request id comes from a valid
    X-Request-ID header or is new; the log line holds method, route rule,
    status and duration in ms. Every response gets ``Cache-Control: no-store``
    and ``X-Content-Type-Options: nosniff``.
    """
    app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024

    @app.before_request
    def begin():
        supplied = request.headers.get('X-Request-ID', '')
        g.request_id = supplied if re.fullmatch(r'[A-Za-z0-9-]{1,64}', supplied) else uuid.uuid4().hex
        g.request_started = time.monotonic()

    @app.after_request
    def finish(response):
        response.headers['X-Request-ID'] = current_request_id()
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        LOGGER.info(json.dumps({
            'event': 'http_request', 'request_id': g.request_id,
            'method': request.method,
            'route': str(request.url_rule) if request.url_rule else 'unmatched',
            'status': response.status_code,
            'duration_ms': round((time.monotonic() - g.request_started) * 1000, 1),
        }))
        return response


def install_cors(app):
    """Add the CORS headers to every response of the app.

    Flask runs after_request hooks in reverse order of registration, so the
    place of this call in a module decides which later hooks see the headers.
    """
    @app.after_request
    def apply_cors(response):
        return add_cors_headers(response, request.headers.get("Origin"))
