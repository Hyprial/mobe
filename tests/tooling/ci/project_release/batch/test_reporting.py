"""Daily handoff keeps the tested package, script, and individual observations distinct."""

from copy import deepcopy
import json

import pytest

from scripts.ci.project_release import catalog, report
from tests.tooling.ci.project_release.devices.samples import metadata, receipts


def identity():
    return {
        **metadata(),
        "suite": "3181",
        "sha": "a" * 40,
        "batch": "b" * 64,
        "gate": 100,
        "track": "diagnostic",
        "installed": {"source": "a" * 40, "file": "m.whl", "sha256": "e" * 64},
        "parts": {},
    }


def result(status="PASS", **checks):
    return {
        "status": status,
        "checks": dict.fromkeys(catalog.DEFAULT_CHECKS, "PASS") | checks,
    }


def test_script_pass_cannot_supply_missing_native_or_phone_evidence(tmp_path):
    info = identity()
    path = "gui/tests/acceptance/product/reopen.mjs"
    case = catalog.Case(3175, "F01.03", "重开客户端", path, catalog.DEFAULT_CHECKS)
    data = report.evaluate([case], {case.code: result()}, info, True)
    original = deepcopy(data)
    summary = tmp_path / "summary"
    report.write(data, tmp_path, summary)
    text = summary.read_text()
    assert text == (tmp_path / "summary.md").read_text()
    assert json.loads((tmp_path / "verdict.json").read_text()) == data == original
    assert data["e2e"] == "PASS" and data["verdict"] == "BLOCKED"
    assert (
        f"浏览器 · reopen.mjs](https://github.com/Hyprial/mobe/blob/{info['controller']}/{path})"
        in text
    )
    assert f"/blob/{info['sha']}/" not in text
    assert "通过 `action`、`outcome`、`recovery`" in text and "未细分步骤" in text
    sheet = report.daily(data, {"daily": []})
    for output in (text, sheet):
        assert f"测试提交 `{info['controller']}`" in output
        assert f"受测提交 `{info['sha']}`" in output
        assert "/runs/77/attempts/1" in output and "e" * 64 in output
        assert "实装 CLI" in output
        assert "DMG 缺记录" in output and "后台包集 缺记录" in output
        assert "iOS 缺记录" in output
        assert "#3139" in output and "#3114" in output
    assert "首次失败" in sheet and "复验" in sheet and "- [x]" not in sheet


def test_native_packages_are_listed_but_not_inferred_to_have_run():
    info = identity()
    info["parts"] = {
        "clients": {"run": "45/1", "files": {"same.dmg": "f" * 64}, "artifact": 7},
        "wheels": {"run": "46/2", "files": {"other.whl": "d" * 64}, "artifact": 8},
        "ios": {"run": "47/1", "marketing_version": "0.5.7", "build": "8.1"},
    }
    text = report.markdown(report.evaluate([], {}, info, False))
    assert "DMG 有记录" in text and "后台包集 有记录" in text and "iOS 有记录" in text
    assert "`same.dmg` · `" + "f" * 64 in text and "/runs/45/artifacts/7" in text
    assert "`other.whl` · `" + "d" * 64 in text and "/runs/46/artifacts/8" in text
    assert "TestFlight 0.5.7 (8.1)" in text
    assert "原生窗口" in text and "iPhone" in text
    del info["parts"]["clients"]["files"]["same.dmg"]
    assert "DMG 缺记录" in report.markdown(report.evaluate([], {}, info, False))


def test_show_actual_source_even_if_it_disagrees_with_target():
    info = identity()
    info["installed"]["source"] = "f" * 40
    data = report.evaluate([], {}, info, False)
    for text in (report.markdown(data), report.daily(data, {"daily": []})):
        assert f"受测提交 `{info['sha']}`" in text
        assert "实装来源与受测提交不符" in text
        assert info["installed"]["source"] in text


def test_distinguish_general_steps_from_named_checks_and_absent_receipts():
    script = "contract/e2e/product/identity.py"
    case = catalog.Case(
        3176, "F02.02", "登录", script, (*catalog.DEFAULT_CHECKS, "browser.welcome")
    )
    missing = catalog.Case(3176, "F02.06", "取消登录", None, catalog.DEFAULT_CHECKS)
    pending = catalog.Case(3176, "F06.01", "加入组织", script, catalog.DEFAULT_CHECKS)
    checks = result("FAIL", recovery="BLOCKED", **{"browser.welcome": "FAIL"})
    data = report.evaluate([case, missing, pending], {case.code: checks}, {}, False)
    text = report.markdown(data)
    assert "Python · identity.py" in text and "/blob/" not in text
    assert "失败 `browser.welcome`" in text and "受阻 `recovery`" in text
    assert "未登记" in text and "未跑" in text and "无断言回执" in text
    assert "未实装" in text and "未选定" in text


def test_local_failure_and_each_host_check_survive_without_copying_witnesses():
    info = identity()
    case = catalog.Case(
        3181,
        "F27.02",
        "未读",
        "gui/tests/acceptance/product/notice-chats.mjs",
        catalog.DEFAULT_CHECKS,
        pair_test="gui/tests/acceptance/product/paired-unread.mjs",
    )
    devices = receipts([case], info)
    b = devices["B"]["cases"][case.code]
    b["status"] = b["checks"]["recovery"] = "BLOCKED"
    single = {case.code: result("FAIL", outcome="FAIL")}
    data = report.evaluate([case], single, info, True, devices=devices)
    text = report.markdown(data)
    assert "| F27.02 | 失败 | 通过 | 受阻 | 受阻 |" in text
    assert "失败 `outcome`" in text and "paired-unread.mjs" in text
    assert "A 通过 `action`、`outcome`、`recovery`" in text
    assert "B 受阻 `recovery` · 通过 `action`、`outcome`" in text
    assert all(value not in text for value in [*b["witness"].values(), b["session"]])


@pytest.mark.parametrize("reason", ["timeout", "skipped or not run", None])
def test_host_failure_cannot_supply_a_missing_single_receipt(reason):
    info = identity()
    case = catalog.Case(
        3181,
        "F27.02",
        "未读",
        "gui/tests/acceptance/product/notice-chats.mjs",
        catalog.DEFAULT_CHECKS,
        pair_test="gui/tests/acceptance/product/paired-unread.mjs",
    )
    devices = receipts([case], info)
    b = devices["B"]["cases"][case.code]
    b["status"] = b["checks"]["outcome"] = "FAIL"
    single = {case.code: {"status": "BLOCKED", "reason": reason}} if reason else {}
    original = deepcopy(single)
    data = report.evaluate([case], single, info, True, devices=devices)
    row = data["cases"][case.code]
    assert row["status"] == "FAIL" and row["reason"] == "双机操作失败"
    assert row["single"] == ("BLOCKED" if reason else "NOT_RUN")
    assert data["e2e"] == data["verdict"] == "BLOCKED"
    lines = report.markdown(data).splitlines()
    pair, local = [line for line in lines if line.startswith("| F27.02 |")]
    header = next(line for line in lines if "| 单机断言回执 |" in line)
    column = [cell.strip() for cell in header.split("|")].index("单机断言回执")
    expected = "受阻" if reason else "未跑"
    assert f"| F27.02 | {expected} | 通过 | 失败 | 失败 | 双机操作失败 |" in pair
    assert "B 失败 `outcome`" in pair
    assert "| 未读 | 失败 |" in local
    assert "双机操作失败" not in local
    link = f" · 原始结果见同批 `results.json` 中的 `{case.code}`" if reason else ""
    assert local.split("|")[column].strip() == f"单机{expected} · 无断言回执{link}"
    assert ("`results.json`" in local) == bool(reason)
    assert single == original


def test_team_displays_desktop_and_incomplete_sections_separately():
    extras = {"section-2": "BLOCKED", "section-7": "BLOCKED"}
    case = catalog.Case(
        3114,
        "team",
        "三人普通协作",
        "contract/e2e/product/team.py",
        (*catalog.DEFAULT_CHECKS, *extras),
        "team",
    )
    data = report.evaluate(
        [case], {"team": result("BLOCKED", **extras)}, identity(), True
    )
    text = report.markdown(data)
    assert "通过 `action`、`outcome`、`recovery`" in text
    assert "受阻 `section-2`、`section-7`" in text
    assert "手机接续" in text and "三人协作 | 1 | 1 | 0 | 0 | 1" in text


def test_general_receipt_count_only_includes_passing_numbered_cases():
    path = "gui/tests/acceptance/product/sample.mjs"
    extra = (*catalog.DEFAULT_CHECKS, "browser.first-open")
    cases = [
        catalog.Case(3181, "F24.01", "发动态", path, catalog.DEFAULT_CHECKS),
        catalog.Case(3181, "F24.02", "引用消息", path, extra),
        catalog.Case(3181, "F24.03", "直发", path, catalog.DEFAULT_CHECKS),
        catalog.Case(3114, "team", "协作", path, catalog.DEFAULT_CHECKS, "team"),
    ]
    data = report.evaluate(
        cases,
        {
            "F24.01": result(),
            "F24.02": result(**{"browser.first-open": "PASS"}),
            "F24.03": result("FAIL", outcome="FAIL"),
            "team": result(),
        },
        identity(),
        True,
    )
    for text in (report.markdown(data), report.daily(data, {"daily": []})):
        assert "通过的 2 项中，1 项单机回执仅列通用断言" in text
        assert "同批通过 2 / 3" in text
