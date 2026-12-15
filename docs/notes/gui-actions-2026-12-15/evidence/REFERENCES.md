# 测试依据与变更索引

[回到目录](../README.md)　[双机实测](RUN.md)　[补测说明](REPLAY.md)

按编号查原始变更和问题。版本、标题和合并提交按采样时的仓库记录保存。合并提交可在本地用 `git show <SHA>` 查看。在本仓库使用 GitHub CLI 时，可在下列命令末尾加 `--web` 打开网页。

引用说明操作的设计、实现来源或相关问题。能否完成操作，请看各模块表格的实测结果。没有合并提交的条目仍可查看讨论和原始测试记录。

| 编号 | 标题 | 合并提交 | 查看原文 |
| --- | --- | --- | --- |
| <a name="ref-272"></a>PR #272 | docs: hand off the GUI v4 prototype and detail the provider page | `7dca391236686c02a6e1631812e79f41a7fd7d95` | `gh pr view 272` |
| <a name="ref-455"></a>PR #455 | docs: 补齐首次跨成员使用 Agent 与接力的用户旅程 | `9795dd41bcdcf8a5fe8a2f17faefafd9f1fc501c` | `gh pr view 455` |
| <a name="ref-509"></a>PR #509 | feat(gui): device and settings pages as view + view model + controller (GUI rework P4) | `181c99b6bb703b7c3ad57822306b76a7cd7148a8` | `gh pr view 509` |
| <a name="ref-527"></a>PR #527 | feat(org): issue single-use invitations without a recipient | `9234509d2d7e3cfc79369341c38126f5a1c43dca` | `gh pr view 527` |
| <a name="ref-529"></a>PR #529 | fix(lark): keep live replies flowing when history permission is denied | `5d90dea4f8b51142d3b0505a49d7778537a27644` | `gh pr view 529` |
| <a name="ref-538"></a>PR #538 | fix(e2e): pair the outbound cell identity and preserve gateway evidence | `421bf6c28f173a5bfb037d7c80ab2a81317b2fb8` | `gh pr view 538` |
| <a name="ref-540"></a>PR #540 | fix(e2e): send outbound attachment to the bound test UID | `3667ece2e0d3fda65c96528c73f19bb8b97ea489` | `gh pr view 540` |
| <a name="ref-545"></a>PR #545 | docs(e2e): record credentialed E2E-004 closeout evidence | `aa4c702c222dd059fd838a7d31f7025d62c42d26` | `gh pr view 545` |
| <a name="ref-557"></a>PR #557 | feat(gui): unify conversation views and request handling | `baed68b33d05c9bc24b306f53c47b5ab05aec723` | `gh pr view 557` |
| <a name="ref-558"></a>PR #558 | feat(gui): bind harness models in Agent create and edit | `1f6ef00af128cd9939b3cfd8e8981826695ead60` | `gh pr view 558` |
| <a name="ref-569"></a>PR #569 | feat(gui): replace the GUI with the reworked prototype (intg/gui-rework) | `4b66b90d70ba2944ddd7ad05e8f8ec17617b5534` | `gh pr view 569` |
| <a name="ref-601"></a>PR #601 | test(gui): verify first login from an installed wheel (GUI10) | — | `gh pr view 601` |
| <a name="ref-604"></a>PR #604 | test(gui): verify two-account organization join on an installed wheel | — | `gh pr view 604` |
| <a name="ref-605"></a>PR #605 | test(gui): 验证安装态 Agent 启动并记录 Pi 快捷启用缺陷 | — | `gh pr view 605` |
| <a name="ref-607"></a>Issue #607 | GUI12：已配置模型的 Agent 在通讯录启用时缺少 harness | — | `gh issue view 607` |
| <a name="ref-608"></a>PR #608 | fix(gui): 提示不可用的动态引用并验证动态与通知入口 | `a09418300dc0e47f1871bcf53748be2a459069d4` | `gh pr view 608` |
| <a name="ref-609"></a>PR #609 | test(gui): verify remaining unavailable capabilities and the full acceptance matrix | `1b7703ca83d9177d9b0042a0ed08ae40cda12c2c` | `gh pr view 609` |
| <a name="ref-610"></a>Issue #610 | GUI Agent 冷启动首次启用回 504，随后实际已在线 | — | `gh issue view 610` |
| <a name="ref-611"></a>Issue #611 | 退出后原 GUI 失去 daemon 连接，恢复后受旧登录回执阻挡 | — | `gh issue view 611` |
| <a name="ref-612"></a>PR #612 | test(gui): verify installed conversation and same-account history recovery | — | `gh pr view 612` |
| <a name="ref-615"></a>PR #615 | fix(org): break the join redial cycle and declare its reconcile errors (KP-370) | `057dce8f6a7ca90fff13d5ac7f94f7fbe9ca4501` | `gh pr view 615` |
| <a name="ref-617"></a>PR #617 | docs: 对照原版 GUI demo 与当前产品的功能和接线缺口 | `660754bec5391e285fa3a96375be04b1deb0af06` | `gh pr view 617` |
| <a name="ref-619"></a>PR #619 | docs(design): revise the Org Cell design to the current membership rules | `e666059adf2ea4aa287345fab026eb80578dcff8` | `gh pr view 619` |
| <a name="ref-625"></a>PR #625 | refactor(adapters): import AdapterSpec from the runtime.ports face in the lark runtime | `fbe716cef81290da98a76e5c62b659e8b25ce6a7` | `gh pr view 625` |
| <a name="ref-658"></a>PR #658 | docs(gui): map prototype gaps and first-use journeys to shared views | `5725eef99f09632059dfb242d7541234a42a4ed0` | `gh pr view 658` |
| <a name="ref-666"></a>PR #666 | feat(gui): restore shared conversation, assistant and avatar actions | `1e61313b5cc04d2e31cd93aa89dcd364458e5191` | `gh pr view 666` |
| <a name="ref-700"></a>PR #700 | feat(gui): complete group selection and organization handoff | `6108446facfe9e912cc1918be4966f86534c8072` | `gh pr view 700` |
| <a name="ref-706"></a>PR #706 | feat(gui): connect first-use guidance, device actions and navigation | `afc55a360e4de0701b5a71727b420124b102499f` | `gh pr view 706` |
| <a name="ref-710"></a>PR #710 | feat(provider): list Magpie choices and protect grant-managed accounts | `cb8845ae9d625e04500624922214105cc24b6a40` | `gh pr view 710` |
| <a name="ref-714"></a>PR #714 | feat(gui): add contextual collaboration guidance and profile actions | `70c5b6aefa1e02786a0c11a883765941c19aa5cb` | `gh pr view 714` |
| <a name="ref-729"></a>PR #729 | feat(provider): enable verified provider and key switches through Magpie | `35ba85bcc20522e6e02498353c48deafdf37221c` | `gh pr view 729` |
| <a name="ref-736"></a>PR #736 | feat(gui): connect the provider chooser and verified key switches | `be0b8c691a8e90b1f252ae4fbb65bfe2c58d3ab5` | `gh pr view 736` |
| <a name="ref-746"></a>PR #746 | design: 对话文件中的小结块与动态视图 | `7c072b70baf8f570ca79222e95bda6fc7a6ae442` | `gh pr view 746` |
| <a name="ref-754"></a>PR #754 | feat(daemon): support local proxy settings before and after login | `e7af5cbcc8c6cb753c57b23b4762023e6e627e1e` | `gh pr view 754` |
| <a name="ref-770"></a>PR #770 | feat(orgfs): guard membership removal against a replacement invitation | `cc4591c47de7abe3fb2f9ed60d42e083494aed6b` | `gh pr view 770` |
| <a name="ref-791"></a>PR #791 | feat(gui): 在单聊和群聊输入框发送小结并读取类型和标签 | `a564fbd8571d0fbbe53c871f0372a455d00671f0` | `gh pr view 791` |
| <a name="ref-798"></a>PR #798 | feat(gui): edit the local daemon proxy before and after sign-in | `c05e1a5d35f60c0fa76c8ade22ab3a06e3785f08` | `gh pr view 798` |
| <a name="ref-809"></a>PR #809 | feat: test saved proxy connectivity from the CLI and shared GUI editor | `16d502738b49a73c010539687fd5988326e2238e` | `gh pr view 809` |
| <a name="ref-824"></a>PR #824 | feat(gui): 添加成员发布权限开关与动态块数据层 | `b98829e204670c21fb1f08ed6afc99e0e7ca3ab3` | `gh pr view 824` |
| <a name="ref-825"></a>PR #825 | feat(gui): 在对话历史中直接编辑和发布小结 | `84d2cff9e5915039ef8e3e34421954c59654efb7` | `gh pr view 825` |
| <a name="ref-828"></a>PR #828 | feat(gui): 接入动态块控制器与查看者状态 | `95e4fdcde69bc77c1b7680a6c42639aa4396057d` | `gh pr view 828` |
| <a name="ref-830"></a>PR #830 | feat(gui): 切换动态路由并验证真实群聊发布流程 | `a0db1e7a22ed1bbec2cddf05e601b0ee9de41568` | `gh pr view 830` |
| <a name="ref-834"></a>PR #834 | refactor(api): 移除十四个旧请求并核验新目录 | `39aaa7a2d29586acb39196c10f1cff0b25c01f27` | `gh pr view 834` |
| <a name="ref-835"></a>PR #835 | test(tailnet): keep v8 serving expectations pending on v7 | `270f73564d3bc054409ef479ac0ae76a2fa1460a` | `gh pr view 835` |
| <a name="ref-837"></a>PR #837 | docs(kp): 登记会话转发偶发失败及 OrgFS、PAC 既有预期失败 | `7ac89b5929cccf97c95f975caeca95b6bb67b719` | `gh pr view 837` |
| <a name="ref-864"></a>PR #864 | fix(tailnet): use one organization lifecycle | `796b6781e64895628d7757f0639f9700d4b681e6` | `gh pr view 864` |
| <a name="ref-865"></a>PR #865 | fix(tailnet): fence existing-seat admission against removal | `9fcb986df14c95c5c7a29b8ac5aadd550f9de899` | `gh pr view 865` |
| <a name="ref-866"></a>PR #866 | docs(tailnet): plan phased multi-authority support | — | `gh pr view 866` |
| <a name="ref-867"></a>PR #867 | Bind organization request addresses to directory UUIDs | `d5a2d7e3f95788dc17708112d859cd50bf7c017c` | `gh pr view 867` |
| <a name="ref-868"></a>PR #868 | Use the registered request expiry code | `2fb6757c46867d270537e1426affa46cbb0da189` | `gh pr view 868` |
| <a name="ref-869"></a>PR #869 | feat(org): claim and discover ordinary organizations by account UID | `f60024b234c0f117faa596db44f407605cb3ab7b` | `gh pr view 869` |
| <a name="ref-875"></a>PR #875 | fix(packaging): stamp all desktop installers from VERSION | `415412334ae2b7a4622d9f1f66505fd649dd42c8` | `gh pr view 875` |
| <a name="ref-877"></a>PR #877 | test(e2e): ordinary-org Tailnet staging acceptance (F2) | `c18acdc19c4a988286959b85f43b3e0be48d4cc8` | `gh pr view 877` |
| <a name="ref-878"></a>PR #878 | fix: preserve staging organization registry diagnostics | `de835004105764b6118663105147250f3055d643` | `gh pr view 878` |
| <a name="ref-880"></a>PR #880 | test: synchronize OrgFS failed-join cleanup fixture | `51444624b00d06936b0978523941f0a07f29c5ae` | `gh pr view 880` |
| <a name="ref-881"></a>PR #881 | docs(tailnet): record default authority loss in KP-461 | `65bb79d4e1e46c05d1a9c3a022b86e9a6e2e16cf` | `gh pr view 881` |
| <a name="ref-882"></a>PR #882 | fix(onboarding): finish login before organization admission | `c78ea621b7c333d1b5719bfb9d60b106ff423d38` | `gh pr view 882` |
| <a name="ref-883"></a>PR #883 | test(e2e): clean up staging default organizations | `0bc1e6767f3dc362701386c2c6845aba41381b65` | `gh pr view 883` |
| <a name="ref-884"></a>PR #884 | ci: attach verified Windows and Linux desktop release assets | `d7d34bb8fa397f1e5b1d45f30bca37b7d9bbe175` | `gh pr view 884` |
| <a name="ref-885"></a>PR #885 | test(e2e): repair standalone E2E-034 diagnostics | `4978cea6095bd8de54222dbe92b4ce2a37c0f50d` | `gh pr view 885` |
| <a name="ref-887"></a>PR #887 | fix(e2e): pace staging authorization and verify authority seats | `77c7fb2b62a2530f133d4cdc67566de799345550` | `gh pr view 887` |
| <a name="ref-888"></a>PR #888 | docs(kp): close KP-365 on staging S1 PASS | `38ca9e6960958c22a32c9e3971c2d705daf75c98` | `gh pr view 888` |
| <a name="ref-889"></a>PR #889 | docs(kp): record E2E-034 mailbox quota and cleanup follow-ups | `16f46abe83cc592095f72915e02c0b069404314f` | `gh pr view 889` |
| <a name="ref-890"></a>PR #890 | chore: release 0.5.6.1 | `3f16a551b4d60e360bfeae2197d542f6c91355c3` | `gh pr view 890` |
