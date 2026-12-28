"""Phase 3 behavior against in-memory snapshots; no cloud credentials."""

from scripts.feedback import phase3 as p
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import Mock

from scripts.feedback import sync as s


def phase3():
    from scripts.feedback import phase3 as implementation

    return implementation


def issue(number, state="open", assignees=()):
    return {"number": number, "id": number + 10000, "node_id": f"I_{number}",
            "title": f"Test issue {number}", "state": state,
            "state_reason": "completed" if state == "closed" else None,
            "html_url": s.DEST + str(number),
            "assignees": [{"login": name} for name in assignees]}


def pull(number, body, state="open", merged_at=None, association: str | None = "MEMBER"):
    return {"number": number, "body": body, "state": state, "merged_at": merged_at,
            "author_association": association,
            "draft": True, "html_url": f"https://github.com/{s.PUBLIC_REPO}/pull/{number}"}


def in_repo(pr, kind="User"):
    return {**pr, "same_repository": True, "author_type": kind}


def from_fork(pr):
    return {**pr, "same_repository": False, "author_type": "User"}


def feedback(one, **pm):
    return {s.NUM: one["id"], s.URL: one["html_url"], s.ITEM: "itemA",
            s.KEY: "GH-" + str(one["number"]), s.STATUS: ["已加入看板"], **pm}


def sample_cloud():
    api = Mock()
    one = issue(10, assignees=("outdated",))
    row = feedback(one, 优先级=["P2"], 处理状态=["解决中"], 解决版本="v1.2",
                   负责人=[{"id": "ou_mapped"}, {"id": "ou_unmapped"}])
    api.issues.return_value = [one]
    api.pulls.return_value = [pull(25, "Issue: #10")]
    api.open_pulls.return_value = []
    api.read_issue.side_effect = lambda number: next(one for one in api.issues.return_value if one['number'] == number)
    api.done_status_history.return_value = {"itemA": "automation-done"}
    api.feedback_records.return_value = [("recLinked", row)]
    api.feedback_record.return_value = ("recLinked", row)
    api.member_records.return_value = [("recMember", {"飞书人员": [{"id": "ou_mapped"}],
                                                         "GitHub 登录名": "Test-Dev"})]
    schema = {"处理状态": ("待解决", "解决中"), "优先级": ("P0", "P1", "P2"), "解决版本": None}
    api.feedback_schema.return_value = schema
    fields = {name: {"id": f"field{i}", "type": "SINGLE_SELECT" if values else "TEXT",
                     "options": {option: option for option in values or ()}}
              for i, (name, values) in enumerate({**schema, "Status": ("Todo", "In progress", "Done")}.items())}
    api.project_fields.return_value = api.ensure_project_fields.return_value = fields
    items = {one["html_url"]: {"id": "itemA", "values": {"Status": "Todo"}}}
    api.project_items.return_value = api.ensure_project_items.return_value = items
    api.progress_table.return_value = "tblProgress"
    api.progress_records.return_value = []
    return api


class PureFacts(unittest.TestCase):
    def test_only_standalone_issue_lines_outside_fences_are_associations(self):
        body = ("Text Issue: #1\nDesign-PR: #2\n  Issue: #3  \r\n"
                "Issue: #4 and #7\n```md\nIssue: #5\n```\n"
                "~~~\nIssue: #8\n~~~\nIssue: #6\nIssue: #3\n")
        self.assertEqual(phase3().parse_issue_refs(body), {3, 6})
        self.assertEqual(phase3().parse_issue_refs(None), set())

    def test_development_state_precedence_and_closed_draft(self):
        dev_status = phase3().dev_status
        draft = pull(25, "Issue: #10")
        abandoned = pull(26, "Issue: #10", state="closed")
        merged = dict(pull(27, "Issue: #10", "closed", "2026-01-01T00:00:00Z"), design_files_only=False)
        self.assertEqual(dev_status(issue(10), []), "Todo")
        self.assertEqual(dev_status(issue(10), [abandoned]), "Todo")
        self.assertEqual(dev_status(issue(10), [abandoned, draft]), "In progress")
        self.assertEqual(dev_status(issue(10), [draft, merged]), "In progress")
        self.assertEqual(dev_status(issue(10, "closed"), [draft]), "Done")
        self.assertEqual(dev_status(issue(10, "closed"), []), "Done")
        self.assertEqual(dev_status(issue(10, "closed"), [abandoned]), "Done")
        self.assertEqual(set(phase3().index_prs([draft, pull(28, None)])), {10})

    def test_pr_event_and_full_reconcile_run_the_same_status_rules(self):
        for operation, run in (("pr_change", lambda api: p.pr_change(api, 25)), ("reconcile", p.reconcile)):
            for case, (state, reason, refs, expected) in enumerate((
                ("closed", "completed", [pull(25, "Issue: #10")], "Done"),
                ("open", "reopened", [pull(25, "Issue: #10", "closed", "2026-01-01")], "In progress"),
                ("open", None, [pull(25, "Issue: #10")], "In progress"),
                ("open", None, [pull(25, "Issue: #10", "closed", "2026-01-01")], "In progress"),
                ("open", None, [], "Todo"),
                ("open", None, [pull(25, "Issue: #10", "closed")], "Todo"),
            )):
                with self.subTest(operation=operation, case=case):
                    api = sample_cloud()
                    one = api.issues.return_value[0]
                    one.update(state=state, state_reason=reason)
                    api.feedback_records.return_value = []
                    api.pulls.return_value = refs
                    api.project_items.return_value[one["html_url"]]["values"][p.STATUS] = None
                    api.recent_status_edits.return_value = set()
                    run(api)
                    self.assertEqual(api.write_project.call_args.args[0], [("itemA", p.STATUS, expected)])
                    self.assertEqual(api.write_progress.call_args.args[1][0][p.DEV_STATUS], p.DEV[expected])

    def test_only_trusted_pr_bodies_affect_project_and_progress_writes(self):
        for association in ("NONE", "CONTRIBUTOR", None, "OWNER", "MEMBER", "COLLABORATOR"):
            with self.subTest(association=association):
                api = sample_cloud()
                api.feedback_records.return_value = []
                pr = pull(25, "No issue selected yet", association=association)
                api.pulls.return_value = [pr]
                p.reconcile(api)
                _, rows, _ = api.write_progress.call_args.args
                api.progress_records.return_value = [("recProgress", rows[0])]
                api.write_project.reset_mock()
                api.write_progress.reset_mock()
                pr["body"] = "Issue: #10"
                p.reconcile(api)
                if association in ("OWNER", "MEMBER", "COLLABORATOR"):
                    api.write_project.assert_called_once_with([("itemA", p.STATUS, "In progress")],
                                                              api.project_fields.return_value,
                                                              status_urls={"itemA": s.DEST + "10"})
                    _, created, updated = api.write_progress.call_args.args
                    self.assertEqual(created, [])
                    self.assertEqual(updated["recProgress"][p.DEV_STATUS], p.DEV["In progress"])
                else:
                    api.write_project.assert_not_called()
                    api.write_progress.assert_not_called()

    def test_same_repository_branch_makes_an_issue_line_trusted_for_unlisted_authors(self):
        for association in ("CONTRIBUTOR", "NONE", "FIRST_TIME_CONTRIBUTOR", None):
            with self.subTest(association=association):
                api = sample_cloud()
                api.feedback_records.return_value = []
                api.pulls.return_value = [in_repo(pull(25, "Issue: #10", association=association))]
                p.reconcile(api)
                api.write_project.assert_called_once_with([("itemA", p.STATUS, "In progress")],
                                                          api.project_fields.return_value,
                                                          status_urls={"itemA": s.DEST + "10"})
                _, created, _ = api.write_progress.call_args.args
                self.assertEqual(created[0][p.DEV_STATUS], p.DEV["In progress"])

    def test_fork_missing_repository_and_bot_authors_stay_untrusted(self):
        stranger = pull(25, "Issue: #10", association="CONTRIBUTOR")
        for label, pr in (("fork", from_fork(stranger)),
                          ("head repository unknown", {**stranger, "same_repository": None}),
                          ("missing same_repository field", stranger),
                          ("bot on a same-repository branch", in_repo(stranger, "Bot")),
                          ("unknown author type", in_repo(stranger, "Organization")),
                          ("missing author type", {**stranger, "same_repository": True})):
            with self.subTest(label=label):
                api = sample_cloud()
                api.feedback_records.return_value = []
                api.pulls.return_value = [dict(pr, body="No issue selected yet")]
                p.reconcile(api)
                _, rows, _ = api.write_progress.call_args.args
                api.progress_records.return_value = [("recProgress", rows[0])]
                api.write_project.reset_mock()
                api.write_progress.reset_mock()
                api.pulls.return_value = [pr]
                p.reconcile(api)
                api.write_project.assert_not_called()
                api.write_progress.assert_not_called()

    def test_untrusted_reason_distinguishes_fork_unknown_source_and_unknown_author(self):
        stranger = pull(25, "Issue: #10", association="CONTRIBUTOR")
        self.assertIsNone(p.untrusted_reason(in_repo(stranger)))
        self.assertEqual(p.untrusted_reason(from_fork(stranger)), "fork")
        self.assertEqual(p.untrusted_reason({**stranger, "same_repository": None}), "head-repository-unknown")
        self.assertEqual(p.untrusted_reason(stranger), "head-repository-unknown")
        self.assertEqual(p.untrusted_reason(in_repo(stranger, "Bot")), "bot-author")
        self.assertEqual(p.untrusted_reason(in_repo(stranger, "Organization")), "author-type-unknown")
        self.assertEqual(p.untrusted_reason({**stranger, "same_repository": True}), "author-type-unknown")
        self.assertEqual(p.untrusted_reason({**stranger, "same_repository": True, "author_type": None}),
                         "author-type-unknown")
        self.assertIsNone(p.untrusted_reason(from_fork({**stranger, "author_association": "MEMBER"})))

    def test_listed_associations_remain_trusted_without_a_same_repository_branch(self):
        for association in ("OWNER", "MEMBER", "COLLABORATOR"):
            with self.subTest(association=association):
                for pr in (pull(25, "Issue: #10", association=association),
                           from_fork(pull(25, "Issue: #10", association=association))):
                    api = sample_cloud()
                    api.feedback_records.return_value = []
                    api.pulls.return_value = [pr]
                    p.reconcile(api)
                    api.write_project.assert_called_once_with([("itemA", p.STATUS, "In progress")],
                                                              api.project_fields.return_value,
                                                              status_urls={"itemA": s.DEST + "10"})

    def test_ignored_issue_line_on_an_open_pull_is_reported_before_a_downgrade(self):
        api = sample_cloud()
        one = api.issues.return_value[0]
        api.pulls.return_value = []
        api.open_pulls.return_value = [from_fork(pull(25, "Issue: #10", association="CONTRIBUTOR")),
                                       {**pull(26, "Issue: #10", association="NONE"), "same_repository": None}]
        api.project_items.return_value[one["html_url"]]["values"][p.STATUS] = "In progress"
        output = io.StringIO()
        with redirect_stdout(output):
            p.reconcile(api)
        self.assertIn(("itemA", p.STATUS, "Todo"), api.write_project.call_args.args[0])
        reported = [line for line in output.getvalue().splitlines() if line.startswith("Untrusted Issue lines:")]
        self.assertEqual(len(reported), 1, output.getvalue())
        self.assertRegex(reported[0], r"^Untrusted Issue lines: issue=10 25:fork 26:head-repository-unknown$")
        self.assertNotIn("#10", reported[0])

    def test_each_downgrade_warning_names_its_own_issue(self):
        api = sample_cloud()
        first = api.issues.return_value[0]
        second = issue(11)
        api.issues.return_value = [first, second]
        api.pulls.return_value = []
        api.open_pulls.return_value = [from_fork(pull(25, "Issue: #10\nIssue: #11", association="CONTRIBUTOR"))]
        for one in (first, second):
            api.project_items.return_value[one["html_url"]] = {"id": f"item{one['number']}",
                                                              "values": {p.STATUS: "In progress"}}
        output = io.StringIO()
        with redirect_stdout(output):
            p.reconcile(api)
        reported = [line for line in output.getvalue().splitlines() if line.startswith("Untrusted Issue lines:")]
        self.assertEqual(reported, ["Untrusted Issue lines: issue=10 25:fork",
                                    "Untrusted Issue lines: issue=11 25:fork"], output.getvalue())

    def test_check_reports_actual_status_directions_and_regressions_with_pr_refs(self):
        api = sample_cloud()
        stored = {10: "In progress", 11: "In progress", 12: "Done", 13: "In progress",
                  14: "Todo", 15: "Done", 16: "private-status-value"}
        api.issues.return_value = [issue(number) for number in stored]
        api.project_items.return_value = {
            s.DEST + str(number): {"id": f"item{number}", "values": {p.STATUS: status}}
            for number, status in stored.items()
        }
        api.feedback_records.return_value = []
        api.pulls.return_value = [pull(25, "Issue: #10\nIssue: #14\nIssue: #15"),
                                  pull(26, "Issue: #11", "closed"),
                                  pull(27, "Issue: #12\nIssue: #13", "closed", "2026-01-01", "CONTRIBUTOR")]
        api.open_pulls.return_value = [from_fork(pull(28, "Issue: #13", association="CONTRIBUTOR"))]
        api.read_issue.side_effect = lambda number: issue(number, "closed" if number == 15 else "open")
        api.done_status_history.return_value = {"item12": "automation-done"}
        output = io.StringIO()
        with redirect_stdout(output):
            result = p.reconcile(api, check=True)
        details = self.check_details(output)
        self.assertEqual(details["progress"]["clears"], 0)
        evidence = details["project_status"]
        self.assertEqual(evidence["direction_counts"], {
            "Done -> Todo": 1, "In progress -> Todo": 2, "Todo -> In progress": 1, "other -> Todo": 1,
        })
        self.assertEqual(evidence["issues_by_direction"], {
            "Done -> Todo": [12], "In progress -> Todo": [11, 13],
            "Todo -> In progress": [14], "other -> Todo": [16],
        })
        self.assertEqual(evidence["regressions"], {
            "11": "no-open-or-merged-pr-reference", "12": "merged-pr-reference",
            "13": "open-and-merged-pr-reference",
        })
        self.assertEqual(evidence["regressions_with_pr_refs"], 2)
        self.assertEqual(sum(evidence["direction_counts"].values()), result["changes"]["project.Status"])
        self.assertNotIn("private-status-value", output.getvalue())
        api.write_project.assert_not_called()

    @staticmethod
    def check_details(output):
        prefix = "Check plan details: "
        line, = [line for line in output.getvalue().splitlines() if line.startswith(prefix)]
        return json.loads(line.removeprefix(prefix))

    def test_check_progress_fields_count_creates_updates_and_clears_without_values(self):
        api = sample_cloud()
        first, second = issue(10), issue(11)
        api.issues.return_value = [first, second]
        api.pulls.return_value = []
        api.feedback_records.return_value = []
        row = p.projection(first, [], "Todo", {})
        row.update({p.PRS: "private-old-pr-value", p.TITLE: "private-old-title"})
        api.progress_records.return_value = [("recPrivate", row)]
        output = io.StringIO()
        with redirect_stdout(output):
            result = p.reconcile(api, check=True)
        evidence = self.check_details(output)["progress"]
        self.assertEqual(evidence["create_fields"], {
            p.NUMBER: 1, p.TITLE: 1, p.LINK: 1, s.GH_STATE: 1, p.DEV_STATUS: 1,
        })
        self.assertEqual(evidence["update_fields"], {p.PRS: 1, p.TITLE: 1})
        self.assertEqual(evidence["clears"], 1)
        self.assertEqual(result["changes"]["progress.creates"], 1)
        self.assertEqual(result["changes"]["progress.updates"], 1)
        for value in ("recPrivate", "private-old-pr-value", "private-old-title", first["html_url"], first["title"]):
            self.assertNotIn(value, output.getvalue())
        api.write_progress.assert_not_called()

    def test_merged_design_pr_counts_as_progress_until_issue_closes(self):
        design = dict(pull(25, "Issue: #10", "closed", "2026-01-01"), title="design: streaming")
        self.assertEqual(p.dev_status(issue(10), [design]), "In progress")
        self.assertEqual(p.dev_status(issue(10, "closed"), [design]), "Done")
        self.assertEqual(p.dev_status(issue(10), [dict(design, merged_at=None)]), "Todo")

    def test_multi_row_ignores_blank_priority_but_requires_agreement_on_other_fields(self):
        rows = [p.pm_values({p.PRIORITY: ["P2"], p.TRIAGE: ["待解决"], p.VERSION: "v1"}), p.pm_values({})]
        self.assertEqual(p.resolve_pm(rows), ({p.PRIORITY: "P2", p.OWNER: ()}, [p.TRIAGE, p.VERSION]))

    def test_members_normalize_by_identity_only_and_skip_ambiguous_mapping(self):
        def member(who, login):
            return "recSample", {"飞书人员": who, "GitHub 登录名": login}

        rows = [member([{"id": "ou_A"}], "Test-Dev"),
                member([{"id": "ou_A"}], "test-dev"),
                member([{"id": "ou_B"}], "other-dev"),
                member([{"id": "ou_B"}], "another-dev"),
                member([{"name": "Not an identity"}], "also-dev"),
                member([{"id": "ou_C"}], "not a GitHub login")]
        mapping = phase3().member_map(rows)
        users = [{"id": "ou_B"}, {"id": "ou_A"}, {"id": "ou_A"}, {"id": "ou_C"}]
        self.assertEqual(phase3().mapped_assignees(users, mapping), ({"test-dev"}, {"ou_B", "ou_C"}))
        self.assertEqual(phase3().mapped_assignees(None, mapping), (set(), set()))


class Handlers(unittest.TestCase):
    def assert_no_write(self, api):
        for name in ("ensure_project_fields", "ensure_project_items", "write_project",
                     "set_assignees", "write_progress", "flag_publication_risk",
                     "reserve_publication", "submit_publication", "link_publication"):
            getattr(api, name).assert_not_called()

    def audit_cloud(self):
        api = sample_cloud()
        one = api.issues.return_value[0]
        pr = api.pulls.return_value[0]
        api.project_items.return_value[one["html_url"]]["values"][p.STATUS] = "In progress"
        api.feedback_records.return_value = []
        api.progress_records.return_value = [("recDev", p.projection(one, [pr], "In progress", {}))]
        api.recent_status_edits.return_value = []
        planned = replace(p.snapshot(api), read_started_at=datetime(2026, 12, 23, 2, 47, 34, tzinfo=timezone.utc))
        return api, planned

    def consistency_audit(self, api, planned, *, omit_feedback=False):
        from scripts.feedback import check_consistency as checker
        cloud = Mock()
        board = {url: item['id'] for url, item in api.project_items.return_value.items()}
        cloud.records.return_value = [] if omit_feedback else [
            (f'recFixture{one["number"]}', {**feedback(one), s.PUBLIC[0]: one['title'],
                                            s.ITEM: board.get(one['html_url'], 'itemA')})
            for one in planned.issues]
        cloud.mobe_issues.return_value = api.issues.return_value
        cloud.board_items.return_value = board
        checker.audit(cloud, api, gate=True, legacy=(planned.issues, {}, planned.read_started_at), planned=planned)

    def test_new_issue_after_planning_is_counted_without_writing(self):
        api, planned = self.audit_cloud()
        new = dict(issue(26), created_at="2026-12-23T02:51:21Z")
        api.issues.return_value = [*planned.issues, new]
        output = io.StringIO()
        with redirect_stdout(output):
            self.consistency_audit(api, planned)
        self.assertIn("New issues after planning: 1", output.getvalue())
        self.assertIn("new_since_legacy_plan: 1", output.getvalue())
        api.recheck_closed_statuses.assert_not_called()
        self.assert_no_write(api)

    def test_closure_after_planning_is_deferred_then_next_run_applies_it(self):
        api, planned = self.audit_cloud()
        one = planned.issues[0]
        merged = dict(api.pulls.return_value[0], state="closed", merged_at="2026-12-23T02:51:21Z",
                      updated_at="2026-12-23T02:51:21Z", design_files_only=False)
        api.pulls.return_value = [merged]
        private_value = "fixture private title"
        row = api.progress_records.return_value[0][1]
        source = dict(one, title=private_value, state="closed", state_reason="completed",
                      updated_at="2026-12-23T02:51:21Z")
        api.issues.return_value = [source]
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            self.consistency_audit(api, planned)
        self.assertIn("Deferred source changes: 10", output.getvalue())
        self.assertNotIn(private_value, output.getvalue() + errors.getvalue())
        self.assertNotIn("recDev", output.getvalue() + errors.getvalue())
        self.assert_no_write(api)

        def apply_board(changes, fields, *, status_urls):
            self.assertEqual(status_urls, {"itemA": one["html_url"]})
            self.assertEqual(changes, [("itemA", p.STATUS, "Done")])
            api.project_items.return_value[one["html_url"]]["values"][p.STATUS] = "Done"

        def apply_progress(table, creates, updates):
            self.assertEqual(creates, [])
            self.assertEqual(updates["recDev"][p.DEV_STATUS], p.DEV["Done"])
            row.update(updates["recDev"])

        api.write_project.side_effect = apply_board
        api.write_progress.side_effect = apply_progress
        next_plan = []
        p.reconcile(api, capture=next_plan.append)
        self.consistency_audit(api, next_plan[0])
        api.write_project.assert_called_once()
        api.write_progress.assert_called_once()

    def test_audit_rechecks_only_project_done_mismatches_after_concurrent_closure(self):
        from scripts.feedback.phase3_cloud import PhaseCloud

        scenarios = (('CLOSED', 'Done', True), ('OPEN', 'Done', False), ('CLOSED', 'In progress', False))
        for issue_state, project_status, confirmed in scenarios:
            with self.subTest(issue_state=issue_state, project_status=project_status):
                api, planned = self.audit_cloud()
                one, = planned.issues
                url, other = one['html_url'], issue(11)
                api.issues.return_value = [one, other]  # The bulk Issue read still sees both open.
                planned = replace(planned, issues=[one, other])
                api.project_items.return_value = {
                    url: {'id': 'itemA', 'values': {p.STATUS: 'Done'}},
                    other['html_url']: {'id': 'itemB', 'values': {p.STATUS: 'Todo'}},
                }
                api.progress_records.return_value.append(('recOther', p.projection(other, [], 'Todo', {})))
                cloud = Mock(board='projectA', path='base/v3/bases/demo/tables/tblInput/records')
                cloud.gql.return_value = {'nodes': [{
                    'id': 'itemA', 'project': {'id': 'projectA'}, 'status': {'name': project_status},
                    'content': {'url': url, 'state': issue_state, 'closedAt': '2026-12-23T02:51:21Z'},
                }]}
                api.recheck_closed_statuses.side_effect = PhaseCloud(cloud).recheck_closed_statuses
                output = io.StringIO()
                with redirect_stdout(output):
                    if confirmed:
                        self.consistency_audit(api, planned)
                    else:
                        with self.assertRaises(s.Failure) as caught:
                            self.consistency_audit(api, planned)
                        self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
                cloud.gql.assert_called_once()
                self.assertEqual(cloud.gql.call_args.kwargs, {'ids': ['itemA']})
                label = 'Deferred source changes' if confirmed else 'Unresolved Project status'
                self.assertIn(f'{label}: 10', output.getvalue())
                self.assert_no_write(api)

    def test_genuine_missing_feedback_or_progress_still_fails(self):
        for missing_feedback in (True, False):
            with self.subTest(missing_feedback=missing_feedback):
                api, planned = self.audit_cloud()
                if not missing_feedback:
                    api.progress_records.return_value = []
                with self.assertRaises(s.Failure) as caught:
                    self.consistency_audit(api, planned, omit_feedback=missing_feedback)
                self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
                self.assert_no_write(api)

    def test_unexplained_values_fail_even_if_source_changed(self):
        api, planned = self.audit_cloud()
        row = api.progress_records.return_value[0][1]
        private_value = "fixture private readback title"
        one = planned.issues[0]
        api.issues.return_value = [dict(one, title="new source", updated_at="2026-12-23T02:51:21Z")]
        for value in (private_value, ""):
            with self.subTest(value=value):
                row[p.TITLE] = value
                output, errors = io.StringIO(), io.StringIO()
                with redirect_stdout(output), redirect_stderr(errors), self.assertRaises(s.Failure) as caught:
                    self.consistency_audit(api, planned)
                self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
                self.assertNotIn(private_value, output.getvalue() + errors.getvalue())
                self.assertNotIn("recDev", output.getvalue() + errors.getvalue())
        self.assert_no_write(api)

    def test_progress_matching_newer_source_is_deferred_but_duplicates_fail(self):
        api, planned = self.audit_cloud()
        one = planned.issues[0]
        api.issues.return_value = [dict(one, title="new source", updated_at="2026-12-23T02:51:21Z")]
        row = api.progress_records.return_value[0][1]
        row[p.TITLE] = "new source"
        with redirect_stdout(io.StringIO()) as output:
            self.consistency_audit(api, planned)
        self.assertIn("Deferred source changes: 10", output.getvalue())
        api.progress_records.return_value.append(("recDuplicate", dict(row)))
        with self.assertRaises(s.Failure) as caught:
            self.consistency_audit(api, planned)
        self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
        self.assert_no_write(api)

    def test_pr_update_cannot_explain_a_stale_issue_title(self):
        api, planned = self.audit_cloud()
        one = dict(planned.issues[0], updated_at="2026-12-23T02:51:00Z")
        planned = replace(planned, issues=[one])
        api.issues.return_value = [dict(one, title="older version", updated_at="2026-12-23T02:50:00Z")]
        api.pulls.return_value[0] = dict(api.pulls.return_value[0], updated_at="2026-12-23T02:52:00Z")
        api.progress_records.return_value[0][1][p.TITLE] = "older version"
        with self.assertRaises(s.Failure) as caught:
            self.consistency_audit(api, planned)
        self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
        self.assert_no_write(api)

    def test_changed_pr_links_must_match_the_confirmed_new_associations(self):
        api, planned = self.audit_cloud()
        previous_pr = api.pulls.return_value[0]
        api.pulls.return_value = [
            dict(previous_pr, body="", updated_at="2026-12-23T02:51:00Z"),
            dict(pull(26, "Issue: #10"), created_at="2026-12-23T02:52:00Z"),
        ]
        row = api.progress_records.return_value[0][1]
        row[p.PRS] = "#26"
        with redirect_stdout(io.StringIO()) as output:
            self.consistency_audit(api, planned)
        self.assertIn("Deferred source changes: 10", output.getvalue())
        row[p.PRS] = "#25, #26"
        with self.assertRaises(s.Failure) as caught:
            self.consistency_audit(api, planned)
        self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
        self.assert_no_write(api)

    def test_new_hold_cannot_hide_an_unrelated_progress_value(self):
        api, planned = self.audit_cloud()
        api.issues.return_value = [dict(planned.issues[0], state="closed", state_reason="completed",
                                        updated_at="2026-12-23T02:51:00Z")]
        api.recent_status_edits.return_value = {"itemA"}
        api.progress_records.return_value[0][1][p.DEV_STATUS] = p.DEV["Todo"]
        with self.assertRaises(s.Failure) as caught:
            self.consistency_audit(api, planned)
        self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
        self.assert_no_write(api)

    def test_unrelated_issue_update_cannot_hide_a_protected_downgrade(self):
        api, planned = self.audit_cloud()
        one = planned.issues[0]
        design = dict(pull(25, "Issue: #10", "closed", "2026-01-01"), title="design: streaming")
        planned = replace(planned, prs={10: [design]}, deferred_status=frozenset({10}))
        api.pulls.return_value = [design]
        api.issues.return_value = [dict(one, comments=1, updated_at="2026-12-23T02:51:00Z")]
        with self.assertRaises(s.Failure) as caught:
            self.consistency_audit(api, planned)
        self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
        self.assert_no_write(api)

    def test_issue_missing_from_later_scan_does_not_prove_source_change(self):
        api, planned = self.audit_cloud()
        api.issues.return_value = []
        with self.assertRaises(s.Failure) as caught:
            self.consistency_audit(api, planned)
        self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
        self.assert_no_write(api)

    def test_phase3_linked_feedback_is_required_when_issue_is_new_since_legacy(self):
        from scripts.feedback import check_consistency as checker

        api, planned = self.audit_cloud()
        one = dict(planned.issues[0], created_at="2026-12-23T02:48:00Z")
        row = {**feedback(one), s.PUBLIC[0]: one["title"], s.ITEM: "itemA", s.GH_STATE: "打开"}
        planned = replace(planned, records=[("recFixture", row)], issues=[one])
        cloud = Mock()
        cloud.mobe_issues.return_value = [one]
        cloud.board_items.return_value = {one["html_url"]: "itemA"}
        legacy = ([], {}, planned.read_started_at)
        for records in ([("recFixture", row)], [], [("recFixture", {**row, s.GH_STATE: ""})],
                        [("recFixture", {**row, s.URL: ""})]):
            with self.subTest(records=records):
                cloud.records.return_value = records
                if records == planned.records:
                    checker.audit(cloud, api, gate=True, legacy=legacy, planned=planned)
                else:
                    with self.assertRaises(s.Failure) as caught:
                        checker.audit(cloud, api, gate=True, legacy=legacy, planned=planned)
                    self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
        self.assert_no_write(api)

    def test_feedback_status_uses_planned_record_and_proven_newer_value(self):
        from scripts.feedback import check_consistency as checker

        api, planned = self.audit_cloud()
        one = planned.issues[0]
        later = dict(one, state="closed", state_reason="completed", updated_at="2026-12-23T02:51:21Z")
        api.issues.return_value = [later]
        cloud = Mock()
        cloud.mobe_issues.return_value = [later]
        cloud.board_items.return_value = {one["html_url"]: "itemA"}
        row = {**feedback(one), s.PUBLIC[0]: one["title"], s.ITEM: "itemA", s.GH_STATE: "打开"}
        cloud.records.return_value = [("recFixture", row)]
        states = {"recFixture": ("打开", one["html_url"], "2026-12-23T02:50:00Z")}
        legacy = (planned.issues, states, planned.read_started_at)
        checker.audit(cloud, api, gate=True, legacy=legacy, planned=planned)
        row[s.GH_STATE] = "已关闭（完成）"
        with redirect_stdout(io.StringIO()) as output:
            checker.audit(cloud, api, gate=True, legacy=legacy, planned=planned)
        self.assertIn("Deferred feedback changes: 10", output.getvalue())
        states["recFixture"] = ("打开", one["html_url"], "2026-12-23T02:52:00Z")
        with self.assertRaises(s.Failure) as stale:
            checker.audit(cloud, api, gate=True, legacy=legacy, planned=planned)
        self.assertEqual(stale.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
        states["recFixture"] = ("打开", one["html_url"], "2026-12-23T02:50:00Z")
        row[s.GH_STATE] = ""
        with self.assertRaises(s.Failure) as caught:
            checker.audit(cloud, api, gate=True, legacy=legacy, planned=planned)
        self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)
        self.assert_no_write(api)

    def test_repaired_feedback_uses_the_last_state_written_by_the_plan(self):
        from scripts.feedback import check_consistency as checker

        api, initial = self.audit_cloud()
        old = initial.issues[0]
        current = dict(old, state="closed", state_reason="completed", updated_at="2026-12-23T02:51:00Z")
        complete = {**feedback(current), s.PUBLIC[0]: current["title"], s.GH_STATE: "已关闭（完成）"}
        incomplete = {**complete, s.NUM: None, s.GH_STATE: "打开"}
        api.issues.return_value = [current]
        api.feedback_records.return_value = [("recFixture", incomplete)]
        api.repair_link_metadata.return_value = complete
        api.project_items.return_value[current["html_url"]]["values"][p.STATUS] = "Done"
        api.progress_records.return_value = [("recDev", p.projection(current, api.pulls.return_value, "Done", {}))]
        plans = []
        p.reconcile(api, capture=plans.append)
        api.repair_link_metadata.assert_called_once_with("recFixture", incomplete, current, "itemA")
        cloud = Mock()
        cloud.mobe_issues.return_value = [current]
        cloud.board_items.return_value = {current["html_url"]: "itemA"}
        cloud.records.return_value = [("recFixture", complete)]
        states = {"recFixture": ("打开", old["html_url"], "2026-12-23T02:49:00Z")}
        legacy = ([old], states, initial.read_started_at)
        with redirect_stdout(io.StringIO()) as output:
            checker.audit(cloud, api, gate=True, legacy=legacy, planned=plans[0])
        self.assertNotIn("Deferred feedback changes: 10", output.getvalue())
        for value in ("打开", ""):
            cloud.records.return_value = [("recFixture", {**complete, s.GH_STATE: value})]
            with self.assertRaises(s.Failure) as caught:
                checker.audit(cloud, api, gate=True, legacy=legacy, planned=plans[0])
            self.assertEqual(caught.exception.public_code, s.FailureCode.FEEDBACK_CONSISTENCY_REGRESSION)

    def test_downgrade_defers_for_a_freshly_closed_issue(self):
        api = sample_cloud()
        one = api.issues.return_value[0]
        api.project_items.return_value[one["html_url"]]["values"][p.STATUS] = "Done"
        api.read_issue.side_effect = None
        api.read_issue.return_value = issue(10, "closed")
        with redirect_stdout(io.StringIO()) as output:
            p.reconcile(api)
        api.read_issue.assert_called_once_with(10)
        api.done_status_history.assert_not_called()
        self.assertFalse(any(field == p.STATUS for _, field, _ in api.write_project.call_args.args[0]))
        self.assertEqual(api.write_progress.call_args.args[1][0][p.DEV_STATUS], p.DEV["Done"])
        self.assertIn("Refreshed closed Issues: 10", output.getvalue())

    def test_only_automatic_done_to_in_progress_is_listed_as_correction(self):
        api = sample_cloud()
        one = api.issues.return_value[0]
        api.project_items.return_value[one["html_url"]]["values"][p.STATUS] = "Done"
        merged = pull(25, "Issue: #10", "closed", "2026-01-01T00:00:00Z")
        for refs, reason, target, expected in (
            ([merged], "automation-done", "In progress", True),
            ([merged], "reopened-after-human-done", "In progress", False),
            ([], "automation-done", "Todo", False),
        ):
            with self.subTest(reason=reason, target=target):
                api.pulls.return_value = refs
                api.done_status_history.return_value = {"itemA": reason}
                with redirect_stdout(io.StringIO()) as output:
                    p.issue_change(api, 10, check=True)
                self.assertIn(f'"Done -> {target}": [10]', output.getvalue())
                self.assertIn(f'Automated Done corrections: {{"count": {int(expected)}, "issues": '
                              f'{[10] if expected else []}}}', output.getvalue())
                self.assertEqual('"regressions": {}' in output.getvalue(), expected)

    def test_done_history_holds_only_the_planned_project_downgrade(self):
        api = sample_cloud()
        one = api.issues.return_value[0]
        api.project_items.return_value[one["html_url"]]["values"][p.STATUS] = "Done"
        api.pulls.return_value = []
        for reason in ("human-done", "status-history-unavailable", "status-actor-unknown",
                       "automation-done", "reopened-after-human-done"):
            with self.subTest(reason=reason):
                api.reset_mock()
                api.done_status_history.return_value = {"itemA": reason}
                with redirect_stdout(io.StringIO()) as output:
                    p.issue_change(api, 10)
                api.done_status_history.assert_called_once_with(["itemA"])
                if reason not in p.CLEARABLE_DONE:
                    api.write_project.assert_not_called()
                    self.assertIn(f'Preserved open Done: {{"count": 1, "issues": {{"10": "{reason}"}}}}',
                                  output.getvalue())
                else:
                    self.assertEqual(api.write_project.call_args.args[0], [("itemA", p.STATUS, "Todo")])
                self.assertEqual(api.write_progress.call_args.args[1][0][p.DEV_STATUS], p.DEV["Todo"])
                api.close_issue.assert_not_called()
                api.reopen_issue.assert_not_called()

    def test_readonly_audit_carries_done_deferral_and_reports_unrelated_drift(self):
        api = sample_cloud()
        held, other = issue(10), issue(11, "closed")
        api.issues.return_value = [held, other]
        api.feedback_records.return_value = []
        api.pulls.return_value = []
        api.recent_status_edits.return_value = set()
        api.project_items.return_value = {
            held["html_url"]: {"id": "itemA", "values": {p.STATUS: "Done"}},
            other["html_url"]: {"id": "itemB", "values": {p.STATUS: "Todo"}},
        }
        api.done_status_history.return_value = {"itemA": "human-done"}
        plans = []
        p.reconcile(api, check=True, capture=plans.append)
        findings = p.audit(api, plans[0], check=True)
        self.assertEqual(findings["9_dev_status_mismatches"], ["11"])
        api.done_status_history.assert_called_once_with(["itemA"])
        self.assert_no_write(api)

    def test_downgrade_read_failure_stops_before_phase3_writes(self):
        api = sample_cloud()
        one = api.issues.return_value[0]
        api.project_items.return_value[one["html_url"]]["values"][p.STATUS] = "Done"
        api.read_issue.side_effect = s.Failure(s.FailureCode.GITHUB_ISSUE_LIST_INVALID)
        with self.assertRaises(s.Failure):
            p.reconcile(api)
        self.assert_no_write(api)
        api.repair_link_metadata.assert_not_called()

    def test_graphql_open_pr_refresh_prevents_todo_downgrade(self):
        api = sample_cloud()
        one = api.issues.return_value[0]
        api.pulls.return_value = []
        api.open_pulls.return_value = [pull(25, "Issue: #10")]
        api.project_items.return_value[one["html_url"]]["values"][p.STATUS] = "In progress"
        output = io.StringIO()
        with redirect_stdout(output):
            p.reconcile(api)
        status_writes = [change for change in api.write_project.call_args.args[0] if change[1] == p.STATUS]
        self.assertNotIn(("itemA", p.STATUS, "Todo"), status_writes)
        _, created, _ = api.write_progress.call_args.args
        self.assertEqual(created[0][p.DEV_STATUS], p.DEV["In progress"])
        self.assertRegex(output.getvalue(), r"Open PR GraphQL refresh at .*25")

    def test_no_open_pr_in_either_source_still_allows_todo(self):
        api = sample_cloud()
        one = api.issues.return_value[0]
        api.pulls.return_value = []
        api.open_pulls.return_value = []
        api.project_items.return_value[one["html_url"]]["values"][p.STATUS] = "In progress"
        p.reconcile(api)
        self.assertIn(("itemA", p.STATUS, "Todo"), api.write_project.call_args.args[0])

    def test_pr_read_failure_stops_before_writes(self):
        for source in ("pulls", "open_pulls"):
            with self.subTest(source=source):
                api = sample_cloud()
                api.pulls.return_value = []
                getattr(api, source).side_effect = s.Failure(s.FailureCode.GITHUB_GRAPHQL_ERROR)
                with self.assertRaises(s.Failure):
                    p.reconcile(api)
                api.write_project.assert_not_called()
                api.write_progress.assert_not_called()
                api.set_assignees.assert_not_called()

    def test_dry_run_plans_without_writes_and_audit_reports_actual_drift(self):
        api = sample_cloud()
        outcome = phase3().reconcile(api, check=True)
        self.assertIsInstance(outcome, dict)
        findings = phase3().audit(api)
        self.assertTrue(findings["8_pm_field_mismatches"])
        self.assertTrue(findings["9_dev_status_mismatches"])
        self.assertTrue(findings["10_progress_missing"])
        self.assert_no_write(api)

    def test_unapproved_unlinked_payload_is_only_a_hint(self):
        api = sample_cloud()
        api.feedback_record.return_value = ("recPending", {s.KEY: "FB-new", s.STATUS: "需人工检查"})
        phase3().feishu_change(api, "recPending")
        api.feedback_record.assert_called_once_with("recPending")
        self.assert_no_write(api)

    def test_priority_dispatch_links_then_projects_the_new_issue(self):
        api = sample_cloud()
        rid = "recApproved"
        row = {s.KEY: "FB-approved", s.PUBLIC[0]: "The window does not open.", p.PRIORITY: ["P1"]}
        api.feedback_record.return_value = (rid, row)
        api.approval_author.return_value = "test-publisher"
        new_issue = issue(99)

        def submit(payload):
            return {**new_issue, **payload, "user": {"login": "test-publisher"}}

        def link(job, created):
            self.assertEqual(job.rid, rid)
            self.assertEqual(created["id"], new_issue["id"])
            api.issues.return_value.append(created)
            api.feedback_records.return_value.append((rid, {**feedback(created), **row}))
            api.project_items.return_value[created["html_url"]] = {"id": "itemNew", "values": {}}

        api.submit_publication.side_effect = submit
        api.link_publication.side_effect = link
        dry = p.feishu_change(api, rid, check=True)
        self.assertEqual(dry["priority_approval"]["approval.create"], 1)
        self.assert_no_write(api)
        held = p.feishu_change(api, rid)
        self.assertEqual(held["priority_approval"]["held_for_pm_review"], 1)
        self.assert_no_write(api)
        result = p.feishu_change(api, rid, allow_creates=True)
        self.assertEqual(result["changes"]["progress.creates"], 1)
        self.assertIn(("itemNew", p.PRIORITY, "P1"), api.write_project.call_args.args[0])
        self.assertEqual(api.write_progress.call_args.args[1][0][p.NUMBER], 99)
        api.feedback_record.return_value = api.feedback_records.return_value[-1]
        p.feishu_change(api, rid)
        api.submit_publication.assert_called_once()

    def test_reviewed_links_accept_multiple_rows_with_different_priority(self):
        api = sample_cloud()
        issue_fields = api.feedback_records.return_value[0][1]
        same_pm = {field: issue_fields[field] for field in (*p.PM, p.OWNER)}
        rows = [(rid, {**same_pm, s.KEY: s.generated_feedback_key(rid), s.PUBLIC[0]: f"Fixture {rid}",
                       s.STATUS: "需人工检查", s.ERROR: s.REVIEW}) for rid in ("recA", "recB")]
        api.feedback_records.return_value += rows
        rows[1][1][p.PRIORITY] = ["P1"]
        result = p.reviewed_decisions(api, {"recA": 10, "recB": 10}, check=True)
        self.assertEqual(result["multi_row_conflicts"], [])
        self.assertEqual(result["changes"]["project.优先级"], 1)
        api.link_reviewed_feedback.assert_not_called()
        self.assert_no_write(api)

    def test_feishu_link_repairs_missing_metadata_without_overwriting_conflicts(self):
        api = sample_cloud()
        rid, row = api.feedback_records.return_value[0]
        incomplete = {**row, s.NUM: None, s.ITEM: None}
        competing = {**row, s.NUM: 999, s.ITEM: None}
        api.feedback_record.return_value = (rid, incomplete)
        api.feedback_records.return_value = [(rid, incomplete), ("recConflict", competing)]
        api.repair_link_metadata.return_value = row
        result = p.feishu_change(api, rid)
        api.repair_link_metadata.assert_called_once_with(rid, incomplete, api.issues.return_value[0], "itemA")
        self.assertEqual(result["changes"]["feedback.link_repairs"], 1)
        self.assertIn(("itemA", p.PRIORITY, "P2"), api.write_project.call_args.args[0])

    def test_board_and_pm_diff_use_fresh_record_and_ignore_other_priority_values(self):
        api = sample_cloud()
        rid, stale = api.feedback_records.return_value[0]
        api.feedback_record.return_value = (rid, {**stale, "优先级": ["stray option"]})
        item = api.project_items.return_value[stale[s.URL]]
        item["values"]["优先级"] = "P2"
        phase3().feishu_change(api, rid)
        api.feedback_record.assert_called_once_with(rid)
        values = list(api.write_project.call_args.args[0])
        self.assertNotIn("优先级", [name for _, name, _ in values])
        api.set_assignees.assert_not_called()

    def test_fully_mapped_owner_replaces_assignees_but_empty_or_partial_never_clears(self):
        for owners, expected in (([{"id": "ou_mapped"}], ["test-dev"]),
                                 ([{"id": "ou_mapped"}, {"id": "ou_unmapped"}], None),
                                 ([], None), (None, None)):
            with self.subTest(owners=owners):
                api = sample_cloud()
                _, row = api.feedback_records.return_value[0]
                row["负责人"] = owners
                phase3().reconcile(api)
                if expected is None:
                    api.set_assignees.assert_not_called()
                else:
                    self.assertEqual(api.set_assignees.call_args.args, (10, expected))

    def test_malformed_people_cell_is_not_treated_as_a_request_to_clear(self):
        api = sample_cloud()
        _, row = api.feedback_records.return_value[0]
        row["负责人"] = [{"name": "display name without a stable identity"}]
        with self.assertRaisesRegex(s.Failure, "without stable IDs"):
            phase3().reconcile(api)
        self.assert_no_write(api)

    def test_closed_issue_with_design_merge_preserves_done_in_both_destinations(self):
        api = sample_cloud()
        one = issue(10, "closed")
        api.issues.return_value = [one]
        api.project_items.return_value[one["html_url"]]["values"][p.STATUS] = "Done"
        design = dict(pull(25, "Issue: #10", "closed", "2026-01-01"), title="design: streaming")
        api.pulls.return_value = [design]
        api.progress_records.return_value = [("recDev", p.projection(one, [design], "Done", {}))]
        api.read_issue.return_value = True
        p.pr_change(api, 25)
        api.read_issue.assert_not_called()
        api.write_project.assert_not_called()
        api.write_progress.assert_not_called()
        api.close_issue.assert_not_called()
        api.reopen_issue.assert_not_called()

    def test_human_override_blocks_done_without_counting_drift(self):
        from scripts.feedback import check_consistency as checker
        api = sample_cloud()
        api.issues.return_value[0].update(state="closed", state_reason="completed")
        api.recent_status_edits.return_value = {'itemA'}
        p.pr_change(api, 25)
        api.write_project.assert_not_called()
        findings = p.audit(api)
        self.assertEqual(findings['9_human_override'], ['10'])
        self.assertEqual(findings['9_dev_status_mismatches'], [])
        self.assertEqual(checker.regressions({'counts': {'9_human_override': 1}}, {}), [])
        api.recent_status_edits.return_value = set()
        p.pr_change(api, 25)
        self.assertEqual(api.write_project.call_args.args[0], [('itemA', 'Status', 'Done')])

    def test_explicit_holds_never_write_status_even_after_24h_or_on_todo(self):
        for number in (611, 1250, 1254):
            api = sample_cloud()
            one = issue(number)
            api.issues.return_value = [one]
            api.project_items.return_value = {one['html_url']: {'id': 'itemA', 'values': {'Status': 'In progress'}}}
            api.pulls.return_value = []
            api.recent_status_edits.return_value = set()
            p.issue_change(api, number)
            api.write_project.assert_not_called()
            self.assertEqual(p.audit(api)['9_human_override'], [str(number)])

    def test_pr_edit_with_no_remaining_association_resets_previous_issue(self):
        api = sample_cloud()
        api.pulls.return_value = [pull(25, "edited body with no Issue line")]
        item = api.project_items.return_value[api.issues.return_value[0]["html_url"]]
        item["values"]["Status"] = "In progress"
        phase3().pr_change(api, 25)
        self.assertEqual(list(api.write_project.call_args.args[0]), [("itemA", "Status", "Todo")])
        api.set_assignees.assert_not_called()

    def test_multi_row_resolution_uses_highest_priority_and_leaves_only_conflicts_alone(self):
        api = sample_cloud()
        _, first = api.feedback_records.return_value[0]
        api.feedback_records.return_value += [
            ("recConflict", {**first, p.PRIORITY: ["P0"], p.TRIAGE: ["待解决"],
                             p.OWNER: [{"id": "ou_mapped"}]}),
            ("recNoPriority", {**first, p.PRIORITY: None}),
        ]
        result = p.reconcile(api)
        self.assertEqual(result["multi_row_conflicts"], ["10:处理状态", "10:负责人"])
        self.assertEqual(api.write_project.call_args.args[0],
                         [("itemA", "Status", "In progress"), ("itemA", p.PRIORITY, "P0"),
                          ("itemA", p.VERSION, "v1.2")])
        api.set_assignees.assert_not_called()
        projected = api.write_progress.call_args.args[1][0]
        self.assertEqual(projected[p.PRIORITY], "P0")
        self.assertNotIn(p.TRIAGE, projected)
        self.assertNotIn(p.OWNER, projected)

    def test_registered_duplicate_rows_are_pending_not_violations(self):
        api = sample_cloud()
        rid, first = api.feedback_records.return_value[0]
        one = api.issues.return_value[0]
        one["number"], one["id"], one["html_url"] = 916, 10916, s.DEST + "916"
        first.update({s.NUM: 10916, s.URL: s.DEST + "916", s.KEY: "GH-916"})
        api.feedback_records.return_value += [("recConflict", {**first, "优先级": ["P0"]})]
        api.project_items.return_value[one["html_url"]] = api.project_items.return_value.pop(
            s.DEST + "10")
        api.feedback_record.return_value = (rid, first)
        api.pulls.return_value = [pull(25, "Issue: #916")]
        findings = phase3().audit(api)
        self.assertEqual(findings["8_pm_known_pending"], ["916"])
        self.assertEqual(findings[p.PM_MULTI_ROW_CONFLICTS], [])
        self.assertFalse(any(x.startswith("916:") for x in findings["8_pm_field_mismatches"]))
        self.assertIn("916", findings["9_dev_status_mismatches"])
        api.reset_mock()
        phase3().feishu_change(api, rid)
        api.write_project.assert_not_called()
        api.set_assignees.assert_not_called()
        created = api.write_progress.call_args.args[1][0]
        self.assertFalse(set(created) & set(p.PM))

    def test_audit_checks_resolved_priority_and_reports_version_conflict_as_info(self):
        api = sample_cloud()
        _, first = api.feedback_records.return_value[0]
        api.feedback_records.return_value += [("recConflict", {**first, p.PRIORITY: ["P0"], p.VERSION: "v2.0"})]
        findings = p.audit(api)
        self.assertEqual(findings[p.PM_MULTI_ROW_CONFLICTS], ["10:解决版本"])
        self.assertIn("10:优先级", findings["8_pm_field_mismatches"])
        self.assertNotIn("10:解决版本", findings["8_pm_field_mismatches"])

    def test_reconcile_is_a_noop_on_two_consecutive_matching_snapshots(self):
        api = sample_cloud()
        old = deepcopy(api.issues.return_value)
        old[0]["assignees"] = [{"login": "test-dev"}]
        api.issues.return_value = old
        api.project_items.return_value[old[0]["html_url"]]["values"] = {
            "Status": "In progress", "优先级": "P2", "处理状态": "解决中", "解决版本": "v1.2"}
        phase3().reconcile(api)
        creates = api.write_progress.call_args.args[1]
        self.assertEqual(len(creates), 1)
        api.progress_records.return_value = [("recProgress", creates[0])]
        api.reset_mock()
        for _ in range(2):
            phase3().reconcile(api)
        api.write_project.assert_not_called()
        api.set_assignees.assert_not_called()
        api.write_progress.assert_not_called()
