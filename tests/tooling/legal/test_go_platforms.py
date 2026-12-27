"""The Go sidecar links different modules per platform; notices cover all of them.

The repository gate reads ``go-platforms.json`` offline.  The generator tests
replace ``go`` and ``go-licenses`` with a fake runner, so they need neither Go
nor a network.
"""

from __future__ import annotations

import json
from pathlib import Path
import random

import pytest

from tests.tooling.legal.notice_fixtures import make_repo, write
import check_third_party_notices as repository_gate
import third_party_collectors as collectors
import third_party_notices as notices

RECORD = "packaging/legal/go-platforms.json"
COBRA = "github.com/spf13/cobra@v1.8.0"
MAIN = "example.test/sidecar"
MODULES = {
    "darwin": ("example.test/common", "example.test/darwinonly"),
    "linux": ("example.test/common", "example.test/linuxonly"),
    "windows": ("example.test/common", "example.test/windowsonly"),
}


def edit_record(repo: Path, change) -> None:
    """Change the record and re-hash it, as a wrong generation would."""

    path = repo / RECORD
    data = json.loads(path.read_text())
    change(data["platforms"])
    path.write_text(json.dumps(data))
    manifest_path = repo / "packaging/legal/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["inputs"][RECORD] = notices.sha256(path)
    manifest_path.write_text(json.dumps(manifest))


def test_the_record_lists_every_platform(repo: Path) -> None:
    record = json.loads((repo / RECORD).read_text())["platforms"]
    assert record == {platform: [COBRA] for platform in notices.GO_PLATFORMS}


@pytest.mark.parametrize("platform", ["darwin", "linux", "windows"])
def test_a_module_missing_on_one_platform_names_both(repo: Path, platform: str) -> None:
    edit_record(repo, lambda record: record[platform].append("example.test/extra@v1.0.0"))
    assert notices.check_repo(repo) == [
        f"{platform}: Go module example.test/extra v1.0.0 has no notice entry"
    ]


def test_a_missing_record_is_red(repo: Path) -> None:
    (repo / RECORD).unlink()
    [error] = notices.check_go_platforms(repo, [])
    assert error.startswith(f"{RECORD}: unreadable platform record")


def test_a_record_of_another_schema_is_red(repo: Path) -> None:
    path = repo / RECORD
    path.write_text(path.read_text().replace("mobe.go-platforms/v1", "mobe.go-platforms/v0"))
    assert any("expected schema" in error for error in notices.check_repo(repo))


def test_an_unknown_platform_is_red(repo: Path) -> None:
    edit_record(repo, lambda record: record.__setitem__("plan9", [COBRA]))
    assert notices.check_repo(repo) == [f"{RECORD}: unknown platform plan9"]


def test_an_unreadable_record_is_red(repo: Path) -> None:
    (repo / RECORD).write_text("not json")
    assert any("unreadable platform record" in error for error in notices.check_repo(repo))


def test_a_hand_edited_record_is_red(repo: Path) -> None:
    path = repo / RECORD
    path.write_text(path.read_text() + "\n")
    assert notices.check_repo(repo) == [
        f"{RECORD}: changed without regeneration; rerun scripts/ci/third_party_notices.py"
    ]


@pytest.mark.parametrize("changed", [notices.GO_MOD, notices.GO_SUM])
def test_a_record_made_from_other_module_files_is_red(repo: Path, changed: str) -> None:
    path = repo / changed
    previous = path.read_text() if path.is_file() else ""
    write(repo, changed, previous + "// other\n")
    assert any("made from another go.mod or go.sum" in error for error in notices.check_repo(repo))


def test_another_version_on_a_platform_is_red_both_ways(repo: Path) -> None:
    edit_record(repo, lambda record: [modules.__setitem__(0, "github.com/spf13/cobra@v1.9.0") for modules in record.values()])
    errors = notices.check_repo(repo)
    assert "linux: Go module github.com/spf13/cobra v1.9.0 has no notice entry" in errors
    assert f"{RECORD}: github.com/spf13/cobra v1.8.0 has a notice entry but no platform" in errors


@pytest.mark.parametrize("change", [lambda record: record.pop("linux"), lambda record: record["linux"].clear()])
def test_an_absent_or_empty_platform_is_red(repo: Path, change) -> None:
    edit_record(repo, change)
    assert any("linux has no recorded Go modules" in error for error in notices.check_repo(repo))


def test_a_component_without_a_platform_is_red(repo: Path) -> None:
    def forget(record: dict) -> None:
        for modules in record.values():
            modules[:] = ["example.test/other@v1.0.0"]

    edit_record(repo, forget)
    assert any("github.com/spf13/cobra v1.8.0 has a notice entry but no platform" in e for e in notices.check_repo(repo))


class FakeTools:
    """Answers the three tool calls from the GOOS the caller asked for."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        self.listed: list[tuple[str, str, str]] = []

    def shuffled(self, values) -> list:
        values = list(values)
        self.random.shuffle(values)
        return values

    def __call__(self, arguments, cwd, env=None) -> str:
        assert env is not None
        if arguments[:2] == ["go", "env"]:
            return "/fake/goroot\n"
        target = (env["GOOS"], env["GOARCH"], env["CGO_ENABLED"])
        assert env["GOFLAGS"] == "-mod=readonly"
        assert env["GOWORK"] == "off"
        assert env["GOENV"] == "off"
        assert (env["GOEXPERIMENT"], env["GOAMD64"], env["GOARM64"]) == ("", "v1", "v8.0")
        modules = list(MODULES[target[0]])
        if target[0] == "darwin" and target[2] == "1":
            modules.append("example.test/cgoonly")
        if arguments[:2] == ["go", "list"]:
            self.listed.append(target)
            packages = [{"ImportPath": "fmt"}, {"ImportPath": MAIN, "Module": {"Path": MAIN, "Main": True}}]
            packages += [{"ImportPath": f"{m}/pkg", "Module": {"Path": m, "Version": "v1.0.0"}} for m in modules]
            return "\n".join(json.dumps(package) for package in self.shuffled(packages))
        if arguments[1] == "save":
            save_dir = Path(arguments[arguments.index("--save_path") + 1])
            for module in modules:
                write(save_dir, f"{module}/pkg/LICENSE", f"{module} text\n")
            return ""
        assert arguments[1] == "report"
        return "\n".join(f"{m}/pkg,https://example.test,MIT" for m in self.shuffled(modules))


def generate(tmp_path: Path, monkeypatch, seed: int, ambient: dict[str, str]) -> tuple[list[dict], FakeTools]:
    root = tmp_path / f"repo{seed}"
    make_repo(root)
    write(root, "sidecar/mobe-tailcat/go.mod", f"module {MAIN}\n")
    for name, value in ambient.items():
        monkeypatch.setenv(name, value)
    tools = FakeTools(seed)
    monkeypatch.setattr(collectors, "run", tools)
    return collectors.collect_go(root, tmp_path / f"work{seed}"), tools


def test_the_generator_merges_all_platforms_on_any_host(tmp_path: Path, monkeypatch) -> None:
    first, tools = generate(tmp_path, monkeypatch, 1, {"GOOS": "linux", "CGO_ENABLED": "0"})
    second, _ = generate(
        tmp_path, monkeypatch, 2,
        {"GOOS": "plan9", "GOARCH": "386", "CGO_ENABLED": "1", "GOFLAGS": "-tags=x", "GOEXPERIMENT": "y",
         "GOENV": "/somewhere", "GOAMD64": "v3", "GOARM64": "v9.0"},
    )
    assert first == second
    assert tools.listed == list(collectors.GO_TARGETS)
    assert {c["name"].removeprefix("example.test/"): c["_platforms"] for c in first} == {
        "common": ["darwin", "linux", "windows"],
        "cgoonly": ["darwin"],
        "darwinonly": ["darwin"],
        "linuxonly": ["linux"],
        "windowsonly": ["windows"],
    }


def test_a_linked_module_without_a_text_stops_the_generator(tmp_path: Path, monkeypatch) -> None:
    class NoReport(FakeTools):
        def __call__(self, arguments, cwd, env=None) -> str:
            output = super().__call__(arguments, cwd, env)
            return "" if arguments[1] in ("report",) else output

    root = tmp_path / "repo"
    make_repo(root)
    write(root, "sidecar/mobe-tailcat/go.mod", f"module {MAIN}\n")
    monkeypatch.setattr(collectors, "run", NoReport(3))
    with pytest.raises(RuntimeError, match="saved no license documents"):
        collectors.collect_go(root, tmp_path / "work")


def test_the_published_targets_match_the_wheel_targets() -> None:
    import runpy

    wheel = runpy.run_path(str(Path(__file__).resolve().parents[3] / "src/mobe/cli/packaging/tailcat_wheel.py"))
    published = {f"{goos}/{goarch}" for goos, goarch, _ in collectors.PUBLISHED_GO_TARGETS}
    assert published == set(wheel["PLATFORM_TAGS"])


def replaced(monkeypatch, replacement: dict) -> dict:
    module = {"Path": "example.test/mod", "Version": "v1.0.0", "Replace": replacement}
    monkeypatch.setattr(collectors, "run", lambda *a, **k: json.dumps({"Module": module}))
    return collectors.list_go_modules(Path("."), collectors.GO_TARGETS[0])


def test_a_replacement_by_another_version_is_listed_at_it(monkeypatch) -> None:
    modules = replaced(monkeypatch, {"Path": "example.test/mod", "Version": "v1.2.0"})
    assert modules["example.test/mod"]["Version"] == "v1.2.0"


@pytest.mark.parametrize(("replacement", "message"), [
    ({"Path": "../local"}, "has no version"),
    ({"Path": "example.test/mod"}, "has no version"),
    ({"Path": "example.test/fork", "Version": "v1.2.0"}, "another module path is not supported"),
])
def test_other_replacements_stop(monkeypatch, replacement: dict, message: str) -> None:
    with pytest.raises(RuntimeError, match=message):
        replaced(monkeypatch, replacement)


@pytest.mark.parametrize("outer_has_license", [False, True])
def test_a_module_never_takes_a_nested_modules_texts(tmp_path: Path, monkeypatch, outer_has_license: bool) -> None:
    outer, inner = "example.test/outer", "example.test/outer/inner"

    def tools(arguments, cwd, env=None) -> str:
        if arguments[:2] == ["go", "env"]:
            return "/fake/goroot"
        if arguments[:2] == ["go", "list"]:
            return "".join(json.dumps({"Module": {"Path": m, "Version": "v1.0.0"}}) for m in (outer, inner))
        if arguments[1] == "save":
            save_dir = Path(arguments[arguments.index("--save_path") + 1])
            write(save_dir, f"{inner}/LICENSE", "inner text\n")
            if outer_has_license:
                write(save_dir, f"{outer}/LICENSE", "outer text\n")
            return ""
        return f"{outer},u,MIT\n{inner},u,MIT"

    root = tmp_path / "repo"
    write(root, "sidecar/mobe-tailcat/go.mod", f"module {MAIN}\n")
    monkeypatch.setattr(collectors, "run", tools)
    if not outer_has_license:
        with pytest.raises(RuntimeError, match=f"{outer}: go-licenses saved no license documents"):
            collectors.collect_go(root, tmp_path / "work")
        return
    built = {c["name"]: list(c["_texts"].values()) for c in collectors.collect_go(root, tmp_path / "work")}
    assert built == {outer: [b"outer text\n"], inner: [b"inner text\n"]}


@pytest.mark.parametrize("platform", ["darwin", "linux", "windows"])
def test_listing_names_a_module_one_platform_newly_links(repo: Path, monkeypatch, platform: str) -> None:
    def listing(arguments, cwd, env=None) -> str:
        names = ["github.com/spf13/cobra"]
        if env["GOOS"] == platform:
            names.append("example.test/new")
        versions = {"github.com/spf13/cobra": "v1.8.0", "example.test/new": "v1.0.0"}
        return "".join(json.dumps({"Module": {"Path": n, "Version": versions[n]}}) for n in names)

    monkeypatch.setattr(collectors, "run", listing)
    assert repository_gate.check_go_listing(repo) == [
        f"{platform}: Go module example.test/new v1.0.0 has no notice entry"
    ]
    assert repository_gate.main(["--root", str(repo), "--go-modules"]) == 1
    assert repository_gate.main(["--root", str(repo)]) == 0
