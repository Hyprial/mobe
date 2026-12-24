"""Choose the package source one uv child downloads from.

uv's own source is kept when the user configured one, when the network is
isolated and when the official source is fast enough.  A choice applies to a
single uv child: nothing is written to uv's configuration or the environment.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from mobe.kernel.impl.package_source.catalog import (
    MIRROR_SOURCES,
    OFFICIAL_SOURCE,
    SAMPLE,
    PackageSample,
    PackageSource,
    why_not_to_choose,
)
from mobe.kernel.impl.package_source.probe import LIMIT_SECONDS, measure

__all__ = [
    "LIMIT_SECONDS",
    "MIRROR_SOURCES",
    "OFFICIAL_SOURCE",
    "PackageSource",
    "PackageSourceChoice",
    "choose_package_source",
    "next_package_source",
    "why_not_to_choose",
]


@dataclass(frozen=True, slots=True)
class PackageSourceChoice:
    """The source for one uv child, and why.

    ``index_url`` is ``None`` when uv gets no index argument: for the official
    source and whenever the user's own configuration decides.  ``chosen`` is
    false in the second case, and then no other source may be tried.
    ``measured`` is false when no source delivered the sample in time.
    """

    source: PackageSource
    reason: str
    seconds: float = 0.0
    chosen: bool = True
    measured: bool = False

    @property
    def index_url(self) -> str | None:
        return None if self.source == OFFICIAL_SOURCE else self.source.index_url


def choose_package_source(
    environ: Mapping[str, str],
    *,
    official: PackageSource = OFFICIAL_SOURCE,
    mirrors: Sequence[PackageSource] = MIRROR_SOURCES,
    sample: PackageSample = SAMPLE,
    limit: float = LIMIT_SECONDS,
) -> PackageSourceChoice:
    """The source to use first, for a uv child that gets ``environ``."""

    kept = why_not_to_choose(environ)
    if kept is not None:
        return PackageSourceChoice(OFFICIAL_SOURCE, kept, chosen=False)
    found = measure(environ, official=official, mirrors=mirrors, sample=sample, limit=limit)
    mirror = found.source is not None and found.source != official
    return PackageSourceChoice(
        found.source if mirror else OFFICIAL_SOURCE,
        found.reason,
        found.seconds,
        measured=found.source is not None,
    )


def next_package_source(
    environ: Mapping[str, str],
    failed: PackageSourceChoice,
    *,
    mirrors: Sequence[PackageSource] = MIRROR_SOURCES,
    sample: PackageSample = SAMPLE,
    limit: float = LIMIT_SECONDS,
) -> PackageSourceChoice | None:
    """The one source to try after uv failed with ``failed``, if there is any.

    After a mirror it is the official source.  Only after the official source
    failed are the mirrors contacted, and the fastest usable one is returned.

    The caller owns the end of its retries, as this function keeps no history.
    An update calls it once.  A Claude SDK start calls it only when its existing
    reconnect or the next start downloads again, within the usual start limit.
    """

    if not failed.chosen or why_not_to_choose(environ) is not None:
        return None
    if failed.source != OFFICIAL_SOURCE:
        return PackageSourceChoice(OFFICIAL_SOURCE, "the mirror failed")
    found = measure(environ, official=None, mirrors=mirrors, sample=sample, limit=limit)
    if found.source is None:
        return None
    return PackageSourceChoice(found.source, "the official source failed", found.seconds)
