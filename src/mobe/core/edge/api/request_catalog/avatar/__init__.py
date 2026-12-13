"""Avatars (头像): declared ahead of their implementation (GUI rework C).

Decision notes (C-methods §2.5, decisions D4/D11/D12, confirmed by the GUI
rework line 2026-12-08):

- One avatar per subject: a person (``user:<owner>``), an agent (``a.<id>``)
  or a group (``g.<id>``).  ``look`` is the generated mark (shape and hue,
  word for word the GUI's ``MobeLook``); ``image`` is an uploaded picture.
  Either may be null; with ``look`` null the GUI derives its default from the
  subject id, and a look the daemon gives wins.  A subject never set answers
  ``look: null, image: null, revision: 0``.
- ``avatar.set`` is a compare-and-set on ``expectedRevision``; ``imageId:
  null`` removes the picture and ``look: null`` returns to the default.  It
  names at least one of ``look`` and ``imageId``; that rule and the image's
  readability are daemon checks.  A group avatar needs a group manager:
  ``CALLER_NOT_AUTHORIZED``, as for ``conversations.title.set`` (the planned
  ``CONVERSATION_NOT_MANAGER`` is not added).  An image id the caller cannot
  use is ``IMAGE_NOT_FOUND``, the code ``avatar.image.read`` raises, not the
  planned ``UPLOAD_NOT_FOUND``: by then the upload is committed.
- Pictures travel in chunks because the session host caps a request body at
  128 KiB: ``upload.begin`` (keyed) announces type, size and digest and
  answers ``chunkBytes`` (64 KiB, at most 87384 base64 characters);
  ``upload.append`` writes at an offset, so a repeat of the same chunk is
  harmless; ``upload.commit`` checks digest and magic bytes and answers the
  ``imageId``.  ``avatar.image.read`` returns one slice; the GUI assembles a
  ``blob:`` URL.  No host route is added.
- The 5 MB cap (5242880 bytes, D12) is a daemon check answering
  ``PAYLOAD_TOO_LARGE`` with ``maxBytes``, not a schema maximum, so the
  refusal is reachable with schema-valid params.  Types are JPEG, PNG, WebP
  and GIF.
- Storage (inferred, fixed on implementation): an agent's look and image
  digest in its cell params, a person's in the user cell, a group's in the
  group document; bytes under ``blobs/sha256/<hex>`` in the subject's space.
  ``agent.list`` and ``agent.cell.get`` are not changed; the GUI batches
  ``avatar.list``.
"""

from __future__ import annotations

from mobe.kernel import MethodError, ipc_errors

from ..daemon.declared import (
    AT_MS,
    COUNT,
    IDEMPOTENCY_KEY,
    INVALID_ERROR,
    OPERATION_ID,
    REPLAYED,
    REVISION,
    SUBJECT,
    UNAVAILABLE_ERROR,
    declared_bindings,
    declared_spec,
    domain_error,
    nullable,
    obj,
)

OWNER = "daemon.avatar"
MAX_BYTES = 5242880
CHUNK_BYTES = 65536
CHUNK_BASE64 = 87384
CONTENT_TYPES = ["image/jpeg", "image/png", "image/webp", "image/gif"]

IMAGE_ID = {"type": "string", "pattern": r"^im\.[a-z2-7]{26}$"}
UPLOAD_ID = {"type": "string", "pattern": r"^up\.[a-z2-7]{26}$"}
SHA256 = {"type": "string", "pattern": r"^[0-9a-f]{64}$"}
CONTENT_TYPE = {"enum": CONTENT_TYPES}
OFFSET = {"type": "integer", "minimum": 0}
BASE64 = {
    "type": "string",
    "minLength": 4,
    "maxLength": CHUNK_BASE64,
    "pattern": r"^[A-Za-z0-9+/]+={0,2}$",
}
LOOK = obj(
    shape={"enum": ["oval", "triangle", "bean", "droplet"]},
    hue={"enum": ["amber", "blue", "purple", "pink"]},
)
IMAGE = obj(imageId=IMAGE_ID, contentType=CONTENT_TYPE, bytes=COUNT, sha256=SHA256, updatedAtMs=AT_MS)
AVATAR = obj(subject=SUBJECT, look=nullable(LOOK), image=nullable(IMAGE), revision=REVISION)

AGENT_NOT_FOUND = MethodError(ipc_errors.AGENT_NOT_FOUND, description="no agent has this id")
NOT_AUTHORIZED = MethodError(
    ipc_errors.CALLER_NOT_AUTHORIZED, description="only a group's manager sets its avatar",
)
TOO_LARGE = MethodError(
    ipc_errors.PAYLOAD_TOO_LARGE,
    obj(maxBytes={"type": "integer", "minimum": 1}),
    description="the picture is larger than 5 MB",
)
REVISION_CONFLICT = domain_error(
    "AVATAR_REVISION_CONFLICT", "expectedRevision is not the current revision", avatar=AVATAR,
)
SUBJECT_FORBIDDEN = domain_error(
    "AVATAR_SUBJECT_FORBIDDEN", "the caller cannot set this subject's avatar", subject=SUBJECT,
)
IMAGE_NOT_FOUND = domain_error("IMAGE_NOT_FOUND", "no committed image has this id", imageId=IMAGE_ID)
UPLOAD_NOT_FOUND = domain_error(
    "UPLOAD_NOT_FOUND", "no open upload has this id; it expired or was committed", uploadId=UPLOAD_ID,
)
OFFSET_MISMATCH = domain_error(
    "UPLOAD_OFFSET_MISMATCH", "the chunk does not start where the upload ends", received=COUNT,
)
DIGEST_MISMATCH = domain_error(
    "UPLOAD_DIGEST_MISMATCH", "the bytes received do not have the announced digest",
    expected=SHA256, actual=SHA256,
)
IMAGE_INVALID = domain_error(
    "AVATAR_IMAGE_INVALID", "the bytes are not a picture of the announced type", contentType=CONTENT_TYPE,
)
_COMMON = (INVALID_ERROR, UNAVAILABLE_ERROR)


def _spec(name: str, params: dict, result: dict, errors: tuple = (), *, mutates: bool, echo_key: bool = False):
    return declared_spec(
        name, OWNER, params, result, (*_COMMON, *errors),
        mutates=mutates, scope="avatar", echo_key=echo_key,
    )


LIST_SPEC = _spec(
    "avatar.list",
    obj(subjects={"type": "array", "items": SUBJECT, "minItems": 1, "maxItems": 100, "uniqueItems": True}),
    obj(avatars={"type": "array", "items": AVATAR}),
    mutates=False,
)
SET_SPEC = _spec(
    "avatar.set",
    obj("look", "imageId", subject=SUBJECT, look=nullable(LOOK), imageId=nullable(IMAGE_ID),
        expectedRevision=REVISION),
    obj(avatar=AVATAR),
    (AGENT_NOT_FOUND, NOT_AUTHORIZED, REVISION_CONFLICT, SUBJECT_FORBIDDEN, IMAGE_NOT_FOUND),
    mutates=True,
)
UPLOAD_BEGIN_SPEC = _spec(
    "avatar.image.upload.begin",
    obj(contentType=CONTENT_TYPE, bytes={"type": "integer", "minimum": 1}, sha256=SHA256,
        idempotencyKey=IDEMPOTENCY_KEY),
    obj(uploadId=UPLOAD_ID, chunkBytes={"const": CHUNK_BYTES}, expiresAtMs=AT_MS,
        operationId=OPERATION_ID, replayed=REPLAYED),
    (TOO_LARGE,),
    mutates=True,
    echo_key=True,
)
UPLOAD_APPEND_SPEC = _spec(
    "avatar.image.upload.append",
    obj(uploadId=UPLOAD_ID, offset=OFFSET, dataBase64=BASE64),
    obj(received=COUNT),
    (UPLOAD_NOT_FOUND, OFFSET_MISMATCH),
    mutates=True,
)
UPLOAD_COMMIT_SPEC = _spec(
    "avatar.image.upload.commit",
    obj(uploadId=UPLOAD_ID),
    obj(imageId=IMAGE_ID),
    (UPLOAD_NOT_FOUND, DIGEST_MISMATCH, IMAGE_INVALID),
    mutates=True,
)
IMAGE_READ_SPEC = _spec(
    "avatar.image.read",
    obj("offset", "length", imageId=IMAGE_ID, offset=OFFSET,
        length={"type": "integer", "minimum": 1, "maximum": CHUNK_BYTES}),
    obj(contentType=CONTENT_TYPE, totalBytes=COUNT, offset=OFFSET,
        dataBase64=BASE64, sha256=SHA256),
    (IMAGE_NOT_FOUND,),
    mutates=False,
)

SPECS = (LIST_SPEC, SET_SPEC, UPLOAD_BEGIN_SPEC, UPLOAD_APPEND_SPEC, UPLOAD_COMMIT_SPEC, IMAGE_READ_SPEC)
BINDINGS = declared_bindings(*SPECS)

__all__ = ["AVATAR", "BINDINGS", "MAX_BYTES", "SPECS"]
