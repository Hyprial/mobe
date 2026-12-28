"""Verify the archived iPhone app's SDK metadata and its actual linked SDK.

DTSDKName is written by the packager; only the Mach-O records what the linker used.
The unsigned hosted job uses --source-sha to report archive hashes and a bounded
load-command excerpt instead of publishing an executable or signing materials.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import plistlib
import re
import subprocess
import sys
from pathlib import Path
from xml.parsers.expat import ExpatError

MIN_IOS_SDK = 27
MIN_XCODE = 2700
SDK_FIELDS = ("DTSDKName", "DTSDKBuild", "DTXcode", "DTXcodeBuild")
VERSION = r"[0-9]+\.[0-9]+(?:\.[0-9]+)?"
BUILD_VERSION = re.compile(
    r"^[ \t]*cmd LC_BUILD_VERSION\n[ \t]*cmdsize [0-9]+\n"
    rf"[ \t]*platform (\S+)\n[ \t]*minos {VERSION}\n[ \t]*sdk ({VERSION})$",
    re.MULTILINE,
)


def version_parts(value: str) -> tuple[int, ...]:
    parts = tuple(map(int, value.split(".")))
    return parts + (0,) * (3 - len(parts))


def verify(plist: Path, source_sha: str | None = None) -> dict[str, str]:
    try:
        plist_bytes = plist.read_bytes()
        info = plistlib.loads(plist_bytes)
    except (OSError, plistlib.InvalidFileException, ExpatError):
        raise ValueError("cannot read the archived Info.plist") from None
    if not isinstance(info, dict):
        raise ValueError("archived Info.plist must be a dictionary")

    fields: dict[str, str] = {}
    for key in SDK_FIELDS:
        value = info.get(key)
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9.]+", value):
            raise ValueError(f"Info.plist {key} must be a nonempty version string")
        fields[key] = value

    sdk = re.fullmatch(rf"iphoneos({VERSION})", fields["DTSDKName"])
    if sdk is None or version_parts(sdk[1])[0] < MIN_IOS_SDK:
        raise ValueError(f"Info.plist DTSDKName must identify iPhoneOS SDK {MIN_IOS_SDK}.0 or newer")
    xcode = fields["DTXcode"]
    if not re.fullmatch(r"[1-9][0-9]{3,}", xcode) or int(xcode) < MIN_XCODE:
        raise ValueError(f"Info.plist DTXcode must be an Xcode version number >= {MIN_XCODE}")

    executable = plist.with_name("Mobe")
    try:
        load_commands = subprocess.check_output(["otool", "-l", str(executable)], text=True, stderr=subprocess.PIPE)
    except (OSError, subprocess.CalledProcessError):
        raise ValueError("cannot inspect archived Mobe executable with otool") from None
    linked = list(BUILD_VERSION.finditer(load_commands))
    if len(linked) != 1 or linked[0][1].lower() not in {"2", "ios"}:
        raise ValueError("Mobe executable needs one LC_BUILD_VERSION for the iOS device platform")
    linked_sdk = linked[0][2]
    if version_parts(linked_sdk) != version_parts(sdk[1]):
        raise ValueError(f"Mobe LC_BUILD_VERSION SDK {linked_sdk} does not match Info.plist DTSDKName {fields['DTSDKName']}")
    fields["machOSdkVersion"] = linked_sdk
    if source_sha is not None:
        fields.update(archive_evidence(source_sha, plist_bytes, executable, linked[0][0], fields["DTXcodeBuild"]))
    return fields


def archive_evidence(source_sha: str, plist_bytes: bytes, executable: Path, load_command: str, plist_xcode_build: str) -> dict[str, str]:
    if not re.fullmatch(r"[0-9a-f]{40}", source_sha) or source_sha == "0" * 40:
        raise ValueError("archive evidence needs a full GITHUB_SHA")
    try:
        xcode_info = subprocess.check_output(["xcodebuild", "-version"], text=True, stderr=subprocess.PIPE).strip()
        with executable.open("rb") as stream:
            executable_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    except (OSError, subprocess.CalledProcessError):
        raise ValueError("cannot read active Xcode version or hash the archived Mobe executable") from None
    xcode = re.fullmatch(rf"Xcode ({VERSION})\nBuild version ([A-Za-z0-9]+)", xcode_info)
    if xcode is None or xcode[2] != plist_xcode_build:
        raise ValueError("active xcodebuild version does not match archived DTXcodeBuild")
    return {
        "sourceSha": source_sha,
        "archivedInfoPlistSha256": hashlib.sha256(plist_bytes).hexdigest(),
        "archivedMobeSha256": executable_sha,
        "machOBuildVersion": load_command,
        "xcodeVersion": xcode[1],
        "xcodeBuild": xcode[2],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plist", type=Path, help="archived Mobe.app/Info.plist")
    parser.add_argument("--source-sha", help="emit reproducible archive evidence for the full GITHUB_SHA")
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.plist, args.source_sha), sort_keys=True))
    except ValueError as exc:
        print(f"iOS SDK verification failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
