# UC11 在 Linux 上复测登录与启动

2026-12-08，分别从下表三个 Git 提交导出源码并验证归档摘要，在隔离的 Ubuntu 24.04 x86_64 普通账号下为每个提交创建独立环境。依赖按各自的 uv.lock 校验。三次均加载与源码中 crates 树相同的已构建扩展，扩展的 SHA-256 是 `4ad2e3d1d6a661766ee50bdf8f93f37e2e8e22b193f53b79e4cff661bda99413`。本轮复用构建产物。

| PR | 受测提交 | Linux 结果 |
|---|---|---|
| #433 | `54f7f21162170423c95febf8c56ece96ec398b0a` | 58 passed |
| #434 | `23c3ea9afd33bf4d550c1cef9dce23c898d2b739` | 58 passed |
| #402 | `bf8e1cd8c8895eaf1c4c4d51f817b260e36d2917` | 58 passed |

```sh
uv run --no-sync pytest -q tests/daemon/onboarding/first_login/test_first_login_wait.py tests/daemon/onboarding/wire/test_bootstrap_wire.py
```

这两个文件包含在 macOS 上因缺少 `/proc/self/fd` 失败的四项。#402 另运行 `uv run --no-sync python -m scripts.verify.user_cell_routine_escalation`，真实隔离 daemon 的原消息 ID 为 `0deaa446-348f-5f26-a702-ad2fd544742f`，UID 收件最终为 `fetched`，原发送方可见 `ACK_RECEIVED`。这条回执证明 UID 入队和确认。真实外部 IM 仍缺少授权的独立测试应用和目标。
