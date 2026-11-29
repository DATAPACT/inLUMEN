"""Flask app for object storage on MinIO, reached in process through storage.object_client.

Every route except /health uses auth.auth_middleware.require_auth. Bucket
names are scoped to the caller's workspace with workspaces.workspace_storage:
routes take a node id and build the bucket name, or check that a given
bucket name belongs to the workspace and answer 404 otherwise. Bucket and
object operations go through storage.minio_access. Server errors are
answered with flask_setup.internal_error_response, which keeps exception
text in the log and returns a fixed message with a request id.
"""
import logging

from flask import Flask, request, jsonify, Response
from storage.minio_access import remove_bucket, remove_object, download_last_object, list_objects, upload_object, create_bucket, get_object, download_inlumen_object, read_object_bytes
from auth.auth_middleware import require_auth
from storage.minio_gateway import get_minio_client
import os
import datetime
import mimetypes
import tempfile
from flask_setup import configure_logging, install_cors, install_error_handlers, current_request_id, internal_error_response, log_exception
from workspaces.workspace_storage import (
    bucket_belongs_to_workspace,
    node_bucket_name,
    version_snapshot_bucket,
    workspace_bucket_prefix,
)

LOGGER = logging.getLogger(__name__)

app = Flask(__name__)

configure_logging()
install_cors(app)
install_error_handlers(app)


@app.route('/health', methods=['GET'])
def health():
    """GET: 200 when MinIO answers a bucket listing, else 503. No auth."""
    try:
        get_minio_client().list_buckets()
    except Exception as exc:
        return internal_error_response(exc, "Object storage unavailable", status_code=503, code="unavailable", status="unavailable")
    return jsonify({'status': 'ok'}), 200

@app.route('/minio_upload_file', methods=['POST'])
@require_auth
def minio_upload_file():
    """POST: store the multipart ``file`` in the bucket of node ``bucket_id``.

    Creates the bucket when needed and overwrites an object of the same name.
    Without a file the body is ``{"status": 400}`` with HTTP status 200.
    """
    if 'file' not in request.files:
        return jsonify({'status': 400})
    file = request.files['file']
    bucket_id = node_bucket_name(request.form.get('bucket_id'))
    file_name = file.filename
    descriptor, file_path = tempfile.mkstemp(prefix="inlumen-upload-")
    os.close(descriptor)
    file.save(file_path)
    try:
        # First, make sure bucket exists
        LOGGER.debug("[minio_api.py] Check if bucket with ID: %s exists. If not, creates this bucket.", bucket_id)
        create_bucket(bucket_name=bucket_id)
        # Second, upload file to MinIO
        LOGGER.debug("[minio_api.py] Received request to load file %s to bucket %s", file.filename, bucket_id)
        upload_object(bucket_id, file_name, file_path)
        now = datetime.datetime.now()
    except Exception as e:
        return internal_error_response(e, 'Failed to upload to MinIO', status=500)
    finally:
        # Clean up the temporary file after upload
        if os.path.exists(file_path):
            os.remove(file_path)
    return jsonify({'status': 200, 'file_name':file_name, 'add_date':now.strftime("%Y-%m-%d %H:%M:%S"), 'format':file_name.split(".")[-1]})

@app.route('/minio_read_file', methods=['GET'])
@require_auth
def minio_read_file():
    """GET: return the raw bytes of ``filename`` with a type guessed from its name.

    The bucket is ``bucket_name`` (must belong to the workspace, else 404) or
    the bucket of node ``bucket_id``. With ``max_bytes``, a larger object
    gives a 500 response.
    """
    filename = request.args.get('filename', '').strip()
    requested_bucket = str(request.args.get('bucket_name') or '').strip().lower()
    if requested_bucket and not bucket_belongs_to_workspace(requested_bucket):
        return jsonify({'status': 404, 'error': 'bucket not found'}), 404
    bucket_id = requested_bucket or node_bucket_name(request.args.get('bucket_id'))
    if not filename:
        return jsonify({'status': 400, 'error': 'filename is required'}), 400
    try:
        max_bytes = request.args.get('max_bytes', type=int)
        if max_bytes is not None and max_bytes < 1:
            return jsonify({'error': 'max_bytes must be positive'}), 400
        content = (read_object_bytes(bucket_id, filename, max_bytes=max_bytes)
                   if max_bytes is not None else read_object_bytes(bucket_id, filename))
    except Exception as e:
        return internal_error_response(e, 'Failed to read file from MinIO', status=500)
    content_type = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
    return Response(content, mimetype=content_type)

@app.route('/minio_update_text_file', methods=['PUT', 'OPTIONS'])
@require_auth
def minio_update_text_file():
    """PUT: write the JSON ``content`` string as ``filename`` in the bucket of node ``bucket_id``.

    Creates the bucket when needed. 400 when filename or a string content is
    missing. OPTIONS answers 200 for CORS preflight.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    data = request.get_json(silent=True) or {}
    filename = str(data.get('filename') or '').strip()
    content = data.get('content')
    bucket_id = node_bucket_name(data.get('bucket_id'))
    if not filename:
        return jsonify({'status': 400, 'error': 'filename is required'}), 400
    if not isinstance(content, str):
        return jsonify({'status': 400, 'error': 'content must be a string'}), 400
    try:
        create_bucket(bucket_name=bucket_id)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', delete=False) as temp_file:
            temp_file.write(content)
            temp_path = temp_file.name
        upload_object(bucket_id, filename, temp_path)
        now = datetime.datetime.now()
    except Exception as e:
        return internal_error_response(e, 'Failed to update file in MinIO', status=500)
    finally:
        if 'temp_path' in locals() and os.path.exists(temp_path):
            os.remove(temp_path)
    return jsonify({'status': 200, 'file_name': filename, 'update_date': now.strftime("%Y-%m-%d %H:%M:%S"), 'format': filename.split(".")[-1]})

@app.route('/minio_remove_file', methods=['DELETE', 'OPTIONS'])
@require_auth
def minio_remove_file():
    """DELETE: remove form field ``filename`` from the bucket of node ``bucket_id``.

    The bucket itself is removed when a non-recursive listing finds nothing
    in it (no object and no prefix left).
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    filename = request.form.get('filename')
    bucket_id = node_bucket_name(request.form.get('bucket_id'))
    try:
        LOGGER.debug("[minio_api.py] Received request to remove file %s from bucket %s", filename, bucket_id)
        remove_object(bucket_id, filename)
        # List objects left in bucket, if empty --> remove bucket
        objects_in_bucket = list_objects(bucket_name=bucket_id)
        bucket_size = len(list(objects_in_bucket))
        if bucket_size == 0:
            # The file itself is removed; a bucket that stays is only logged.
            if remove_bucket(bucket_id):
                LOGGER.info("[minio_api.py] Removed bucket %s due to empty state.", bucket_id)
        now = datetime.datetime.now()
    except Exception as e:
        return internal_error_response(e, 'Failed to remove file from MinIO', status=500)
    return jsonify({'status': 200, 'file_name':filename, 'removal_date':now.strftime("%Y-%m-%d %H:%M:%S"), 'format':filename.split(".")[-1]})

@app.route('/minio_clear_bucket', methods=['DELETE', 'OPTIONS'])
@require_auth
def minio_clear_bucket():
    """DELETE: remove the bucket of node ``bucket_id`` with all its objects, nested ones included.

    200 when the bucket is gone (also when there was none). 500 with a fixed
    error and the request id when it could not be removed; the cause is in
    the log.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    bucket_id = node_bucket_name(request.args.get('bucket_id'))
    try:
        LOGGER.debug("[minio_api.py] Received request to remove bucket content from bucket %s", bucket_id)
        removed = remove_bucket(bucket_id)
        now = datetime.datetime.now()
    except Exception as e:
        return internal_error_response(e, 'Failed to remove bucket from MinIO', status=500)
    if not removed:
        return jsonify({
            'status': 500,
            'error': 'Bucket could not be removed',
            'code': 'bucket_not_removed',
            'request_id': current_request_id(),
        }), 500
    return jsonify({'status': 200, 'clear_date':now.strftime("%Y-%m-%d %H:%M:%S")})


def _workspace_bucket_names(client) -> list[str]:
    prefix = workspace_bucket_prefix()
    snapshots = version_snapshot_bucket()
    return sorted(
        bucket.name
        for bucket in client.list_buckets()
        if bucket.name == snapshots or bucket.name.startswith(prefix)
    )


def _remove_bucket_strict(client, bucket_name: str) -> None:
    for item in client.list_objects(bucket_name, recursive=True):
        client.remove_object(bucket_name, item.object_name)
    client.remove_bucket(bucket_name)


@app.route('/minio_clear_workspace', methods=['DELETE', 'OPTIONS'])
@require_auth
def minio_clear_workspace():
    """DELETE: remove all node buckets and the snapshot bucket of the current workspace.

    Answers 200 with the deleted bucket names, or 500 with status "partial"
    and a fixed error per failed bucket plus the request id.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    client = get_minio_client()
    deleted_buckets = []
    failures = []
    for bucket_name in _workspace_bucket_names(client):
        try:
            _remove_bucket_strict(client, bucket_name)
            deleted_buckets.append(bucket_name)
        except Exception as exc:
            log_exception(exc)
            failures.append({"bucket": bucket_name, "error": "Bucket could not be removed"})
    payload = {
        "status": "ok" if not failures else "partial",
        "deleted_buckets": deleted_buckets,
        "deleted_bucket_count": len(deleted_buckets),
        "failures": failures,
    }
    if failures:
        payload["request_id"] = current_request_id()
    return jsonify(payload), 200 if not failures else 500

@app.route('/minio_local_download', methods=['GET'])
@require_auth
def minio_local_download():
    """GET: download the newest object of bucket ``bucket_id`` into ./downloads on the server.

    404 when the bucket is not in the workspace. The response does not say
    whether the download worked.
    """
    bucket_name = str(request.args.get('bucket_id') or '').lower()
    if not bucket_belongs_to_workspace(bucket_name):
        return jsonify({'status': 404, 'error': 'bucket not found'}), 404
    download_dir = "./downloads"
    if not os.path.exists(download_dir):
        os.makedirs(download_dir)
    LOGGER.debug("[minio_api.py] Received request to locally download MinIO data for latest file in bucket: %s and save on path: %s", bucket_name, download_dir)
    download_last_object(bucket_name=bucket_name, file_path=download_dir) 
    return jsonify({'status': 200})

@app.route('/minio_inlumen_download', methods=['GET'])
@require_auth
def minio_inlumen_download():
    """GET: like /minio_local_download, and return the object name as ``file_path``.

    ``file_path`` is "" when MinIO reported an error.
    """
    bucket_name = str(request.args.get('bucket_id') or '').lower()
    if not bucket_belongs_to_workspace(bucket_name):
        return jsonify({'status': 404, 'error': 'bucket not found'}), 404
    download_dir = "./downloads"
    if not os.path.exists(download_dir):
        os.makedirs(download_dir)
    LOGGER.debug("[minio_api.py] Received request to locally download MinIO data for latest file in bucket: %s and save on path: %s", bucket_name, download_dir)
    file_path = download_inlumen_object(bucket_name=bucket_name, file_path=download_dir) 
    return jsonify({'status': 200, 'file_path': file_path})

@app.route('/minio_list_objects', methods=['GET'])
@require_auth
def minio_list_objects():
    """GET: list top-level object names in ``bucket_name`` (404 when not in the workspace)."""
    bucket_name = request.args.get('bucket_name')  
    if not bucket_belongs_to_workspace(bucket_name):
        return jsonify({'status': 404, 'error': 'bucket not found'}), 404
    objects = list_objects(bucket_name=bucket_name)
    object_list = list(objects)
    object_list = [object.object_name for object in object_list]
    LOGGER.debug("[minio_api.py] Listed %d objects in bucket %s.", len(object_list), bucket_name)
    return jsonify({'objects': object_list})
    
@app.route('/minio_create_bucket', methods=['GET'])
@require_auth
def minio_create_bucket():
    """GET: create ``bucket_name`` when it does not exist (404 when not in the workspace)."""
    bucket_name = request.args.get('bucket_name')  
    if not bucket_belongs_to_workspace(bucket_name):
        return jsonify({'status': 404, 'error': 'bucket not found'}), 404
    create_bucket(bucket_name=bucket_name)
    LOGGER.info("[minio_api.py] Bucket %s created.", bucket_name)
    return jsonify({'status': 200})

@app.route('/minio_get_object', methods=['GET'])
@require_auth
def minio_get_object():
    """GET: fetch ``prefix + object_name`` from ``bucket_name`` (404 when not in the workspace).

    ``jsonify`` cannot serialise the MinIO response object, so a found object
    always ends in a server error.
    """
    bucket_name = request.args.get('bucket_name')
    if not bucket_belongs_to_workspace(bucket_name):
        return jsonify({'status': 404, 'error': 'bucket not found'}), 404
    object_name = request.args.get('object_name') 
    prefix = request.args.get('prefix') 
    object_response = get_object(bucket_name=bucket_name, object_name = object_name, prefix=prefix)
    LOGGER.debug("[minio_api.py] Object returned.")
    return jsonify({'object': object_response})
