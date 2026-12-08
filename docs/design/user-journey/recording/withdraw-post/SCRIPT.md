---
film: 5
title: 删除动态
actors: [Alice, 小周]
prototype: preview.html
prototype_sha256: 2cffd8f34a72f15f7e2988306a717bd7e0927b89acbe22da57464271a900b10e
interaction_plan: recording-plan.json
capture: record.cjs
footage: public/withdraw-post.webm
subtitles: timeline.json
composition: DeletePost
---

# 第 5 支 · 删除动态

Alice 发现发到动态的一份设计评审小结需要删除。小周已经收藏并留言。影片从这条帖子开始，到两人能区分已删除的旧帖和后续发布的新帖为止。两个角色共用同一浏览器的本机演示记录。

| 谁在操作 | 镜头里的动作 | 观众能核对什么 |
|---|---|---|
| Alice | 在已有留言的帖子上，打开作者栏的“更多”，选“删除动态”。先取消，再次打开并确认删除。 | 取消后原帖仍在。确认删除后，原帖退出动态列表。 |
| 小周 | 从收藏和旧链接查看原帖。 | 两处都显示已删除，原文和评论框不再出现。 |
| Alice | 回设计评审群看原小结和小周的原话。 | 小结正文和原留言还在，原卡显示“动态已删除”。 |
| Alice | 发来新进展，点“总结新消息”，核对新小结后点“分享到动态”。 | 新帖子来自新小结，原卡仍不可发布。 |
| 小周 | 回看原来的收藏或旧链接，并对照新帖。 | 旧入口仍指向已删除的帖子。新帖没有继承旧帖的回复和收藏。 |

本次实录共 2,151 帧（86.04 秒）。`timeline.json` 中的 `events` 保存 40 个动作及结果标记，`cues` 保存 15 条字幕及起止帧。删除前复制的旧链接在小周的页面打开，旧帖、小结和新帖的标识可在 `observedIds` 核对。

## 重放与后期

使用 Node.js 22 或更新版本，并安装 FFmpeg（含 FFprobe）。在本目录运行以下命令。仓库包含未加字幕的全屏录屏和逐帧字幕时间表，可直接合成成片。

```sh
npm ci
npm run render
```

要重新演示操作，先安装 Playwright 使用的 Chromium。运行预演可检查操作是否走通，正式采集会更新素材和时间表。

```sh
npx playwright install chromium
npm run rehearse
npm run record
npm run render
```

编辑 `timeline.json` 中的字幕文字与起止帧，再运行 `npm run studio` 逐帧预览。全片固定 1920 × 1080、25 帧/秒，字幕单独绘制。每条字幕从 `startFrame` 开始，到 `endFrame` 前一帧结束。导出文件为 `out/delete-post.mp4`，由 Git 忽略。
