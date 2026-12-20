"""O2a: one daemon-owned default resolver; inactive orgs never qualify."""

from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.network import ipc
from tests.support.org_keys import org_key
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError
from tests.daemon.org.cell_actor.test_org_cell_actor import joined_org as joined_org

A = org_key("a")
B = org_key("b")


@pytest.fixture
def context_app(tmp_path, monkeypatch):
    rows = [
        {"org": name, "name": "Same label", "spaceId": name.removeprefix("group-"), "state": "active", "role": "owner", "devices": 0}
        for name in (A, B)
    ]
    events = []
    app = SimpleNamespace(mobe_home=tmp_path, _log=lambda *args, **kw: events.append((args, kw)))
    monkeypatch.setattr(ipc, "_request_service", lambda app: SimpleNamespace(list=lambda: {"orgs": rows, "leftOrgs": []}))
    return app, rows, events


def call(app, method, **params):
    return METHOD_REGISTRY.invoke(app, method, params)


@pytest.mark.parametrize("side", ["owner", "replica"])
def test_context_reports_unreadable_directory_without_writing_current(joined_org, monkeypatch, side):
    owner, replica, org, space_id = joined_org
    app = owner if side == "owner" else replica
    assert call(app, "org.use", org=org)["current"] == org
    assert call(app, "org.resolve", org=org)["spaceId"] == space_id
    current = app.mobe_home / "state/org/current.json"
    original_contents = current.read_bytes()
    original_stat = current.stat()
    fs = app._require_orgfs_runtime().facade
    members = fs.members

    def unavailable(requested):
        if requested == space_id:
            raise OrgFsError("unavailable", {"spaceId": space_id})
        return members(requested)

    with monkeypatch.context() as fault:
        fault.setattr(fs, "members", unavailable)
        for method, params in (
            ("org.list", {}),
            ("org.use", {"org": org}),
            ("org.use", {"clear": True}),
            ("org.resolve", {"org": org}),
            ("org.resolve", {}),
        ):
            with pytest.raises(DaemonRequestError) as error:
                call(app, method, **params)
            assert (error.value.code, error.value.data) == ("unavailable", {"spaceId": space_id}), method
            assert current.read_bytes() == original_contents
            stat = current.stat()
            assert (stat.st_ino, stat.st_mtime_ns) == (original_stat.st_ino, original_stat.st_mtime_ns)

    assert call(app, "org.resolve")["spaceId"] == space_id
    assert call(app, "org.use", clear=True)["current"] is None


def test_current_explicit_clear_and_ambiguity(context_app):
    app, rows, events = context_app
    assert call(app, "org.use", org=B)["current"] == B
    assert call(app, "org.resolve")["spaceId"] == B.removeprefix("group-")
    assert call(app, "org.resolve", org=A)["spaceId"] == A.removeprefix("group-")
    listing = call(app, "org.list")["orgs"]
    assert [(r["kind"], r["current"]) for r in listing] == [("work", False), ("work", True)]
    call(app, "org.use", clear=True)
    with pytest.raises(DaemonRequestError) as error:
        call(app, "org.resolve")
    assert error.value.code == "ORG_REQUIRED"
    assert error.value.data["candidates"] == sorted([A, B])
    assert any("org.current.changed" in args for args, kw in events)


@pytest.mark.parametrize("state", ["left", "deleted", "sync-problem", "partial", "legacy-active", "creating"])
def test_inactive_current_clears_and_reports(context_app, state):
    app, rows, events = context_app
    call(app, "org.use", org=B)
    rows[1]["state"] = state
    result = call(app, "org.resolve")
    assert result["org"] == A
    assert result["notices"]
    assert not any(r["current"] for r in call(app, "org.list")["orgs"])
    with pytest.raises(DaemonRequestError):
        call(app, "org.resolve", org=B)


def test_home_isolation_and_work_org_listing(context_app, tmp_path):
    app, rows, events = context_app
    call(app, "org.use", org=B)
    other = SimpleNamespace(mobe_home=tmp_path / "other", _log=app._log)
    with pytest.raises(DaemonRequestError) as error:
        call(other, "org.resolve")
    assert error.value.code == "ORG_REQUIRED"
    rows[:] = [{**rows[0], "org": A}]
    result = call(app, "org.resolve")
    assert result["org"] == A
    assert call(app, "org.list")["orgs"][0]["kind"] == "work"


@pytest.mark.parametrize("params", [{"spaceId": A.removeprefix("group-"), "org": B}, {"org": "../bad"}])
def test_untrusted_selection_refused(context_app, params):
    app, rows, events = context_app
    with pytest.raises(DaemonRequestError) as error:
        call(app, "org.resolve", **params)
    assert error.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize("spaceId", ["foreign", "plain-space"])
@pytest.mark.parametrize("org", ["../bad", "no-such-org", B])
def test_foreign_space_with_invalid_explicit_org_refused(context_app, spaceId, org):
    app, rows, events = context_app
    if org == B:
        rows[1]["state"] = "left"
    with pytest.raises(DaemonRequestError) as error:
        call(app, "org.resolve", spaceId=spaceId, org=org)
    assert error.value.code == "INVALID_ARGUMENT"


def test_foreign_space_without_explicit_org_passes_through(context_app):
    app, rows, events = context_app
    rows[1]["state"] = "left"
    result = call(app, "org.resolve", spaceId="plain-space")
    assert result["org"] is None
    assert result["spaceId"] == "plain-space"
    assert result["notices"]
    result = call(app, "org.resolve", spaceId="foreign", org=A)
    assert result["org"] == A
    assert result["spaceId"] == "foreign"
    assert result["notices"]


def test_foreign_space_passes_through_with_observe_notice(context_app):
    app, rows, events = context_app
    result = call(app, "org.resolve", spaceId="foreign")
    assert result["org"] is None
    assert result["spaceId"] == "foreign"
    assert any("observe" in notice.lower() for notice in result["notices"])
    result = call(app, "org.resolve", spaceId="foreign", org=B)
    assert result["org"] == B
    assert result["spaceId"] == "foreign"
    assert result["notices"]
    assert any("org.observe.space_passthrough" in args for args, kw in events)


def test_space_outside_active_orgs_resolves_without_orgs(context_app, monkeypatch):
    app, rows, events = context_app
    monkeypatch.setattr(
        ipc, "_request_service", lambda app: SimpleNamespace(list=lambda: {"orgs": [], "leftOrgs": []})
    )
    result = call(app, "org.resolve", spaceId="plain-space")
    assert result["org"] is None
    assert result["spaceId"] == "plain-space"
    assert result["notices"]


def test_stale_current_notice_survives_required_error(context_app):
    app, rows, events = context_app
    call(app, "org.use", org=B)
    rows.clear()
    with pytest.raises(DaemonRequestError) as error:
        call(app, "org.resolve")
    assert error.value.code == "ORG_REQUIRED"
    assert error.value.data["notices"]


@pytest.mark.parametrize("params", [{}, {"org": A, "clear": True}, {"clear": False}])
def test_use_requires_exactly_one_action(context_app, params):
    with pytest.raises(DaemonRequestError) as error:
        call(context_app[0], "org.use", **params)
    assert error.value.code == "INVALID_ARGUMENT"


def _name_based_rows(rows):
    for index, row in enumerate(rows):
        row.update(org=f"group-old-{index}", name=None)
    return [row["spaceId"] for row in rows]


def test_upgrade_lists_both_old_directories_without_changing_membership(context_app):
    app, rows, _ = context_app
    ids = _name_based_rows(rows)
    result = call(app, "org.list")
    assert [(r["spaceId"], r["state"], r["current"]) for r in result["orgs"]] == [
        (space_id, "active", False) for space_id in ids
    ]
    assert len(result["notices"]) == 2
    for space_id, notice in zip(ids, result["notices"], strict=True):
        assert space_id in notice and "cannot be selected" in notice
        assert "migration" in notice and "authorityDevice" in notice
        assert "docs/guides/migration-org-identity.md" in notice
    assert call(app, "org.list") == result


def test_upgrade_refusal_identifies_only_the_requested_directory(context_app):
    app, rows, _ = context_app
    ids = _name_based_rows(rows)
    for space_id in ids:
        with pytest.raises(DaemonRequestError) as error:
            call(app, "org.resolve", org=space_id)
        assert error.value.code == "INVALID_ARGUMENT"
        assert "migration" in str(error.value)
        assert error.value.data["candidates"] == []
        notice, = error.value.data["notices"]
        assert space_id in notice and "docs/guides/migration-org-identity.md" in notice
        assert all(other not in notice for other in ids if other != space_id)


def test_old_directory_cannot_replace_current_or_pollute_other_results(context_app):
    app, rows, _ = context_app
    old_id, = _name_based_rows(rows[:1])
    current = B.removeprefix("group-")
    call(app, "org.use", org=current)
    for selector in (old_id, A, f"id:{old_id[:10]}", "group-old-0"):
        with pytest.raises(DaemonRequestError) as error:
            call(app, "org.use", org=selector)
        assert error.value.data["candidates"] == [B]
        assert old_id in error.value.data["notices"][0]
    assert call(app, "org.resolve")["org"] == B
    assert call(app, "org.resolve", org=current)["notices"] == []
    with pytest.raises(DaemonRequestError) as error:
        call(app, "org.resolve", org="unknown")
    assert error.value.data == {"candidates": [B], "notices": []}
    assert call(app, "org.resolve", spaceId=old_id)["org"] is None


@pytest.mark.parametrize("condition", ["partial", "left", "invalid", "absent"])
def test_skip_migration_advice_for_unrelated_rows(context_app, monkeypatch, condition):
    app, rows, _ = context_app
    _name_based_rows(rows[:1])
    listing = {"orgs": rows, "leftOrgs": [], "notices": ["existing"]}
    if condition == "partial":
        rows[0]["state"] = "partial"
    elif condition == "left":
        listing["leftOrgs"].append(rows[0]["org"])
    else:
        rows[0]["spaceId"] = "invalid" if condition == "invalid" else None
    service = SimpleNamespace(list=lambda: listing)
    monkeypatch.setattr(ipc, "_request_service", lambda app: service)
    assert call(app, "org.list")["notices"] == ["existing"]
