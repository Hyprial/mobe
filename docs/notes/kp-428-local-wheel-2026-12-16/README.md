# KP-428 本地 Linux wheel 安装验收

2026-12-16，E2E-005 实跑通过，退出码 0。仅覆盖同机隔离安装、升级及卸载。E2E-010 的部署连续性、进程内更新的真实重启、macOS 和发布构建均未在本次实跑中验证。

## 构建范围

协调者允许在本地 Linux 场景中显式选择与原生模块实际依赖匹配的临时 wheel 标签。发布仍要求 `manylinux_2_17`。使用仓库现有的 `platform_tag_for_floor` 检查模块，严禁重命名文件冒充符合发布下限的包。临时产物仅供同机测试，不得发布。

- 严格对照使用 tree `1b425070b6fbe8d55320c0e2f00944caada55373`。构建钩子在首个 wheel 的原生阶段返回 `the native engine needs GLIBC_2.34 but the declared floor is manylinux_2_17`。
- 复测时本机暂存区和异机运行源码的 Git tree 均为 `9447a036ef93973e49cbf0280926c59c943b0bd9`。在此之后才写入本记录及 KP-428 验收状态。共享构建文件 `contract/e2e/_runner_shared/wheel_channel.py` 的 SHA-256 为 `a1456a920819c4db8c8b3bcac67a2d84fbe6eddd581a00c8c2e56a7bbb7d780c`。
- 仅 Linux 本地显式选择时向场景的 `uv build` 传递允许提高下限的标记。默认、非 Linux、CI 和发布来源对照不传。焦点回归先有 5 个构建行为和 1 个环境隔离断言失败，修复后三个跑者及调用方相关检查共 190 项通过。

## 复现条件

在临时 checkout 和隔离的 HOME、XDG、uv、npm、Cargo 目录中使用 Linux x86_64、Python 3.12.16、uv 0.13.8、Rust 1.93.1、Node 22.23.4。由同一源码的 `sidecar/mobe-tailcat` 构建可执行文件并设置 `MOBE_TAILCAT_BINARY`。运行前准备原生依赖及 GUI 构建依赖。未跳过原生扩展。Node 版本与发布 CI 的 24 不同。

在线安装首次在下载 rich 元数据时超时。复测在只含已校验 wheel 的临时目录中提供依赖。58 个运行时文件逐一匹配 `uv.lock` 的 SHA-256。另五个构建依赖按包索引公布的 SHA-256 校验，分别为 hatchling 1.33.0、pathspec 1.1.1、pluggy 1.7.0、tomlkit 0.15.3 和 trove-classifiers 2026.9.21.13。仅 uv 依赖解析走离线目录。场景使用回环 HTTP 提供清单和被测 wheel。

```sh
UV_NO_CONFIG=1 UV_NO_INDEX=1 UV_OFFLINE=1 UV_FIND_LINKS="$wheelhouse" \
  MOBE_BUILD_ALLOW_GLIBC_RAISE=1 MOBE_TAILCAT_BINARY="$tailcat" \
  uv run --no-project --python "$pypath" python contract/e2e/run-uv-install-flow.py
```

`pypath` 指向准备好的 Python 3.12 解释器。外层跑者通过 PYTHONPATH 加载本次源码和已安装的依赖，隔离安装时清除此变量。两个测试版本由跑者在临时 clone 中写入。

| 文件 | 本次运行 SHA-256 |
|---|---|
| `mobe-0.4.0.dev0-cp312-abi3-manylinux_2_34_x86_64.whl` | `7b09e2dfe151843a4307f6e01fa58d5ce40a29a397dd9cc6ba4b6dfd6ba0ce85` |
| `mobe-0.4.0-cp312-abi3-manylinux_2_34_x86_64.whl` | `11a83a1fc92c590906cf28c0073b539300568c576cf4fa407aa1b058a13a9258` |

## 实测输出

```text
RESULT PASS uv-install-flow initial=0.4.0.dev0 upgraded=0.4.0 uninstalled=true sidecar=installed-without-identity channel=script-wheel+receipt refusals=retired-flags+downgrade+digest+missing-track
```

通过真实 `install.sh`、升级命令和 `uv tool uninstall`。重复升级没有生效变更。错误摘要、缺少轨道、旧参数和降级均按预期处理。全程未启动常驻服务。
