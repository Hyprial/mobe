"""The Agent list tells a running SDK download from a failed one (#2237)."""

from __future__ import annotations

import pytest

from mobe.core.app.application.messaging.status.snapshots import _sdk_download_message

_NAME = "claude-agent-sdk 1.2.3"


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            f"harness.ensure failed: 正在下载依赖 {_NAME}，完成后自动启动",
            "正在下载依赖 claude-agent-sdk，完成后自动启动；进度见 mobe agent top",
        ),
        (
            f"正在下载依赖 {_NAME}，下载在后台继续，完成后请再次启动",
            "正在下载依赖 claude-agent-sdk，下载在后台继续，完成后请再次启动",
        ),
        (
            f"正在检查依赖 {_NAME}，完成后自动启动",
            "正在检查依赖 claude-agent-sdk，完成后自动启动；进度见 mobe agent top",
        ),
        (
            f"下载依赖 {_NAME} 失败，5 秒后重试：再次启动 secret=do-not-display",
            "下载依赖 claude-agent-sdk 失败，会自动重试；原因见 mobe agent top",
        ),
        (
            f"下载依赖 {_NAME} 失败，请在 5 秒后再次启动：secret=do-not-display",
            "下载依赖 claude-agent-sdk 失败，请稍后再次启动",
        ),
        (
            f"下载依赖 {_NAME} 失败，请手动启动：磁盘空间不足：再次启动 secret=do-not-display",
            "下载依赖 claude-agent-sdk 失败，不会再自动重试，请手动启动；原因见 mobe agent top",
        ),
        (
            f"下载依赖 {_NAME} 失败，请手动启动：磁盘空间不足",
            "下载依赖 claude-agent-sdk 失败，请手动启动：磁盘空间不足",
        ),
        (
            f"下载依赖 {_NAME} 失败，请手动启动：见 https://user:secret@proxy.example",
            "下载依赖 claude-agent-sdk 失败，不会再自动重试，请手动启动；原因见 mobe agent top",
        ),
        (
            "上次启动时依赖 claude-agent-sdk 没有下载完，请手动启动",
            "上次启动时依赖 claude-agent-sdk 没有下载完，请手动启动",
        ),
        (
            f"下载依赖 {_NAME} 失败，请处理后再次启动：secret=do-not-display",
            "下载依赖 claude-agent-sdk 失败，请稍后再次启动",
        ),
    ],
)
def test_message_names_the_outcome_and_the_next_step(error: str, message: str) -> None:
    assert _sdk_download_message(error) == message
