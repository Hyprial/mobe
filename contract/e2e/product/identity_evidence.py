"""Identity comparisons for the product checks. No account or invitation contents are logged."""


def same_direct(assistant, before, after, opened):
    matches = [key for key, peer in before if peer == assistant]
    return (
        bool(opened)
        and matches == [opened]
        and len({key for key, _ in before}) == len(before)
        and sorted(before) == sorted(after)
    )


def clean_snapshot(before, after, writes):
    return before == after and writes == 0


def checked_once(owner_rows, applicant_rows, expected, receipts, original):
    return (
        receipts == 1 and original and len(set(expected)) == 2
        and sorted(owner_rows) == sorted(applicant_rows) == sorted(expected)
    )


def same_names(*, distinct, profile, returned, unchanged):
    return distinct and profile and returned and unchanged


def signed_out(status, old):
    return status.get("authenticated") is False and any(
        row["operationId"] == old and row["state"] == "cancelled" for row in status["operations"]
    )


def login_retry(status, proof):
    return (
        proof["opened"] and proof["renewed"] and proof["old"] != proof["current"]
        and signed_out(status, proof["old"])
        and any(row["operationId"] == proof["current"] and row["state"] == "pending" for row in status["operations"])
    )


def continuing_work(proof):
    return all(proof[k] for k in ("work", "switched", "hiddenGroup", "hiddenPerson", "preserved", "restoredPerson"))


def contact_identity(proof):
    return all(proof[k] for k in ("memberAccount", "memberProfile", "provider", "correctChat", "agentChat"))


def replacement_preview(proof):
    return all(proof.get(k) for k in ("rechecked", "noAdmission", "preview", "beforeClose", "cancelled", "clean"))
