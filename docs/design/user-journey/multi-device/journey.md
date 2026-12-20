# 多设备用户旅程

> **状态**　草稿，待瑞华修订后共同核对。缺口编号前缀 `MD-`。

同一个人有两台电脑，或电脑加手机时，什么跟着账号走、什么留在设备上。按[旅程写法](../README.md#用户旅程的写法)：每一步先写 daemon 方法，再各写一行 GUI、CLI、手机。

## 现状与已定规则

| 方面 | 规则或事实 | 依据 |
| --- | --- | --- |
| 账号与 home | 一个 home 永久绑定一个账号；第二台电脑登录同一账号，得到自己的 home | [d-one-home](../../../reference/decisions.md#d-one-home) |
| 主 Agent | 每台设备一个 mobe，登录后创建；换设备后是另一个 mobe，历史不跟随 | [Agent 配置旅程](../agent-config/journey.md#mobe-是不是一个-agent)（#1469） |
| 其他 Agent | 属于创建它的设备（地址含设备号）；可以用 `mobe agent teleport` 搬到另一台 | `mobe agent --help` |
| 设备列表 | `user.device.list` 总是包含这台设备，其他行是本机 daemon 最近一次看到的同账号设备，在线状态可能未知；GUI「我的设备」 | `request_catalog/account/__init__.py`；`gui/src/features/settings/impl/devices/` |
| 组织 | 个人组织每个账号一个，两台设备看到同一个；组织的 Agent 列表汇总各设备发布的 Agent | [d-ordinary-org](../../../reference/decisions.md#d-ordinary-org) |
| 动态与私信历史 | 获准设备自动找回有权读取的已发布动态；本人设备的私信历史同步已定方向，未实现 | [d-feed-device-recovery](../../../reference/decisions.md#d-feed-device-recovery)、[d-agent-user-delivery](../../../reference/decisions.md#d-agent-user-delivery) |
| 手机 | 手机逐台与电脑配对，可保存多台电脑并切换；手机离不开电脑 | [配对旅程](../mobile-pairing/journey.md) H7；[d-phone-needs-computer](../../../reference/decisions.md#d-phone-needs-computer) |

## 起点

| 编号 | 初态 |
| --- | --- |
| MD-S1 | 一台电脑已在用，第二台电脑刚安装 |
| MD-S2 | 两台电脑都在用 |
| MD-S3 | 电脑加已配对的手机 |

## 旅程

### MD-1 第二台电脑登录

- 初态：MD-S1。
- daemon：`auth.login.begin`、`onboarding.device.ensure`
- GUI：同[安装旅程](../install/journey.md) IN-4、IN-5。登录后侧栏顶部是这台电脑自己的 mobe（没有 harness）；页面说明「这是这台电脑的 mobe，另一台电脑上的对话不会出现在这里」（缺口 MD-G1）。
- CLI：`mobe login`；`mobe agent list` 只列本机的 Agent。
- 手机：不适用。
- 期望：用户不会以为对话丢了。

### MD-2 查看我的设备

- 初态：MD-S2 或 MD-S3。
- daemon：`user.device.list`
- GUI：「设备 → 我的设备」列出本账号的电脑：名称、这台/其他、最近在线、mobe 版本；手机在「设备 → 手机」里按电脑分别列出。
- CLI：`mobe user device status` 只显示这台设备（缺口 MD-G2：没有列出全部设备的命令）。
- 手机：「管理或配对电脑」列出已配对的电脑。
- 期望：其他设备在线状态未知时写「未知」，不写「离线」。

### MD-3 在另一台电脑上找某个 Agent

- 初态：MD-S2。
- daemon：`targets`、`org.fetch`
- GUI：通讯录按组织列出所有成员发布的 Agent，包括自己另一台电脑上的；行内注明所在设备，可以发消息（缺口 MD-G3：所在设备未显示）。
- CLI：`mobe message send --to <Agent 地址>`。
- 手机：所连电脑的通讯录里能看到同样的 Agent。
- 期望：两台电脑上的 mobe 同名时能区分（例如「mobe · 办公室电脑」）。

### MD-4 把 Agent 搬到另一台电脑

- 初态：MD-S2。
- daemon：teleport 由命令行驱动（缺口 MD-G4：没有对 GUI 开放的方法）。
- GUI：Agent 设置 →「搬到另一台设备」（缺口 MD-G4）。
- CLI：`mobe agent teleport <名字> …`。
- 手机：不适用。
- 期望：Agent 的身份、目录和会话一起搬走，原设备上不再运行。主 Agent 不能搬（每台设备一个）。

### MD-5 动态与私信历史

- 初态：MD-S2。
- daemon：`feed.*`；私信历史同步未实现。
- GUI：第二台电脑能看到有权读取的已发布动态，区分「正在同步」「部分可用」「确实为空」。
- CLI：无。
- 手机：所连电脑上有什么就看到什么。
- 期望：按 d-feed-device-recovery。

### MD-6 一台电脑停用或离开

- 初态：MD-S2，其中一台不再使用。
- daemon：`auth.logout`
- GUI：在那台电脑上「退出登录」；「我的设备」里那台显示为离线。移除设备已撤回（#26），不提供。
- CLI：`mobe logout`。
- 手机：配对到那台电脑的手机显示「找不到这台电脑」，可切换到另一台。
- 期望：那台电脑上的 Agent 不再运行，其他设备不受影响。

## 缺口

| 编号 | 层 | 缺口 |
| --- | --- | --- |
| MD-G1 | GUI | 第二台电脑登录后没有说明对话按设备存放 |
| MD-G2 | CLI | 没有列出本账号全部设备的命令 |
| MD-G3 | daemon、GUI | 通讯录不显示 Agent 所在设备，同名 mobe 无法区分 |
| MD-G4 | daemon、契约、GUI | 搬迁 Agent 只有命令行 |

## 待决定

1. **MD-Q1** 两台电脑上的 mobe 怎样命名区分：自动加设备名，还是由用户改名？
2. **MD-Q2** 第二台电脑是否需要「从另一台电脑继续」的入口（例如打开另一台电脑上的 mobe 对话）？
