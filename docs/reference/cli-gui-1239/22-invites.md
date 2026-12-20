# 22　组织地址、接受申请和邀请等待

当前状态：未实现

状态行指拟议的核查机制。**两件事分开判断。** 读组织地址时，底层知道为什么失败，两个客户端都拿不到那个具体原因。多组织核验邀请时，等待时间会随到达时机而变。后者是 [#1594](https://github.com/Hyprial/mobe/pull/1594) 的改动，前者在它之前就有。

对照 `dev@ff835eb0de6a67d9601da5164e9340be4821ceaa` 和 `dev@a512278fd7ea949c7a09f8ffe28123322c58e299`。同一台 macOS 机器，Python 3.12，分开的工作树与临时目录。关闭对外通信，使用测试身份，不创建真实组织，不邀请真实成员。

## 一、有正确的组织参数，仍读不到地址

在前一版，使用 `gui/tests/acceptance/support` 的真实 daemon、网页与 Chromium，1440 × 940。`registryDouble` 只替代测试组织的名称登记，临时 home 读取设置中的合成账号。在 IPC 上调 `org.create`、`org.use`，确认 `tailnetInitialized=false`。`org.resolve` 成功，列表有 1 个组织。进入成员页，点“编辑组织”。

| 动作 | 页面或独立进程 | 能确认什么 |
| --- | --- | --- |
| “显示组织地址” | M154 `org.address` 只带 `org`，HTTP 500、`DAEMON_ERROR`。C125 `mobe org address <org> --json` 退出 1，错误同名 | 页面确已发出业务请求。有效组织遇到另一种前提失败，与全表中的非法参数 400 不同 |
| 尝试打开“接受申请” | M171 `org.request_policy.set` 带 `org` 和 `accept`，HTTP 500、`SERVICE_UNAVAILABLE`。C141 `mobe org request-policy set <org> --accept --json` 退出 1，错误同名 | 页面检查仍是“已关闭”。隔离环境不提供邮箱，详见 `src/mobe/core/app/daemon_wiring/onboarding/org_mailbox.py` 第 103–105 行。没有成功启用的证据 |
| 用同一命令带 `--closed` | 退出 0，结果 `accept=false` | 确认关闭状态可表达。没有从开启切换到关闭，不能报为完整开关往返 |

**T09　声明遗漏导致地址错误失去具体原因。** 在后一版另起独立测试目录。用相同登记替身和启动方式，Python 3.12 的 `sys.monitoring` 只观察 `_folded` 进入时的三个字段，限定 M154，不替换业务函数。先跑 CLI，再直接发一条 IPC。两次客户端都得到 `DAEMON_ERROR`，两条内部观察都是 `org.address / MEMBERSHIP_NOT_INITIALIZED / undeclared-code`。申请开关另测仍为开启拒绝、关闭成功。没有据此判断正常组网环境也失败，后一版没有重复此处的网页点击。

| 查找顺序 | 源码位置（省略 `src/mobe/core/`） | 要点 |
| --- | --- | --- |
| 起因 | `domain/cells/kinds/org/network/request/policy.py` 第 213–222 行 | 隔离网络下读地址明确抛出 `MEMBERSHIP_NOT_INITIALIZED` |
| 进入请求处理 | `domain/cells/kinds/org/network/request/operations/__init__.py` 第 77–96 行、`domain/cells/kinds/org/network/ipc.py` 第 308–335 行 | 此处走本地组织的读地址与错误转译。待加入地址另有分支 |
| 方法契约 | `edge/api/request_catalog/org/membership/request_specs.py` 第 82–113 行 | `ORG_ADDRESS_SPEC` 的错误集合里没有该码。相邻的 `org.authority.configure` 明列该码 |
| 错误处理 | `edge/api/request_catalog/registry.py` 第 82–103、319–336 行 | 未声明的错误统一转为 `DAEMON_ERROR`。可观测事件名为 `daemon.request.error_folded`。历史 KP-370 有记录这类事件的理由，历史问题的触发原因不同 |

建议先由方法维护者确认，“本机成员网络尚未准备好”是否应告知当前调用人。可以声明可公开且有恢复动作的错误，也可以统一映射到现有安全提示。不要把内部错误详情直接转发前端。CI 可在隔离用例收集发生折叠的方法、原因类别和调用场景，只比较新增或发生变化的组合。T06 的 19 条 HTTP 500 是另一批输入。保留业务码的 500 和丢失业务码的 500 需要分别处理。

## 二、两个组织同时等邀请核验，改动有效到哪一步

[#1594 的说明](https://github.com/Hyprial/mobe/blob/a512278fd7ea949c7a09f8ffe28123322c58e299/docs/notes/invite-wait-1272-2026-12-21/README.md)和 `src/mobe/core/domain/cells/kinds/org/network/request/worker.py` 第 695–741 行。前版每一轮扫完再等待固定间隔。新版找最先到期的下次读取，已经过期就不再补等，失败仍按各自状态退避。两个组织仍共享一个依次执行读取的工作线程。没有增加命令、按钮或方法名。

**仓库测试**　在两个临时目录都用 `uv run --offline --no-sync python -m pytest -q`。将新版 `tests/daemon/org/network/request_mailbox/test_poll_backoff.py` 原字节复制到仓库外，分别对两个版本加载。旧版 2 通过、3 失败，三个失败依次涉及慢邮箱的独立期限、繁忙结束后处理已过期邮箱、失败退避别拖累另一邮箱。新版同一文件 5 通过。新版整个 `tests/daemon/org/network/request_mailbox` 有 97 项通过，另有 2 条三方弃用警告。两组有重叠。

**三次可复核的私有邀请实验**　复用 `tests/daemon/org/network/request_mailbox/invitations/test_exchange.py` 的 `Exchange(public=False)`，保留实际工作循环、申请处理和审批判断。合成收发、验签与签发端，替换测试时钟与等待。两个空间按 A、B 依次恢复。读 A 用 2 秒，B 只占用 3 秒，初始时间 0。每次 A 开始读取时检查申请是否已到，若到则只投递一次，调用 `Exchange.poll` 时传本次结束时刻。各用新目录。计时从设定到达时刻到第一次作出审批决定，单位均为模拟秒。

| 到达 | 前版 A 开始 → 审批 | 新版 A 开始 → 审批 | 等待变化 |
| --- | --- | --- | --- |
| 3 | 10 → 12 | 7 → 9 | 9 → 6 |
| 8 | 10 → 12 | 14 → 16 | 4 → 8 |
| 17 | 20 → 22 | 21 → 23 | 5 → 6 |

两边各 3 项断言通过。只签发这一个请求，只列举私有邀请，公开申请保持关闭。第 8 秒抵达会错过新版第 7 秒的读取，前版第 10 秒还能读到它。这些用例测的是审批，并没有让申请人收到凭据、登记设备再读回成员身份。

**把到达时刻展开**　再用实际工作循环跑四种固定耗时，记录 A 的每次起止，投影 `t = 0…599` 的 600 个整秒。规则是找第一个开始时刻不早于 t 的 A，取结束时刻减 t。95 分位取从小到大第 570 个值。每个组合两版各运行一个循环直到模拟 655 秒以覆盖末尾到达。下表是根据调度轨迹推算的等待分布，不是 2,400 次网络请求。

| A、B 耗时（秒） | 平均等待，旧 → 新 | 95 分位，旧 → 新 | 新版更短 / 一样 / 更长的时点数 | 前 600 秒 A 开始读取的次数 |
| --- | --- | --- | --- | --- |
| 2、3 | 6.500 → 5.487 | 11 → 9 | 363 / 1 / 236 | 60 → 76 |
| 1、7 | 7.000 → 6.487 | 13 → 12 | 294 / 49 / 257 | 47 → 51 |
| 1、0 | 3.500 → 3.500 | 6 → 6 | 0 / 600 / 0 | 100 → 100 |
| 0、0 | 2.000 → 2.000 | 4 → 4 | 0 / 600 / 0 | 120 → 120 |

**对核查方案的影响**　同一 C123 或其别名可以创建邀请，能否及时消费还涉及另一个组织和后台处理。建议保留等待和到期场景，包括一个组织持续失败的反例。核查“单次签发、私有邀请不改变公开申请、另一组织能继续工作、超时有可解释的最终状态”。不以固定几秒作为通用门槛。模拟分布不足以估计真实部署尾延迟、收件人恢复或服务容量。
