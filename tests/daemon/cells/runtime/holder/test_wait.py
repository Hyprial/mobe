from mobe.core.domain.cells.runtime.holder import ConflictWait


def test_wait_doubles_after_attempts_and_expires_only_after_quiet():
    now = 0
    wait = ConflictWait(lambda: now)
    key = ("cell", "space")
    for duration in (5000, 10000, 20000, 40000, 80000, 160000, 320000, 600000, 600000):
        wait.attempted(key)
        assert not wait.active(("cell", "another"))
        now += duration - 1
        assert wait.active(key)
        wait.differing(key)
        now += 1
        assert not wait.active(key)
        wait.expire()
    now += 1199999
    wait.expire()
    wait.attempted(key)
    now += 5000
    assert not wait.active(key)
    assert not ConflictWait(lambda: now).active(key)
