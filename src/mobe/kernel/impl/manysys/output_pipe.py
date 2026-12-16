"""Non-writing disconnect probe for a Windows CRT output pipe descriptor.

PeekNamedPipe requires read access, which the inherited stdout writer need
not have. Query FilePipeLocalInformation (24) on that same synchronous handle
without opening another endpoint or writing a heartbeat. See Microsoft
documentation for FILE_PIPE_LOCAL_INFORMATION and NtQueryInformationFile. Only a confirmed disconnect counts
as closed; missing facilities and unrecognized results are not EOF.
"""

from __future__ import annotations

import ctypes
import os
import stat
from functools import lru_cache
from typing import Any

_FILE_PIPE_LOCAL_INFORMATION = 24
_FILE_PIPE_DISCONNECTED_STATE = 1
_FILE_PIPE_CLOSING_STATE = 4
_PIPE_DISCONNECT_STATUSES = frozenset({0xC00000B0, 0xC00000B1, 0xC000014B})


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [("status_or_pointer", ctypes.c_void_p), ("information", ctypes.c_size_t)]


class _PipeLocalInformation(ctypes.Structure):
    _fields_ = [
        ("pipe_type", ctypes.c_uint32),
        ("configuration", ctypes.c_uint32),
        ("maximum_instances", ctypes.c_uint32),
        ("current_instances", ctypes.c_uint32),
        ("inbound_quota", ctypes.c_uint32),
        ("read_data_available", ctypes.c_uint32),
        ("outbound_quota", ctypes.c_uint32),
        ("write_quota_available", ctypes.c_uint32),
        ("state", ctypes.c_uint32),
        ("end", ctypes.c_uint32),
    ]


@lru_cache(maxsize=1)
def _nt_query_information() -> Any:
    try:
        query = getattr(ctypes, "WinDLL")("ntdll").NtQueryInformationFile
    except (AttributeError, OSError):
        return None
    query.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_IoStatusBlock),
        ctypes.POINTER(_PipeLocalInformation),
        ctypes.c_uint32,
        ctypes.c_int32,
    ]
    query.restype = ctypes.c_int32
    return query


def _handle_is_disconnected(handle: int, query: Any) -> bool:
    io_status = _IoStatusBlock()
    pipe = _PipeLocalInformation()
    size = ctypes.sizeof(pipe)
    status = query(handle, ctypes.byref(io_status), ctypes.byref(pipe), size, _FILE_PIPE_LOCAL_INFORMATION)
    if status == 0 and io_status.information == size:
        return pipe.state in {_FILE_PIPE_DISCONNECTED_STATE, _FILE_PIPE_CLOSING_STATE}
    return (status & 0xFFFFFFFF) in _PIPE_DISCONNECT_STATUSES


def output_pipe_closed(fd: int) -> bool:
    """Return true for a confirmed disconnect; unsupported probes return false."""
    if os.name != "nt":
        return False
    import msvcrt

    try:
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            return False
        query = _nt_query_information()
        return query is not None and _handle_is_disconnected(msvcrt.get_osfhandle(fd), query)
    except OSError:
        return False
