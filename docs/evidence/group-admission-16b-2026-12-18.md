# 16B 接待 Agent 自动添加成员实测

2026-12-18，双端使用 `dev` 提交 `b1171163711906022ce3b671a23870a55398d3b1`。
两端在同一台 WSL Ubuntu 上使用不同账号、独立 home 和各自的 daemon。下列时间均为 UTC+8。
本轮验证[一次性预批](../../contract/daemon-request/README.md#bound-root-admission)。

## PASS · 创建者一端完成加人

| 时间 | 观测 |
| --- | --- |
| 10:44:35.798 | B 端重新申请加入服务群，A 端收到新申请。 |
| 10:44:41.247 | A 端群创建者预批一次。 |
| 10:44:42.006 | 接待 Agent 开始处理本次申请。 |
| 10:44:52.661 | 接待 Agent 调用 `harness_admit_member`。 |
| 10:44:52.851 | 工具返回 `entryId`，距离预批 11.604 秒。 |

A 端申请记录为 `consumed`。测试人员确认添加成功。
在 A 端运行 `mobe message group show <群编号> --json`，成员共 3 位。
新增成员的 `memberId` 与 B 端 `mobe message group list --json` 返回的 `participant` 一致。
前两次申请仍为 `expired`。

## PASS · 申请人一端延迟可见

10:47 至 10:48，B 端用同一群编号运行 `mobe message group show <群编号> --json`，
返回 `CONVERSATION_NOT_FOUND`。重复查询群列表仍为空。

10:52 复查时，B 端的群列表已包含该群，群详情查询成功。两端各读到 3 位成员，
成员编号集合一致，包含 B 端当前用户。期间没有重新申请或再次预批。
两次检查之间没有连续观测，无法确定首次可见的准确时间或延迟原因。群消息收发未验证。

本轮运行的 `dev` 不包含 PR #1241 的界面改动。该 PR 的按钮布局及审批进度由独立的前端测试覆盖。
