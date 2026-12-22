"""Shared MinIO client built from runtime_config.get_minio_settings.

storage.minio_api uses the client for its health check and workspace clear;
public_api uses it too. The async read helpers run the blocking MinIO call
in the default thread pool executor.
"""
import asyncio
from typing import Optional

from minio import Minio

from runtime_config import ServerSettingError, get_minio_settings


MINIO_CLIENT: Optional[Minio] = None


def get_minio_client() -> Minio:
    """Return the process-wide MinIO client, creating it on first call.

    Raises ServerSettingError when the client refuses the MinIO settings.
    """
    global MINIO_CLIENT
    if MINIO_CLIENT is not None:
        return MINIO_CLIENT
    endpoint, access_key, secret_key, secure = get_minio_settings()
    try:
        MINIO_CLIENT = Minio(
            endpoint,
            access_key=access_key,
            secret_key=secret_key,
            secure=secure,
        )
    except ValueError as exc:
        raise ServerSettingError(f"The MinIO endpoint setting is not valid: {exc}") from exc
    return MINIO_CLIENT


async def read_minio_object_bytes(bucket_name: str, object_name: str) -> bytes:
    """Return a MinIO object's full content as bytes.

    The read runs in a worker thread; MinIO errors (S3Error) propagate.
    """
    def _sync_read() -> bytes:
        client = get_minio_client()
        response = client.get_object(bucket_name, object_name)
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()

    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _sync_read)


async def read_minio_object(bucket_name: str, object_name: str) -> str:
    """Return a MinIO object decoded as UTF-8; bytes that do not decode are dropped."""
    data = await read_minio_object_bytes(bucket_name, object_name)
    return data.decode("utf-8", errors="ignore")
