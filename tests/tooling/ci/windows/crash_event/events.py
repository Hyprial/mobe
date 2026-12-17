"""Synthetic Application Error event 1000 XML for the crash attribution tests.

The builder writes the shape wevtutil qe /f:xml prints: Event elements in the
Windows event namespace with no enclosing root.  Every private field a real event
carries (application path, module path, report id, computer, user SID, the
logging process id) is filled with a marker so the privacy tests can prove none
of it reaches the sanitized record.
"""

from __future__ import annotations

from datetime import datetime, timezone

NS = "http://schemas.microsoft.com/win/2004/08/events/event"
FILETIME_EPOCH_OFFSET = 116444736000000000
STARTED = 1797407273.25
ENDED = STARTED + 69.703
PID = 0x1B2C
SECRET_MARKERS = (
    "SECRET-APP-PATH",
    "SECRET-MODULE-DIR",
    "SECRET-REPORT-ID",
    "SECRET-HOST",
    "S-1-5-21-SECRET",
    "secret_app.exe",
    "0x00007ffb12345678",
    "4711",
)

POSITIONAL = (
    "AppName",
    "AppVersion",
    "AppTimeStamp",
    "ModuleName",
    "ModuleVersion",
    "ModuleTimeStamp",
    "ExceptionCode",
    "FaultingOffset",
    "ProcessId",
    "ProcessCreationTime",
    "AppPath",
    "ModulePath",
    "IntegratorReportId",
    "PackageFullName",
    "PackageRelativeAppId",
)


def system_time(wall: float) -> str:
    whole = int(wall)
    fraction = int(round((wall - whole) * 10_000_000))
    stamp = datetime.fromtimestamp(whole, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return f"{stamp}.{fraction:07d}Z"


def filetime(wall: float) -> str:
    return f"0x{int(round(wall * 10_000_000)) + FILETIME_EPOCH_OFFSET:016x}"


def event_xml(
    *,
    pid: int | str = PID,
    code: str = "c0000005",
    created: float | str = STARTED + 0.4,
    when: float = ENDED - 0.2,
    module: str = "ucrtbase.dll",
    version: str = "10.0.20348.2849",
    offset: str = "0x000000000001e3be",
    named: bool = False,
    provider: str = "Application Error",
    event_id: int = 1000,
    drop: tuple[str, ...] = (),
) -> str:
    values = {
        "AppName": "secret_app.exe",
        "AppVersion": "3.12.10150.1013",
        "AppTimeStamp": "67f6c1a2",
        "ModuleName": module,
        "ModuleVersion": version,
        "ModuleTimeStamp": "0x10c46e71",
        "ExceptionCode": code,
        "FaultingOffset": offset,
        "ProcessId": pid if isinstance(pid, str) else f"0x{pid:x}",
        "ProcessCreationTime": created if isinstance(created, str) else filetime(created),
        "AppPath": "C:\\SECRET-APP-PATH\\secret_app.exe",
        "ModulePath": "C:\\SECRET-MODULE-DIR\\ucrtbase.dll",
        "IntegratorReportId": "SECRET-REPORT-ID",
        "PackageFullName": "",
        "PackageRelativeAppId": "",
    }
    if named:
        data = "".join(
            f"<Data Name='{name}'>{values[name]}</Data>" for name in POSITIONAL if name not in drop
        )
    else:
        data = "".join(f"<Data>{values[name]}</Data>" for name in POSITIONAL if name not in drop)
    return (
        f"<Event xmlns='{NS}'><System>"
        f"<Provider Name='{provider}'/><EventID>{event_id}</EventID>"
        f"<TimeCreated SystemTime='{system_time(when)}'/>"
        "<Execution ProcessID='4711' ThreadID='4712'/>"
        "<Computer>SECRET-HOST</Computer><Security UserID='S-1-5-21-SECRET'/>"
        f"</System><EventData>{data}</EventData></Event>"
    )


def output(*events: str) -> bytes:
    return "".join(events).encode("utf-8")
