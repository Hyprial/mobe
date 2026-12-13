---
film: 5
title: 删除动态
actors: [Alice, 小周]
prototype: preview.html
prototype_sha256: 37fa0b8a93b46dc1ba18db5ef2582c6434940f38a430c63d0bbe400a5cdf6e48
interaction_plan: recording-plan.json
capture: record.cjs
footage: public/withdraw-post.webm
subtitles: timeline.json
composition: DeletePost
---

# 第 5 支 · 删除动态

Alice 删除了一条已有留言的动态。小周从先前收到的链接查看这条动态。最后，Alice 回到设计评审群，完成下一份小结并发布。

| 谁在操作 | 镜头里的动作 | 观众能核对什么 |
|---|---|---|
| Alice | 在原帖的作者栏选择“更多”→“删除动态”。先取消，再次打开并确认。 | 取消后小周的留言仍在。确认后原帖从动态列表消失。 |
| 小周 | 点击飞书旧消息里的原帖链接。 | mobe 提示“这条动态已删除。”，原帖正文与评论框都不再显示。 |
| Alice | 回到设计评审群。 | 原小结和小周的留言仍可阅读。原卡显示“动态已删除”。 |
| Alice | 发出新进展，点“总结新消息”，核对新小结后点“分享到动态”。 | 新动态来自新小结。旧帖的回复、点赞和收藏均不转移。 |

本片时长 47.04 秒。飞书镜头使用本地演示对话。消息里的链接由原型在删除前生成。Alice 和小周在同一浏览器中演示。

第 5 支的 X12 和 X14 按 `recording-plan.json` 中的新规则验收。

收藏和点赞规则由浏览器用例单独验收。删除前先确认小周能在两个列表找到原帖；删除后再检查“全部”“我的收藏”“我赞过的”，包括刷新后的结果。已取得组织动态的读者打开旧链接时能看到删除提示。只有群成员能从提示进入原群。

## 重放与后期

使用 Node.js 22 或更新版本，并安装 FFmpeg（含 FFprobe）。在本目录运行以下命令。仓库包含未加字幕的全屏录屏和逐帧字幕时间表，可直接合成成片。

```sh
npm ci
npm run render
```

要重新演示操作，先安装 Playwright 使用的 Chromium。运行预演可检查操作是否走通，正式采集会更新素材和时间表。

```sh
npx playwright install chromium
npm run test:deletion
npm run rehearse
npm run record
npm run render
```

编辑 `timeline.json` 中的字幕文字与起止帧，再运行 `npm run studio` 逐帧预览。全片固定 1920 × 1080、25 帧/秒，字幕单独绘制。每条字幕从 `startFrame` 开始，到 `endFrame` 前一帧结束。导出文件为 `out/delete-post.mp4`，由 Git 忽略。
