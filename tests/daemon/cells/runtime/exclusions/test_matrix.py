"""Independent predicates for the publication matrix, including the cancellation edge."""

from itertools import product


def test_one_publication_rule_per_input():
    from mobe.core.domain.cells.runtime.holder.publication import choose

    seen = set()
    for held, carried, excluded, pending, old, copy in product(
        (None, False, True),
        (None, False, True),
        (None, False, True),
        (False, True),
        (False, True),
        ("missing", "present", "unverified", "unreadable"),
    ):
        ready = held is True and carried is False
        known = ready and excluded is not None
        readable = known and copy != "unreadable"
        free = readable and not pending
        active = free and not excluded
        rules = {
            "A1": held is None,
            "B1": ready and excluded is None,
            "B2": held is False,
            "B3": readable and pending,
            "B4": free and excluded and copy == "present",
            "B5": free and excluded and copy == "missing",
            "B7": active and not old and copy == "present",
            "B8": active and copy == "missing",
            "B9": active and old and copy == "present",
            "B10": held is True and carried is not False,
            "B11": active and copy == "unverified",
            "B12": free and excluded and copy == "unverified",
            "B13": known and copy == "unreadable",
        }
        matches = [key for key, applies in rules.items() if applies]
        assert len(matches) == 1
        actual = choose(held, carried, excluded, pending, old, copy)
        assert actual.name == matches[0]
        seen.add(actual.name)
    assert choose(True, False, False, False, False, "finished").name == "B6"
    assert seen | {"B6"} == {"A1"} | {f"B{i}" for i in range(1, 14)}
