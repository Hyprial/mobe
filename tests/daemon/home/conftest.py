import pytest

from mobe.core.engine.scheduler import GenerationScheduler


class _ManualTimer:
    def __init__(self, delay, callback, args):
        self.delay, self.callback, self.args = delay, callback, args
        self.daemon = False

    def start(self):
        pass

    def cancel(self):
        pass

    def fire(self):
        self.callback(*self.args)


@pytest.fixture
def manual_schedulers():
    made = []

    def make():
        scheduler = GenerationScheduler(timer_factory=_ManualTimer)
        made.append(scheduler)
        return scheduler

    yield make
    for scheduler in made:
        assert scheduler.shutdown(5.0)
