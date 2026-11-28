"""Image and audio samples as parts of an OpenAI-compatible user message.

:func:`build_multimodal_user_content` turns a prompt payload and the input
file descriptors into message content with image and audio parts. Nothing in
the library calls it at present (only a codegen service test does); the
generator's own requests send text only (see :mod:`inlumen.codegen.llm`).
"""
from __future__ import annotations

import base64
import json
from typing import Any
from urllib.parse import urlsplit

from .schemas import FileDescriptor

# At most 6 media parts per message; a data: URI may decode to at most 2 MiB.
MAX_MEDIA_PARTS = 6
MAX_DATA_URI_BYTES = 2 * 1024 * 1024


def build_multimodal_user_content(
    payload: dict[str, Any],
    files: list[FileDescriptor],
) -> str | list[dict[str, Any]]:
    """Message content for ``payload`` plus the media samples of ``files``.

    The payload is always included as indented JSON text. When no file has a
    usable media sample the result is that string; otherwise it is a list of
    a text part followed by at most :data:`MAX_MEDIA_PARTS` media parts. A
    sample's ``media_url``, ``data_uri`` and ``preview_data_uris`` are taken
    in that order; only https URLs and data: URIs of at most
    :data:`MAX_DATA_URI_BYTES` decoded bytes are used. Image files (and PDF)
    become ``image_url`` parts with low detail; audio files become
    ``input_audio`` parts, from data: URIs only.
    """
    text = json.dumps(payload, indent=2)
    media_parts: list[dict[str, Any]] = []
    for descriptor in files:
        if len(media_parts) >= MAX_MEDIA_PARTS:
            break
        media_parts.extend(
            _parts_for_descriptor(
                descriptor,
                remaining=MAX_MEDIA_PARTS - len(media_parts),
            )
        )
    if not media_parts:
        return text
    return [{"type": "text", "text": text}, *media_parts]


def multimodal_file_summary(files: list[FileDescriptor]) -> list[dict[str, Any]]:
    """A short JSON-ready description of each file, without its contents.

    One dict per descriptor, in order: filename, kind, format, content type,
    size, columns and semantic role, and under ``sample`` the number of sample
    rows, whether there is sample text or media (``has_text``,
    ``has_media``), and the media type, duration, width, height and metadata.
    No caller uses it at present.
    """
    summaries: list[dict[str, Any]] = []
    for descriptor in files:
        sample = descriptor.sample
        summaries.append(
            {
                "filename": descriptor.filename,
                "kind": descriptor.kind,
                "format": descriptor.format,
                "content_type": descriptor.content_type,
                "size_bytes": descriptor.size_bytes,
                "columns": descriptor.columns,
                "semantic_role": descriptor.semantic_role,
                "sample": {
                    "row_count": len(sample.rows) if sample else 0,
                    "has_text": bool(sample and sample.text),
                    "has_media": bool(
                        sample
                        and (
                            sample.data_uri
                            or sample.media_url
                            or sample.preview_data_uris
                        )
                    ),
                    "mime_type": sample.mime_type if sample else None,
                    "duration_seconds": sample.duration_seconds if sample else None,
                    "width": sample.width if sample else None,
                    "height": sample.height if sample else None,
                    "metadata": sample.metadata if sample else {},
                },
            }
        )
    return summaries


def _parts_for_descriptor(
    descriptor: FileDescriptor,
    *,
    remaining: int,
) -> list[dict[str, Any]]:
    """Up to ``remaining`` image or audio parts from one descriptor's sample."""
    sample = descriptor.sample
    if sample is None or remaining <= 0:
        return []
    kind = str(descriptor.kind or "").lower()
    file_format = str(descriptor.format or "").lower()
    candidates = [
        item
        for item in [sample.media_url, sample.data_uri, *sample.preview_data_uris]
        if item
    ]
    parts: list[dict[str, Any]] = []
    for candidate in candidates:
        if len(parts) >= remaining:
            break
        if not _safe_media_reference(candidate):
            continue
        if kind == "image" or file_format in {
            "png",
            "jpg",
            "jpeg",
            "webp",
            "gif",
            "bmp",
            "tif",
            "tiff",
            "pdf",
        }:
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": candidate, "detail": "low"},
                }
            )
            continue
        if file_format in {"wav", "mp3", "m4a", "aac", "flac", "ogg"}:
            audio_part = _audio_part(candidate, file_format)
            if audio_part:
                parts.append(audio_part)
    return parts


def _safe_media_reference(value: str) -> bool:
    # A data: URI must hold valid base64 of at most MAX_DATA_URI_BYTES; any
    # other reference must be an https URL with a host.
    if value.startswith("data:"):
        try:
            _, encoded = value.split(",", 1)
            return len(base64.b64decode(encoded, validate=True)) <= MAX_DATA_URI_BYTES
        except (ValueError, base64.binascii.Error):
            return False
    parsed = urlsplit(value)
    return parsed.scheme == "https" and bool(parsed.hostname)


def _audio_part(value: str, file_format: str) -> dict[str, Any] | None:
    if not value.startswith("data:") or "," not in value:
        return None
    _, encoded = value.split(",", 1)
    return {
        "type": "input_audio",
        "input_audio": {
            "data": encoded,
            "format": "wav" if file_format == "wave" else file_format,
        },
    }
