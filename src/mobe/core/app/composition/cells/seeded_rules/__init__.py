"""Every rule set a version of the daemon has seeded into a Claude member (#2982).

A document does not mark who wrote its rules.  A reader tells the seeded ones
from the user's own by comparing them with the current ``managed-worker``
template and with ``past.json``, which keeps the sets earlier versions seeded,
newest first.  A change of the template's rules adds the replaced set to
``past.json``; an entry is never removed, because old documents keep it.
"""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files

from mobe.core.runtime.harness.turn_delivery.channel.templates import load_worker_channel_template

SEED_TEMPLATE = "managed-worker"

RuleSet = tuple[tuple[str, ...], tuple[str, ...]]


@lru_cache(maxsize=1)
def seeded_rule_sets() -> tuple[RuleSet, ...]:
    """The ``(allow, deny)`` pairs, the current one first."""

    past = json.loads(files(__name__).joinpath("past.json").read_text(encoding="utf-8"))["past"]
    current = load_worker_channel_template(SEED_TEMPLATE).member_rules()
    return (current, *((tuple(item["allow"]), tuple(item["deny"])) for item in past))


__all__ = ["SEED_TEMPLATE", "seeded_rule_sets"]
