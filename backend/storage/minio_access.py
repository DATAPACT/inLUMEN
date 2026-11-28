import logging
import os

from minio import Minio
from minio.error import S3Error

from flask_setup import mask_credentials
from runtime_config import get_minio_settings

LOGGER = logging.getLogger(__name__)


client = None

def main():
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
        Create bucket with bucket_name name.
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
        Removes bucket with given name (empty or not).
    '''
    global client
    try:
        main()
    except S3Error as exc:
        LOGGER.error("[minio_access.py] Error occurred: %s", mask_credentials(str(exc)))
    try:
        objects = client.list_objects(bucket_name)
        object_list = list(objects)
        if len(object_list) != 0:
            # Delete each object in the bucket
            object_names = [obj.object_name for obj in object_list]
            for obj_name in object_names:
                remove_object(bucket_name, obj_name)
        # After all objects have been removed, delete the empty bucket
        client.remove_bucket(bucket_name)
        LOGGER.info("[minio_access.py] Bucket '%s' has been deleted, along with its content.", bucket_name)
    except Exception as e:
        LOGGER.error("[minio_access.py] An error occurred: %s", mask_credentials(str(e)))

def list_objects(bucket_name, prefix = None, recursive = False):
    '''
        List objects from given bucket (and using eventual prefix).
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
        Get object data from given bucket (and using eventual prefix).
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
        Read object data from given bucket into bytes.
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

def download_last_object(bucket_name, file_path, prefix = None, version_id=None):
    '''
        Download lastly modified/added object data from given bucket (and eventual prefix) to given path.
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
        Download lastly modified/added object data from given bucket (and eventual prefix) to given path and return path. 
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
        Upload object (and eventual metadata) to given bucket (and using eventual prefix) from given path.
        Remmber to add the extension to object_name as well!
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
        Remove one object (or one version of it) from given bucket (and using eventual prefix).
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

