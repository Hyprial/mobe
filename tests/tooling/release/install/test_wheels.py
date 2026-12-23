from hashlib import sha256
import io
import json
import os
import runpy
import time
import zipfile

import pytest

from test_publish import CREDS, ROOT

TAGS = ["macosx_13_0_arm64", "macosx_13_0_x86_64",
        "manylinux_2_17_x86_64.manylinux2014_x86_64",
        "manylinux_2_17_aarch64.manylinux2014_aarch64", "win_amd64"]

FROZEN_WINDOWS_LINE = (
    "426dc22e34038f6384bc1033a99b9919af22a5ee09da260e3507b2c117ae2a0c  "
    "mobe-0.5.5.7-cp312-abi3-win_amd64.whl"
)
FROZEN_WINDOWS_DIGEST, FROZEN_WINDOWS_NAME = FROZEN_WINDOWS_LINE.split("  ")
FROZEN_FIXTURE_BODY = b"fixture-frozen-0.5.5.7-wheel"


@pytest.fixture
def wheels(monkeypatch, source_repo):
    monkeypatch.chdir(source_repo.path)
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(source_repo.path.parent / "git-home"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.syspath_prepend(str(ROOT / "scripts/ci"))
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    import r2_upload

    real_file_sha256 = r2_upload.public_file_sha256

    def fixture_file_sha256(url: str) -> str:
        digest = real_file_sha256(url)
        if url.endswith(f"/wheel/stable/{FROZEN_WINDOWS_NAME}") and digest == sha256(FROZEN_FIXTURE_BODY).hexdigest():
            return FROZEN_WINDOWS_DIGEST
        return digest

    monkeypatch.setattr(r2_upload, "public_file_sha256", fixture_file_sha256)
    loaded = runpy.run_path(str(ROOT / "scripts/ci/publish_wheels.py"))
    loaded["_real_public_file_sha256"] = real_file_sha256
    return loaded


def seed_frozen_stable_wheel(s3):
    s3.objects[f"wheel/stable/{FROZEN_WINDOWS_NAME}"] = FROZEN_FIXTURE_BODY

PUBLIC_REMOTE = "https://github.com/Hyprial/mobe.git"


def wheel_body(tag, remote, commit, version):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mobe/_gui/release.json", json.dumps({
            "sourceRemote": remote, "sourceCommit": commit, "packageVersion": version,
        }))
        archive.writestr("platform", tag)
    return buffer.getvalue()


def distribution(tmp_path, track, commit, base="0.0.1", abi="cp312-abi3", remote=PUBLIC_REMOTE):
    version = base if track == "stable" else f"{base}+g{commit[:7]}"
    lines = []
    names = []
    for tag in TAGS:
        name = f"mobe-{version}-{abi}-{tag}.whl"
        body = wheel_body(tag, remote, commit, version)
        (tmp_path / name).write_bytes(body)
        lines.append(f"{sha256(body).hexdigest()}  {name}\n")
        names.append(name)
    (tmp_path / "SHA256SUMS").write_text("".join(lines))
    return names


@pytest.mark.parametrize("track", ["stable", "internal", "nightly"])
def test_native_wheel_names_are_accepted_without_relabelling(wheels, tmp_path, source_repo, track):
    import r2_upload

    names = distribution(tmp_path, track, source_repo.old)
    manifest = (tmp_path / "SHA256SUMS").read_bytes()
    objects = wheels["wheel_objects"](tmp_path, track, source_repo.old)
    assert [obj.key for obj in objects] == [
        f"wheel/{track}/{name}" for name in names + ["SHA256SUMS.v2", "SHA256SUMS"]
    ]
    assert objects[-2].body == manifest
    assert objects[-1].body == r2_upload.legacy_wheel_manifest(manifest)
    assert objects[-1].body != manifest
    assert FROZEN_WINDOWS_LINE.encode("ascii") in objects[-1].body.splitlines()
    assert objects[-2].content_type == objects[-1].content_type == "text/plain; charset=utf-8"

@pytest.mark.parametrize("remote", ["ssh://git@git.internal.invalid/org/repo.git", ""])


def test_wheel_with_a_non_public_source_remote_is_never_published(wheels, tmp_path, s3, remote, source_repo):
    distribution(tmp_path, "stable", source_repo.old, remote=remote)
    with pytest.raises(RuntimeError, match="Refusing to publish"):
        wheels["publish"](tmp_path, "stable", CREDS, source_sha=source_repo.old, endpoint=s3.url, public_base=s3.url)
    assert s3.events == []

@pytest.mark.parametrize("problem", ["mixed-abi", "unsupported-abi", "unsafe-name"])


def test_native_manifest_rejects_abi_mismatch_before_network(wheels, tmp_path, problem, source_repo):
    distribution(tmp_path, "internal", source_repo.old)
    manifest = tmp_path / "SHA256SUMS"
    text = manifest.read_text()
    if problem == "mixed-abi":
        text = text.replace("cp312-abi3", "py3-none", 1)
    elif problem == "unsupported-abi":
        text = text.replace("cp312-abi3", "cp313-abi3")
    else:
        text = text.replace("  mobe-", "  ../mobe-", 1)
    manifest.write_text(text)
    with pytest.raises(RuntimeError):
        wheels["wheel_objects"](tmp_path, "internal", source_repo.old)

@pytest.mark.parametrize("track", ["stable", "nightly", "internal"])


def test_wheels_verified_before_sums_switch(wheels, tmp_path, s3, track, source_repo):
    import r2_upload

    if track == "stable":
        seed_frozen_stable_wheel(s3)
    names = distribution(tmp_path, track, source_repo.old)
    manifest = (tmp_path / "SHA256SUMS").read_bytes()
    wheels["publish"](tmp_path, track, CREDS, source_sha=source_repo.old, endpoint=s3.url, public_base=s3.url)
    prefix = f"wheel/{track}/"
    assert [key for method, key in s3.events if method == "PUT"] == [
        prefix + name for name in names + ["SHA256SUMS.v2", "SHA256SUMS"]]
    v2_switch = s3.events.index(("PUT", prefix + "SHA256SUMS.v2"))
    v1_switch = s3.events.index(("PUT", prefix + "SHA256SUMS"))
    for name in names:
        assert s3.events.index(("GET", prefix + name)) < v2_switch
    assert v2_switch < s3.events.index(("GET", prefix + "SHA256SUMS.v2")) < v1_switch
    assert ("GET", prefix + "SHA256SUMS") in s3.events[v1_switch:]
    assert s3.objects[prefix + "SHA256SUMS.v2"] == manifest
    assert s3.objects[prefix + "SHA256SUMS"] == r2_upload.legacy_wheel_manifest(manifest)
    assert s3.metadata[prefix + "SHA256SUMS.v2"] == ("max-age=60, must-revalidate", "text/plain; charset=utf-8")
    assert s3.metadata[prefix + "SHA256SUMS"] == ("max-age=60, must-revalidate", "text/plain; charset=utf-8")
    assert s3.events[0][0] == s3.events[-1][0] == "LIST"
    assert s3.objects["unrelated/old"] == b"keep"

@pytest.mark.parametrize("problem", ["incomplete", "hash", "duplicate", "missing", "wrong-platform", "wrong-track"])


def test_bad_wheel_set_never_touches_bucket(wheels, tmp_path, s3, problem, source_repo):
    names = distribution(tmp_path, "stable", source_repo.old)
    manifest = tmp_path / "SHA256SUMS"
    lines = manifest.read_text().splitlines(True)
    track = "stable"
    if problem == "incomplete":
        manifest.write_text("".join(lines[:-1]))
    elif problem == "hash":
        (tmp_path / names[0]).write_bytes(b"damaged")
    elif problem == "duplicate":
        manifest.write_text("".join(lines[:-1] + lines[:1]))
    elif problem == "missing":
        (tmp_path / names[0]).unlink()
    elif problem == "wrong-platform":
        manifest.write_text("".join(lines).replace("win_amd64", "win_arm64"))
    else:
        track = "stable/../internal"
    with pytest.raises(RuntimeError):
        wheels["publish"](tmp_path, track, CREDS, source_sha=source_repo.old, endpoint=s3.url, public_base=s3.url)
    assert s3.events == []

@pytest.mark.parametrize("failure", ["readback", "upload"])


def test_failed_wheel_never_switches_manifest(wheels, tmp_path, s3, failure, source_repo):
    names = distribution(tmp_path, "internal", source_repo.old)
    key = "wheel/internal/" + names[1]
    if failure == "readback":
        s3.bad_read = key
    else:
        s3.fail_put = key
    with pytest.raises(RuntimeError):
        wheels["publish"](tmp_path, "internal", CREDS, source_sha=source_repo.old, endpoint=s3.url, public_base=s3.url)
    assert ("PUT", "wheel/internal/SHA256SUMS.v2") not in s3.events
    assert ("PUT", "wheel/internal/SHA256SUMS") not in s3.events
    assert s3.events[-1][0] == "LIST"

@pytest.mark.parametrize("publishing,concurrent", [
    ("stable", "nightly"),
    ("nightly", "stable"),
])


def test_concurrent_other_track_write_does_not_fail(wheels, tmp_path, s3, source_repo, publishing, concurrent):
    """M-0038: 另一条 track 并发发布时，本 track 的守卫不得判红。

    现场（2026-10-30）: guard 用整桶快照 ⇒ 每条 track 都能看见对方的正常写入 ⇒ 双方都 raise，
    但 wheels 其实都已上传（run 40721/40722，task 98687/98688）。
    现在快照按 `wheel/<track>/` 由**服务端**过滤，守卫只看本 track 的作用域。
    """
    if publishing == "stable":
        seed_frozen_stable_wheel(s3)
    distribution(tmp_path, publishing, source_repo.old)
    other_key = f"wheel/{concurrent}/mobe-0.0.0-py3-none-any.whl"
    s3.outside_change = "added"                     # 假服务端在本次 PUT 之后写别的 key
    s3.concurrency_key = other_key                  # 具体写哪条 track 的前缀
    wheels["publish"](tmp_path, publishing, CREDS, source_sha=source_repo.old,
                      endpoint=s3.url, public_base=s3.url)
    assert other_key in s3.objects, "并发写入的对象不该被本 run 覆盖或删除"
    lists = [query for method, query in s3.events if method == "LIST"]
    wanted = (f"prefix=wheel/{publishing}/", f"prefix=wheel%2F{publishing}%2F")
    assert lists and all(any(w in q for w in wanted) for q in lists), \
        "守卫的 LIST 必须带本 track 的 prefix（服务端过滤，而不是本地丢弃）"


def _released_names(tmp_path):
    return [p.name for p in tmp_path.glob("*.whl")]


def test_in_scope_unexpected_change_still_fails(wheels, tmp_path, s3, source_repo):
    """守卫的目的不变: **本 track 前缀内**出现非预期变更 ⇒ 仍然红。

    e2e 核过一条: 两类违规原先共用同一句错误串，无法区分"被谁写的"与"为什么不在清单里"。
    现在分开: 越界 ⇒ `outside allowed scope`；作用域内但不在清单 ⇒ `inside scope but not intended`。
    """
    distribution(tmp_path, "nightly", source_repo.old)
    s3.outside_change = "added_same_track"
    with pytest.raises(RuntimeError, match="inside scope but not intended"):
        wheels["publish"](tmp_path, "nightly", CREDS, source_sha=source_repo.old,
                          endpoint=s3.url, public_base=s3.url)


def test_in_scope_deletion_fails_closed(wheels, tmp_path, s3, source_repo):
    """同前缀内的**删除**是有意 fail-closed（发布器不做 prune）。

    将来真要 prune，必须新增显式入口（`intended_deletes=…`），不能把守卫放松：
    否则"我删的旧 wheel"和"别人删的/丢的"会无法区分。
    """
    distribution(tmp_path, "nightly", source_repo.old)
    s3.outside_change = "removed_same_track"
    with pytest.raises(RuntimeError, match="inside scope but not intended"):
        wheels["publish"](tmp_path, "nightly", CREDS, source_sha=source_repo.old,
                          endpoint=s3.url, public_base=s3.url)


def test_publish_refuses_key_outside_scope_before_any_put(wheels, s3):
    """补偿钉: 前缀外写入不再由守卫告警，靠 `publish_objects` 的 **PUT 前** `allowed()` 校验拦住。

    这条是 e2e 要求的**变异反控**: 把 `publish_objects` 里的
    `if not objects or any(not allowed(obj.key) ...)` 改成恒真/删掉，本条必须红。
    """
    client = wheels["R2"](CREDS, endpoint=s3.url)
    obj = wheels["Object"]("wheel/other-track/x.whl", b"x", "text/plain")
    with pytest.raises(RuntimeError, match="Publication key outside allowed scope"):
        wheels["publish_objects"](client, [obj], lambda key: False)
    assert not [e for e in s3.events if e[0] == "PUT"], "拒绝必须发生在任何 PUT 之前"


def test_success_line_proves_scope_and_intended(wheels, tmp_path, s3, source_repo, capsys):
    """成功行必须一行同时证两件事（e2e 加码）:

    ① guard 跑完且 intended 判定通过
    ② 快照真的按 prefix 走了**服务端过滤**

    判据: `Bucket guard verified: prefix=wheel/<track>/ N changed keys, all within allowed scope and intended`
    `prefix=` 的取值来自 client 在**发送点**的记录（`list_prefixes_used`），不是形参回显 ——
    所以这一行不能被"传过一遍参数"伪造。
    """
    seed_frozen_stable_wheel(s3)
    distribution(tmp_path, "stable", source_repo.old)
    wheels["publish"](tmp_path, "stable", CREDS, source_sha=source_repo.old,
                      endpoint=s3.url, public_base=s3.url)
    out = capsys.readouterr().out
    # 逐次可见: 两次快照都必须带 prefix，否则"生效"这句话就分不出 1/2（e2e 指出的缝合点）
    assert "Bucket guard verified: prefix=wheel/stable/ snapshots=prefix,prefix " in out, out
    assert "changed keys, all within allowed scope and intended" in out


def test_one_snapshot_without_prefix_is_a_hard_failure(wheels, tmp_path, s3, source_repo, monkeypatch):
    """只有一次快照带了 prefix ⇒ 必须红，而不是显示成"生效"。

    这是 e2e 指出的缝合点: 原实现用 set 跨两次快照累加 ⇒ 一次带、一次不带也显示 prefix=…。
    现在逐次记录 + 逐次核对。
    """
    seed_frozen_stable_wheel(s3)
    distribution(tmp_path, "stable", source_repo.old)
    real_snapshot = wheels["R2"].snapshot
    calls = {"n": 0}

    def snapshot_without_prefix_on_second(self, prefix=None):
        calls["n"] += 1
        return real_snapshot(self, prefix if calls["n"] == 1 else None)

    monkeypatch.setattr(wheels["R2"], "snapshot", snapshot_without_prefix_on_second)
    with pytest.raises(RuntimeError, match="did not use the server-side prefix filter"):
        wheels["publish"](tmp_path, "stable", CREDS, source_sha=source_repo.old,
                          endpoint=s3.url, public_base=s3.url)

def test_repeat_publication_preserves_existing_wheel_bytes(wheels, tmp_path, s3, source_repo):
    names = distribution(tmp_path, "stable", source_repo.old)
    first = f"wheel/stable/{names[0]}"
    s3.objects[first] = b"previous immutable build"
    with pytest.raises(RuntimeError, match="read-back mismatch"):
        wheels["publish"](tmp_path, "stable", CREDS, source_sha=source_repo.old,
                          endpoint=s3.url, public_base=s3.url)
    assert s3.objects[first] == b"previous immutable build"
    assert not any(method == "PUT" for method, _key in s3.events)


def test_stop_between_v2_and_legacy_manifest_repairs_on_rerun(wheels, tmp_path, s3, source_repo, monkeypatch):
    import r2_upload

    names = distribution(tmp_path, "internal", source_repo.old)
    prefix = "wheel/internal/"
    monkeypatch.setattr(r2_upload.time, "sleep", lambda _seconds: None)
    s3.fail_put = prefix + "SHA256SUMS"
    with pytest.raises(RuntimeError):
        wheels["publish"](tmp_path, "internal", CREDS, source_sha=source_repo.old,
                          endpoint=s3.url, public_base=s3.url)
    assert prefix + "SHA256SUMS.v2" in s3.objects
    assert prefix + "SHA256SUMS" not in s3.objects
    s3.fail_put = None
    s3.events.clear()
    wheels["publish"](tmp_path, "internal", CREDS, source_sha=source_repo.old,
                      endpoint=s3.url, public_base=s3.url)
    assert [key for method, key in s3.events if method == "PUT"] == [
        prefix + "SHA256SUMS.v2",
        prefix + "SHA256SUMS",
    ]
    for name in names:
        assert ("GET", prefix + name) in s3.events
    manifest = (tmp_path / "SHA256SUMS").read_bytes()
    assert s3.objects[prefix + "SHA256SUMS.v2"] == manifest
    assert s3.objects[prefix + "SHA256SUMS"] == r2_upload.legacy_wheel_manifest(manifest)


def test_stable_legacy_list_never_exposes_new_windows_version_including_stop_and_rerun(
    wheels, tmp_path, s3, source_repo, monkeypatch
):
    import r2_upload

    seed_frozen_stable_wheel(s3)
    distribution(tmp_path, "stable", source_repo.old, base="0.5.6.3")
    prefix = "wheel/stable/"
    seen_legacy_writes: list[bytes] = []
    real_put = r2_upload.R2.put

    def record_put(self, obj, *args, **kwargs):
        if obj.key == prefix + "SHA256SUMS":
            seen_legacy_writes.append(obj.body)
        return real_put(self, obj, *args, **kwargs)

    monkeypatch.setattr(r2_upload.R2, "put", record_put)
    s3.fail_put = prefix + "SHA256SUMS"
    with pytest.raises(RuntimeError):
        wheels["publish"](tmp_path, "stable", CREDS, source_sha=source_repo.old,
                          endpoint=s3.url, public_base=s3.url)
    assert prefix + "SHA256SUMS.v2" in s3.objects
    assert b"mobe-0.5.6.3-cp312-abi3-win_amd64.whl" in s3.objects[prefix + "SHA256SUMS.v2"]
    assert prefix + "SHA256SUMS" not in s3.objects
    s3.fail_put = None
    wheels["publish"](tmp_path, "stable", CREDS, source_sha=source_repo.old,
                      endpoint=s3.url, public_base=s3.url)
    assert seen_legacy_writes
    for written in seen_legacy_writes:
        assert b"mobe-0.5.6.3-cp312-abi3-win_amd64.whl" not in written
        assert FROZEN_WINDOWS_LINE.encode("ascii") in written.splitlines()
    assert s3.objects[prefix + "SHA256SUMS"] == r2_upload.legacy_wheel_manifest((tmp_path / "SHA256SUMS").read_bytes())


@pytest.mark.parametrize("state", ["missing", "corrupt", "valid"])
def test_stable_publish_requires_frozen_wheel_public_with_exact_digest(
    wheels, tmp_path, s3, source_repo, monkeypatch, state
):
    import r2_upload

    wheel_bytes = b"real-frozen-wheel-payload"
    real_line = f"{sha256(wheel_bytes).hexdigest()}  {FROZEN_WINDOWS_NAME}"
    monkeypatch.setattr(r2_upload, "FROZEN_WINDOWS_WHEEL_LINE", real_line)
    monkeypatch.setattr(r2_upload, "public_file_sha256", wheels["_real_public_file_sha256"])
    if state == "valid":
        s3.objects[f"wheel/stable/{FROZEN_WINDOWS_NAME}"] = wheel_bytes
    elif state == "corrupt":
        s3.objects[f"wheel/stable/{FROZEN_WINDOWS_NAME}"] = b"tampered-bytes"
    distribution(tmp_path, "stable", source_repo.old, base="0.5.6.3")
    if state == "valid":
        wheels["publish"](tmp_path, "stable", CREDS, source_sha=source_repo.old,
                          endpoint=s3.url, public_base=s3.url)
        assert real_line.encode("ascii") in s3.objects["wheel/stable/SHA256SUMS"].splitlines()
    else:
        with pytest.raises(RuntimeError, match="frozen|0.5.5.7"):
            wheels["publish"](tmp_path, "stable", CREDS, source_sha=source_repo.old,
                              endpoint=s3.url, public_base=s3.url)
        assert ("PUT", "wheel/stable/SHA256SUMS.v2") not in s3.events
        assert ("PUT", "wheel/stable/SHA256SUMS") not in s3.events


@pytest.mark.parametrize("track", ["internal", "nightly"])
def test_internal_and_nightly_freeze_legacy_without_requiring_0_5_5_7_wheel(wheels, tmp_path, s3, source_repo, track):
    distribution(tmp_path, track, source_repo.old, base="0.5.6.3")
    assert f"wheel/{track}/{FROZEN_WINDOWS_NAME}" not in s3.objects
    wheels["publish"](tmp_path, track, CREDS, source_sha=source_repo.old, endpoint=s3.url, public_base=s3.url)
    assert FROZEN_WINDOWS_LINE.encode("ascii") in s3.objects[f"wheel/{track}/SHA256SUMS"].splitlines()


def test_removing_frozen_constant_restores_equal_manifests(wheels, tmp_path, s3, source_repo, monkeypatch):
    import r2_upload

    monkeypatch.delattr(r2_upload, "FROZEN_WINDOWS_WHEEL_LINE")
    distribution(tmp_path, "stable", source_repo.old, base="0.5.6.3")
    manifest = (tmp_path / "SHA256SUMS").read_bytes()
    assert r2_upload.legacy_wheel_manifest(manifest) == manifest
    wheels["publish"](tmp_path, "stable", CREDS, source_sha=source_repo.old, endpoint=s3.url, public_base=s3.url)
    assert s3.objects["wheel/stable/SHA256SUMS.v2"] == s3.objects["wheel/stable/SHA256SUMS"] == manifest


def test_no_r2_script_deletes_from_download_site():
    ci_dir = ROOT / "scripts/ci"
    for path in sorted(ci_dir.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if path.name != "r2_upload.py" and "r2_upload" not in text:
            continue
        assert '"DELETE"' not in text and "'DELETE'" not in text, path.name
        assert "delete_object" not in text and "DeleteObjects" not in text, path.name


def test_two_consecutive_publishes_freeze_legacy_and_admit_next_internal_release(
    wheels, tmp_path, s3, source_repo, monkeypatch
):
    import internal_lag
    import internal_publish
    import r2_upload

    first_dir, second_dir = tmp_path / "v1", tmp_path / "v2"
    first_dir.mkdir()
    second_dir.mkdir()
    first_sha = source_repo.old
    second_sha = source_repo.new
    source_repo.git("commit", "--allow-empty", "-m", "C")
    third_sha = source_repo.git("rev-parse", "HEAD")
    source_repo.git("push", "origin", "HEAD:refs/heads/dev")

    for build_dir, base_ver, sha in ((first_dir, "0.5.6.3", first_sha), (second_dir, "0.5.6.4", second_sha)):
        source_repo.move("internal", sha)
        names = distribution(build_dir, "internal", sha, base=base_ver)
        manifest = (build_dir / "SHA256SUMS").read_bytes()
        wheels["publish"](build_dir, "internal", CREDS, source_sha=sha, endpoint=s3.url, public_base=s3.url)
        v2_lines = s3.objects["wheel/internal/SHA256SUMS.v2"].decode("ascii").splitlines()
        legacy_lines = s3.objects["wheel/internal/SHA256SUMS"].decode("ascii").splitlines()
        assert v2_lines == manifest.decode("ascii").splitlines()
        non_win = [name for name in names if not name.endswith("-win_amd64.whl")]
        assert all(any(line.endswith(f"  {name}") for line in legacy_lines) for name in non_win)
        assert FROZEN_WINDOWS_LINE in legacy_lines
        assert not any(line.endswith(f"mobe-{base_ver}+g{sha[:7]}-cp312-abi3-win_amd64.whl") for line in legacy_lines)

    live_v2 = r2_upload.public_wheel_manifest("internal", public_base=s3.url)
    assert internal_publish.published_sha7(live_v2) == second_sha[:7]
    monkeypatch.setattr(internal_lag, "PUBLIC_BASE", s3.url)
    monkeypatch.setattr(internal_lag, "green_dev_push_gate", lambda _repo, _sha: True)
    assert internal_lag.admitted("internal", second_sha, third_sha, "owner/repo") is True
