"""Named business hook consumers registered by the shell composition root."""

from mobe.core.app.biz_hooks.reminder import ReplyReminderConsumer
from mobe.core.app.application.ports import HookConsumersDeps


def hook_consumers(deps: HookConsumersDeps):
    """Build the daemon bus consumers from daemon-owned runtime inputs."""

    del deps
    return {}


def reply_reminder_consumer_factory(port):
    """Wrap the daemon's reminder port as the biz bus consumer (WP7 §1.3).

    The logger comes from the port itself, so the shell needs no second deps
    object for the reminder lane.
    """

    return ReplyReminderConsumer(port=port, logger=port.log)


__all__ = ["hook_consumers", "reply_reminder_consumer_factory"]
