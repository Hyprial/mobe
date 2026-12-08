# 历史录制源码索引

本目录只保存中性索引，不复制历史脚本。历史源码来自不可变提交 `287127d65a60a592ce0944a58a9f5a83f8bf3db9`，不代表当前产品规则，也不授权修改后的脚本录制。

在仓库根目录执行：

```sh
HISTORY_DIR=$(mktemp -d)
git archive 287127d65a60a592ce0944a58a9f5a83f8bf3db9 docs/design/user-journey/recording/ | tar -x -C "$HISTORY_DIR"
CAPTURE_ROOT="$HISTORY_DIR/docs/design/user-journey/recording"
```

[manifest.json](manifest.json) 列出 11 个文件的完整摘要。该命令已实际取回文件，并逐项验证全部摘要。此提交必须已存在于本机检出；浅克隆缺少该提交时先获取所需历史，不使用当前分支文件替代。

## 第3支旧版

精确 HTML 摘要：`f4bd226416beb5734f5dc80e48d9afb0ba1f27ef2b6cfcd306234417928b4702`。

```sh
node "$CAPTURE_ROOT/share-and-find/record.cjs" --prototype "$HISTORICAL_SHARE_HTML" --trial --out /tmp/share-history-trial
```

原准拍对应的正式参数是 `--record --approval "$CAPTURE_ROOT/share-and-find/approval.json"`，替代 `--trial`。默认审批文件名不同，因此不得省略 `--approval`。脚本摘要与该审批中记录的摘要相同。

## 第4支旧版

精确 HTML 摘要：`1ffaa7a13229073af1357f8b4158d2ab6fde7bee538508bcb32f58c498575fbf`。

```sh
node "$CAPTURE_ROOT/update-conclusion/capture-used.cjs" --prototype "$HISTORICAL_UPDATE_HTML" --trial --out /tmp/update-history-trial
```

原提交的正式参数是 `--record --approval "$CAPTURE_ROOT/update-conclusion/approval.json"`，替代 `--trial`。该文件能通过原脚本的原型/准拍检查，但不是既有影片实际记录的那份审批。第 4 支实际使用的[准拍记录](update-conclusion-approval.json)与影片登记的 SHA-256 一致。记录中的临时路径仅标识当时的机器。复现时按[原型索引](../../design/user-journey/prototype/README.md)取得输入。本轮只执行预演，没有重新录制。

## 输入与依赖

两条预演均需 Playwright 和 Chromium，正式采集还需要 ffmpeg。可按活动录制工程的锁文件安装 Playwright，并将 PLAYWRIGHT_MODULE 指向该工程已安装的 playwright。

HISTORICAL_SHARE_HTML 与 HISTORICAL_UPDATE_HTML 必须指向上述摘要对应的 HTML。在[录制原型索引](../../design/user-journey/prototype/README.md)用 original 模式还原 share-54 和 update-108，分别将变量指向生成的文件。所有输出目录必须新建，不能复用旧证据目录。

活动目录中的 record.cjs 已更新为从真实创建后的原型状态读取组织名。活动脚本预演使用 --trial。正式录制必须取得匹配活动脚本、原型和计划摘要的新独立审批；旧审批不会覆盖。活动 prepare-alice.py 默认读取输入原型组织，也接受明确的 --org 配置；新场景仍需审查。

films.json 的历史观察记录只保留同组织参与者的角色含义，并链接原提交的精确记录位置。字幕、画面、原帖子和实际动作没有更改。
