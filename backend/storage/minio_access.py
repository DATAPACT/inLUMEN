"""Bucket and object operations on MinIO, used by storage.minio_api and graph.neo4j_api.

Each function first calls ``main()``, which builds a new MinIO client from
runtime_config.get_minio_settings and stores it in the module global
``client``. Log messages pass exception text through
flask_setup.mask_credentials so that URL credentials do not reach the log.
Workspace scoping is the caller's job: these functions accept any bucket name.
"""
import logging
import os

from minio import Minio
from minio.error import S3Error

from flask_setup import mask_credentials
from runtime_config import get_minio_settings

LOGGER = logging.getLogger(__name__)


client = None

def main():
    """Create a new MinIO client and store it in the module global ``client``."""
    global client
    endpoint, access_key, secret_key, secure = get_minio_settings()
    # Initialize client:
    client = Minio(
        endpoint,
        access_key=access_key,
        secret_key=secret_key,
        secure=secure,
    )


### Bucket Operations ###
def create_bucket(bucket_name):
    '''
        Create the bucket if it does not exist yet; an existing bucket is left as is.
    '''
    global client
    try:
        main()
    except S3Error as exc:
        LOGGER.error("[minio_access.py] Error occurred: %s", mask_credentials(str(exc)))
    # Create 'bucket_name' bucket if it does not exist.
    found = client.bucket_exists(bucket_name)
    if not found:
        client.make_bucket(bucket_name)
        buckets = client.list_buckets()
        creation_date = next((bucket.creation_date for bucket in buckets if bucket_name == bucket.name), None)
        LOGGER.info("[minio_access.py] Bucket %s has been created: %s.", bucket_name, creation_date)
    else:
        LOGGER.debug("[minio_access.py] Bucket %s already exists.", bucket_name)

def remove_bucket(bucket_name):
    '''
        Remove every object of the bucket, nested ones included, then the bucket.

        Returns True when the bucket is gone afterwards (also when it did not
        exist, or disappeared during the removal: NoSuchBucket) and False when
        it could not be removed. Errors are logged, not raised.
    '''
    global client
    try:
        main()
    except S3Error as exc:
        LOGGER.error("[minio_access.py] Error occurred: %s", mask_credentials(str(exc)))
    try:
        if not client.bucket_exists(bucket_name):
            return True
        # recursive=True lists the objects under prefixes such as .generated/;
        # without it they stay and the bucket cannot be removed.
        object_names = [obj.object_name for obj in client.list_objects(bucket_name, recursive=True)]
        for obj_name in object_names:
            remove_object(bucket_name, obj_name)
        client.remove_bucket(bucket_name)
        LOGGER.info("[minio_access.py] Bucket '%s' has been deleted, along with its content.", bucket_name)
        return True
    except S3Error as e:
        if e.code == "NoSuchBucket":
            # Removed by another request after bucket_exists: the bucket is gone.
            return True
        LOGGER.error("[minio_access.py] Bucket '%s' could not be removed: %s", bucket_name, mask_credentials(str(e)))
        return False
    except Exception as e:
        LOGGER.error("[minio_access.py] Bucket '%s' could not be removed: %s", bucket_name, mask_credentials(str(e)))
        return False

def list_objects(bucket_name, prefix = None, recursive = False):
    '''
        Return an iterator of objects in the bucket, optionally under ``prefix``.

        Returns an empty list when the bucket does not exist.
    '''
    global client
    try:
        main()
    except S3Error as exc:
        LOGGER.error("[minio_access.py] Error occurred: %s", mask_credentials(str(exc)))
    found = client.bucket_exists(bucket_name)
    if not found:
        LOGGER.warning("[minio_access.py] Bucket %s does not exist.", bucket_name)
        return []
    else:
        objects = client.list_objects(bucket_name, prefix=prefix, recursive=recursive)
    return objects

#TODO: Other bucket operations: set/delete encryption
### Object Operations ###

def get_object(bucket_name, object_name, prefix = None, version_id=None):
    '''
        Return the open MinIO HTTP response for ``prefix + object_name``.

        Raises S3Error when the object is missing.
    '''
    global client
    try:
        main()
    except S3Error as exc:
        LOGGER.error("[minio_access.py] Error occurred: %s", mask_credentials(str(exc)))
    if prefix is not None:
        object_name = prefix + object_name
    # TODO: Provide the correct SSE-C key if encrypted object
    response = client.get_object(bucket_name, object_name, version_id = version_id)
    # The caller reads the response and must close it and release the
    # connection (read_object_bytes does both).
    return response

def read_object_bytes(bucket_name, object_name, prefix = None, version_id=None, max_bytes=None):
    '''
        Read an object's content into bytes and close the connection.

        With ``max_bytes`` set, raises ValueError when the object is larger
        than that many bytes. Raises S3Error when the object is missing.
    '''
    response = get_object(bucket_name, object_name, prefix=prefix, version_id=version_id)
    try:
        content = response.read(max_bytes + 1) if max_bytes is not None else response.read()
        if max_bytes is not None and len(content) > max_bytes:
            raise ValueError("File exceeds the configured read limit")
        return content
    finally:
        response.close()
        response.release_conn()


MISSING_OBJECT_CODES = {"NoSuchKey", "NoSuchBucket", "NoSuchObject"}


def object_exists(bucket_name, object_name):
    '''
        True when the object is stored, False when it or its bucket is missing.

        Other storage errors are raised.
    '''
    main()
    try:
        client.stat_object(bucket_name, object_name)
    except S3Error as exc:
        if exc.code in MISSING_OBJECT_CODES:
            return False
        raise
    return True

def download_last_object(bucket_name, file_path, prefix = None, version_id=None):
    '''
        Download the most recently modified object in the bucket into the directory ``file_path``.

        The local file keeps the object name. S3Error is logged and not raised;
        an empty bucket raises ValueError from max().
    '''
    global client
    try:
        main()
    except S3Error as exc:
        LOGGER.error("[minio_access.py] Error occurred: %s", mask_credentials(str(exc)))
    try:
        # List objects in the bucket
        objects = client.list_objects(bucket_name, prefix=prefix, recursive=True)
        # Retrieve the latest added object
        latest_object = max(objects, key=lambda obj: obj.last_modified)
        # Download object locally on path
        # Use the object's original name for the download path
        file_path = os.path.join(file_path, latest_object.object_name)
        # TODO: Provide the correct SSE-C key if encrypted object
        client.fget_object(bucket_name, latest_object.object_name, file_path, version_id = version_id)
        LOGGER.info("[minio_access.py] Local download complete.")
    except S3Error as exc:
        LOGGER.error("[minio_access.py] Error occurred: %s", mask_credentials(str(exc)))

def download_inlumen_object(bucket_name, file_path, prefix = None, version_id=None):
    '''
        Download the most recently modified object into the directory ``file_path``.

        Returns the object name (not the local path), or "" on S3Error. An empty
        bucket raises ValueError from max().
    '''
    global client
    try:
        main()
    except S3Error as exc:
        LOGGER.error("[minio_access.py] Error occurred: %s", mask_credentials(str(exc)))
    try:
        # List objects in the bucket
        objects = client.list_objects(bucket_name, prefix=prefix, recursive=True)
        # Retrieve the latest added object
        latest_object = max(objects, key=lambda obj: obj.last_modified)
        # Download object locally on path
        # Use the object's original name for the download path
        file_path = os.path.join(file_path, latest_object.object_name)
        # TODO: Provide the correct SSE-C key if encrypted object
        client.fget_object(bucket_name, latest_object.object_name, file_path, version_id = version_id)
        LOGGER.info("[minio_access.py] Local download complete.")
        return latest_object.object_name
    except S3Error as exc:
        LOGGER.error("[minio_access.py] Error occurred: %s", mask_credentials(str(exc)))
        return ""
   

def upload_object(bucket_name, object_name, file_path, prefix = None, metadata = None):
    '''
        Upload the local file ``file_path`` as ``prefix + object_name``, with optional metadata.

        The bucket must exist. Include the file extension in ``object_name``.
    '''
    global client
    try:
        main()
    except S3Error as exc:
        LOGGER.error("[minio_access.py] Error occurred: %s", mask_credentials(str(exc)))
    if prefix is not None:
        object_name = prefix + object_name
    # TODO: Upload with customer key/KMS/S3 type of server-side encryption.
    result = client.fput_object(bucket_name, object_name, file_path, metadata = metadata)
    LOGGER.info("[minio_access.py] Uploaded %s object with version-id: %s to %s bucket.", result.object_name, result.version_id, bucket_name)

def remove_object(bucket_name, object_name, prefix = None, version_id=None):
    '''
        Remove one object (or one version of it) named ``prefix + object_name``.
    '''
    global client
    try:
        main()
    except S3Error as exc:
        LOGGER.error("[minio_access.py] Error occurred: %s", mask_credentials(str(exc)))
    if prefix is not None:
        object_name = prefix + object_name
    client.remove_object(bucket_name, object_name, version_id = version_id)
    LOGGER.info("[minio_access.py] Removed %s object with version-id: %s from %s bucket.", object_name, version_id, bucket_name)

