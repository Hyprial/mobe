# The review candidate changes only how the pool chooses its next job.
# A second, pool-only check removes a waiting head while its space is still busy.
import runpy
import threading
from contextlib import ExitStack
from pathlib import Path

fixture = runpy.run_path(str(Path(__file__).with_name('meshfair.py')))
Pool = fixture['Pool']


class Candidate(Pool):
    def take(self):
        with self.cv:
            while True:
                for i, job in enumerate(self.pending):
                    space, peer = job[:2]
                    if space in self.active or (peer and list(self.active.values()).count(peer) >= 2):
                        continue
                    if (i and peer and peer == self.pending[0][1]
                            and self.pending[0][0] in self.active and peer in self.active.values()):
                        continue
                    self.active[space] = peer
                    self.peak = max(self.peak, len(self.active))
                    if peer:
                        self.peer_peak = max(self.peer_peak, list(self.active.values()).count(peer))
                    return self.pending.pop(i)
                if self.stopping and not self.pending:
                    return None
                self.cv.wait()


def first_turn(pool, ids, dev, p, old, alt, submit, run, finish):
    new = submit('C', 'P')
    finish(p[0])
    nxt = submit('S', 'R')
    spare = threading.Event()
    free = pool.submit(ids['D'], None, spare.set)
    assert spare.wait(2)
    free.result(timeout=3)
    with pool.cv:
        assert not new.entered.is_set() and not old.entered.is_set() and len(pool.pending) == 3
    finish(alt)
    run(old)
    assert not new.entered.is_set() and not nxt.entered.is_set()
    finish(old)
    run(new)
    run(nxt)
    finish(new)
    finish(nxt)
    finish(p[1])
    assert pool.drain() and not pool.failures and len(dev.replies) == 6
    print('candidate: unrelated job ran, oldest S/P started before C/P and S/R, replies',
          len(dev.replies), 'peak', pool.peak, 'P peak', pool.peer_peak)


def cancellation():
    pool = Candidate(4)
    release = threading.Event()
    started = threading.Barrier(3, timeout=3)

    def hold():
        started.wait()
        assert release.wait(5)

    try:
        busy = [pool.submit('S', 'Q', hold), pool.submit('B', 'P', hold)]
        started.wait()
        old = pool.submit('S', 'P', lambda: None)
        later = pool.submit('C', 'P', lambda: 'started')
        pool.submit('D', None, lambda: None).result(timeout=2)
        with pool.cv:
            assert [job[-1] for job in pool.pending] == [old, later]
            pool.pending.pop(0)
            pool.cv.notify_all()
        assert old.cancel()
        assert later.result(timeout=2) == 'started' and not any(f.done() for f in busy)
        print('cancelled S/P, C/P started while S/Q and B/P were still running')
    finally:
        release.set()
        pool.close()
    assert not pool.failures and pool.drain()


if __name__ == '__main__':
    with ExitStack() as stack:
        fixture['exercise'](stack, Candidate(4), first_turn)
    cancellation()
