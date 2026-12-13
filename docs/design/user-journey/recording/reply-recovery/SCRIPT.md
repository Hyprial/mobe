# 第 6 支 · 断线后确认回复

小周读完设计评审群的小结，想补充明早要检查的内容。点发送后连接中断。小周怎么知道这句话到底有没有发出去？

| 镜头 | 操作 | 画面需要看到什么 |
|---|---|---|
| 找到原帖 | 小周在设计评审群的小结上点“查看动态”，展开评论。 | 同一份小结在动态里打开。 |
| 发送后断线 | 输入“明早过原型时，也看一下共享记忆怎么更新。”并发送。 | 输入框旁显示“连接中断，正在等待确认”。原文留在输入框内。 |
| 刷新 | 刷新并回到原帖。 | 原文和待确认状态仍在。 |
| 恢复连接 | 在原帖等待模拟连接自动恢复。 | “已确认发送”短暂出现。原帖下显示小周的回复，提示自行消失。 |
| 回原群 | 点“查看对话”。 | 设计评审群里只有一条对应的消息，引用的是原小结。 |

本片使用本机模拟的连接和写入记录。这段录屏演示了回复已送达、发送确认丢失的情况。若查询确认未写入，小周可以手动重试。原帖删除、失去权限、重复提交与草稿恢复由浏览器用例另行验证。[旅程规则](journey.yaml) · [浏览器用例](recovery.test.cjs)

## 重放和后期

在本目录运行命令。需要 Node.js 22 或更新版本，以及 FFmpeg、FFprobe。第 5、6 支共用同一份锁定版本的 Remotion、浏览器工具和中文字幕字体。

```sh
npm --prefix ../withdraw-post ci
npm run render
npm run studio
```

`public/reply-recovery.webm` 是无字幕的全屏录屏。`timeline.json` 记录字幕和对应帧。`remotion.ts` 注册合成项目 `ReplyRecovery`。`npm run render` 生成 `out/reply-recovery.mp4`。仓库忽略 MP4。

## 验证原型与重新录制

打开本目录的 `preview.html` 可以体验小周的流程。顶部“连接与发送状态”用于选择测试情形。构建命令从第 5 支快照和本目录的代码生成录制原型。测试命令覆盖桌面和手机。

```sh
../withdraw-post/node_modules/.bin/playwright install chromium
npm run build:prototype
npm run test:recovery
npm run rehearse
```

重新采集正式镜头时，把 `APPROVED_SHA` 换成已通过独立验收的 `preview.html` 的 SHA-256。正式录制会写入新的 WebM 和字幕时间表。

```sh
npm run record -- --approved-sha APPROVED_SHA
npm run render
```
