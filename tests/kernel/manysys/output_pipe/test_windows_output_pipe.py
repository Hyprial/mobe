"""Exercise the metadata query ABI and disconnect mapping without Windows."""

import ctypes

import pytest

from mobe.kernel.impl.manysys import output_pipe


@pytest.mark.parametrize(
    ("status", "state", "written", "closed"),
    [
        (0, 1, 40, True),
        (0, 2, 40, False),
        (0, 3, 40, False),
        (0, 4, 40, True),
        (0, 4, 0, False),
        (0xC00000B0, 0, 0, True),
        (0xC00000B1, 0, 0, True),
        (0xC000014B, 0, 0, True),
        (0xC0000003, 4, 40, False),
        (0xC0000022, 4, 40, False),
    ],
)
def test_query_only_treats_confirmed_disconnect_as_closed(status, state, written, closed):
    handle = 42

    def query(queried_handle, io_status, info, size, info_class):
        assert (queried_handle, size, info_class) == (handle, 40, 24)
        ctypes.cast(io_status, ctypes.POINTER(ctypes.c_size_t))[1] = written
        ctypes.cast(info, ctypes.POINTER(ctypes.c_uint32))[8] = state
        return ctypes.c_int32(status).value

    assert output_pipe._handle_is_disconnected(handle, query) is closed
