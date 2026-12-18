"""Install the authenticated, read-only feed exchange separately from push delivery."""

from functools import partial

from mobe.core.app.application.messaging.feed.recovery import FeedReads, export_pages
from mobe.core.domain.messaging.interface import RecordUnavailable
from mobe.core.runtime.ports import StorageError
from mobe.core.runtime.ports.interface import HandoffError
from mobe.kernel import DaemonRequestError

from .admission import admitted
from .channel import FeedChannel


def install(app, session, keys):
    if not callable(getattr(session, "declare_query_handler", None)):
        return None
    allowed = partial(admitted, app)

    def read(peer):
        try:
            return export_pages(app, peer, allowed=allowed)
        except (StorageError, RecordUnavailable, DaemonRequestError) as exc:
            raise HandoffError("feed unavailable") from exc

    channel = FeedChannel(app, session, keys, read)
    try:
        channel.peers()
        channel.register_feed_reader()
    except (OSError, ValueError, RuntimeError, DaemonRequestError):
        channel.close()
        return None
    return FeedReads(app, channel, allowed=allowed)
