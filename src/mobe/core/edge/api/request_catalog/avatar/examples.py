"""Examples for avatars (GUI rework C, declared only).

Decision notes (C-methods §2.5, 2026-12-08): in the release group story
alice has a picture, worker has only a look, and reviewer was never set.
alice uploads the picture in one chunk.  Examples are published development
material, so the picture's bytes are the contract's synthetic sentinel text
(24 bytes) and every digest is one the sensitive-material scan permits.  bob
manages the release group, so alice cannot set its avatar.
"""

from __future__ import annotations

from mobe.kernel import MethodExampleSet, ipc_errors

from ..conversations.group_examples import GROUP_ID, REVIEWER_ID, WORKER_ID
from ..daemon.declared import empty, example_id, invalid_case, refused, success
from . import MAX_BYTES

ALICE = "user:alice"
PNG_BASE64 = "ZXhhbXBsZS1ub3QtYS1jcmVkZW50aWFs"
PNG_BYTES = 24
PNG_SHA256 = "05b927ed78eb58e00f0d7f7e0200723d1bae15a6250e0ad4276332a0a89e1fa1"
OTHER_SHA256 = "b9d31a5e951e7342d974a2491e41fe4e04624c0a685364d94412e43c4b31f878"
IMAGE_ID = example_id("im", "alicepicture")
UPLOAD_ID = example_id("up", "alicepicture")
GIF_UPLOAD_ID = example_id("up", "alicegif")
UNKNOWN_IMAGE = example_id("im", "unknown")
UNKNOWN_UPLOAD = example_id("up", "unknown")
UNKNOWN_AGENT = example_id("a", "unknown")
_AT_MS = 1790000500000
_UPLOAD_KEY = "example-avatar-upload-alice-01"

IMAGE = {"imageId": IMAGE_ID, "contentType": "image/png", "bytes": PNG_BYTES, "sha256": PNG_SHA256,
         "updatedAtMs": _AT_MS}
ALICE_AVATAR = {"subject": ALICE, "look": None, "image": IMAGE, "revision": 3}
WORKER_AVATAR = {"subject": WORKER_ID, "look": {"shape": "bean", "hue": "blue"}, "image": None, "revision": 1}
REVIEWER_AVATAR = {"subject": REVIEWER_ID, "look": None, "image": None, "revision": 0}
_UPLOAD = {"contentType": "image/png", "bytes": PNG_BYTES, "sha256": PNG_SHA256}

EXAMPLES = (
    MethodExampleSet(
        method="avatar.list",
        cases=(
            success("three-subjects", "a picture, a look only and nothing set",
                    {"subjects": [ALICE, WORKER_ID, REVIEWER_ID]},
                    {"avatars": [ALICE_AVATAR, WORKER_AVATAR, REVIEWER_AVATAR]}),
            empty("never-set", "reviewer has no avatar; the GUI derives the default look",
                  {"subjects": [REVIEWER_ID]}, {"avatars": [REVIEWER_AVATAR]},
                  "a subject never set has no look and no picture"),
            invalid_case("no-subjects", "the list names 1-100 subjects", {"subjects": []},
                         "subjects is too short"),
        ),
        domain_errors_not_applicable="every well-formed subject has an avatar, the default one included",
    ),
    MethodExampleSet(
        method="avatar.set",
        cases=(
            success("set-look", "alice gives worker an amber droplet",
                    {"subject": WORKER_ID, "look": {"shape": "droplet", "hue": "amber"}, "expectedRevision": 1},
                    {"avatar": {**WORKER_AVATAR, "look": {"shape": "droplet", "hue": "amber"}, "revision": 2}}),
            success("set-picture", "alice uses her uploaded picture",
                    {"subject": ALICE, "imageId": IMAGE_ID, "expectedRevision": 2}, {"avatar": ALICE_AVATAR}),
            success("remove-picture", "alice removes her picture and keeps the default look",
                    {"subject": ALICE, "imageId": None, "expectedRevision": 3},
                    {"avatar": {**ALICE_AVATAR, "image": None, "revision": 4}}),
            invalid_case("missing-revision", "a set is a compare-and-set",
                         {"subject": ALICE, "imageId": IMAGE_ID}, "expectedRevision is required"),
            refused("stale-revision", "another device changed worker's avatar first",
                    {"subject": WORKER_ID, "look": {"shape": "oval", "hue": "pink"}, "expectedRevision": 0},
                    "AVATAR_REVISION_CONFLICT", "the avatar changed since revision 0", {"avatar": WORKER_AVATAR}),
            refused("not-group-manager", "bob manages the release group",
                    {"subject": GROUP_ID, "look": {"shape": "oval", "hue": "pink"}, "expectedRevision": 0},
                    ipc_errors.CALLER_NOT_AUTHORIZED, "only a group's manager sets its avatar"),
            refused("unknown-agent", "no agent has this id",
                    {"subject": UNKNOWN_AGENT, "look": {"shape": "oval", "hue": "pink"}, "expectedRevision": 0},
                    ipc_errors.AGENT_NOT_FOUND, "no agent has this id"),
        ),
        empty_not_applicable="a set answers the stored avatar",
    ),
    MethodExampleSet(
        method="avatar.image.upload.begin",
        cases=(
            success("begin", "alice announces a 24-byte PNG", {**_UPLOAD, "idempotencyKey": _UPLOAD_KEY},
                    {"uploadId": UPLOAD_ID, "chunkBytes": 65536, "expiresAtMs": _AT_MS + 600000,
                     "operationId": _UPLOAD_KEY, "replayed": False}),
            invalid_case("svg", "pictures are JPEG, PNG, WebP or GIF",
                         {**_UPLOAD, "contentType": "image/svg+xml", "idempotencyKey": _UPLOAD_KEY},
                         "contentType is not one of the declared values"),
            refused("too-large", "a picture is at most 5 MB",
                    {**_UPLOAD, "bytes": 6000000, "idempotencyKey": "example-avatar-upload-alice-02"},
                    ipc_errors.PAYLOAD_TOO_LARGE, "the picture is larger than 5 MB", {"maxBytes": MAX_BYTES}),
        ),
        empty_not_applicable="a begin opens an upload or is refused",
    ),
    MethodExampleSet(
        method="avatar.image.upload.append",
        cases=(
            success("one-chunk", "the whole picture in one chunk",
                    {"uploadId": UPLOAD_ID, "offset": 0, "dataBase64": PNG_BASE64}, {"received": PNG_BYTES}),
            invalid_case("negative-offset", "an offset is at least 0",
                         {"uploadId": UPLOAD_ID, "offset": -1, "dataBase64": PNG_BASE64}, "offset is less than 0"),
            refused("offset-mismatch", "the upload holds 24 bytes; a chunk at 64 does not follow it",
                    {"uploadId": UPLOAD_ID, "offset": 64, "dataBase64": PNG_BASE64},
                    "UPLOAD_OFFSET_MISMATCH", "the chunk does not start where the upload ends",
                    {"received": PNG_BYTES}),
            refused("unknown-upload", "the upload expired",
                    {"uploadId": UNKNOWN_UPLOAD, "offset": 0, "dataBase64": PNG_BASE64},
                    "UPLOAD_NOT_FOUND", "no open upload has this id", {"uploadId": UNKNOWN_UPLOAD}),
        ),
        empty_not_applicable="an append answers the bytes received",
    ),
    MethodExampleSet(
        method="avatar.image.upload.commit",
        cases=(
            success("commit", "the digest and the PNG magic match", {"uploadId": UPLOAD_ID},
                    {"imageId": IMAGE_ID}),
            invalid_case("missing-upload", "uploadId is required", {}, "uploadId is required"),
            refused("digest-mismatch", "the bytes do not have the announced digest", {"uploadId": UPLOAD_ID},
                    "UPLOAD_DIGEST_MISMATCH", "the bytes received do not have the announced digest",
                    {"expected": OTHER_SHA256, "actual": PNG_SHA256}),
            refused("not-a-picture", "announced as a GIF but the bytes are a PNG", {"uploadId": GIF_UPLOAD_ID},
                    "AVATAR_IMAGE_INVALID", "the bytes are not a picture of the announced type",
                    {"contentType": "image/gif"}),
            refused("unknown-upload", "the upload expired", {"uploadId": UNKNOWN_UPLOAD},
                    "UPLOAD_NOT_FOUND", "no open upload has this id", {"uploadId": UNKNOWN_UPLOAD}),
        ),
        empty_not_applicable="a commit answers the image id or is refused",
    ),
    MethodExampleSet(
        method="avatar.image.read",
        cases=(
            success("whole-picture", "the picture fits one slice", {"imageId": IMAGE_ID},
                    {"contentType": "image/png", "totalBytes": PNG_BYTES, "offset": 0,
                     "dataBase64": PNG_BASE64, "sha256": PNG_SHA256}),
            invalid_case("zero-length", "a slice is 1-65536 bytes", {"imageId": IMAGE_ID, "length": 0},
                         "length is less than 1"),
            refused("unknown-image", "no committed image has this id", {"imageId": UNKNOWN_IMAGE},
                    "IMAGE_NOT_FOUND", "no committed image has this id", {"imageId": UNKNOWN_IMAGE}),
        ),
        empty_not_applicable="a read answers a slice or is refused",
    ),
)

__all__ = ["ALICE", "EXAMPLES", "IMAGE_ID"]
