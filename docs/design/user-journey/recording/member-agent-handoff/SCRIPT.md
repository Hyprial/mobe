---
id: member-agent-handoff
prototype: recorded-preview.html
prototypeSha256: a7706734ec2ab8176c912947053ac550a7f359bfeec6ecd7611221250e27abbd
fps: 25
width: 1920
height: 1080
audio: false
focus_mode: none
asset: public/member-agent-handoff.webm
output: out/member-agent-handoff.mp4
---

# 成员带 Agent 接力

[体验当前原型](preview.html) · [查看本片录制时的界面](recorded-preview.html)

## 录制主线

Alice 已创建演示组织。Alice 从＋打开新建群聊，勾选自己的 Research，创建设计评审群。Alice 从＋发组织邀请，并实际打开小周窗口。小周接受组织邀请后，Alice 将小周加入原群。

小周在自己的窗口输入并发送「@Research 小团队该怎么设计 memory 架构？」。Research 返回独立记忆、共享 blackboard 和 Postgres 单表方案。保留阅读时间。

小周从群成员申请自己的 Code，展示所有者、设备和批准人。Alice 在自己的窗口批准。小周点击 Research 原回答的原生「回复」，保留引用，再输入并发送「@Code 基于这个方案估算实现成本」。Code 从该消息的编号与正文取得上下文，返回单表方案预计 2 天。保留原引用和结果供阅读。

## 镜头与字幕

全片持续显示 1920×1080 原始应用视口，不裁切、不缩放。两个实际页面在同一浏览器上下文通信；角色切换以独立字幕说明。鼠标仅作录制指示，不改变产品数据。字幕在 Remotion 独立叠加，气泡阅读段不复述正文。

目标节奏约 98 秒：0–15 秒 Alice 建群并发组织邀请；15–26 秒小周加入组织；26–37 秒 Alice 加小周进群；37–52 秒小周提问及 Research 回答；52–73 秒申请及批准 Code；73–83 秒引用原回答并请求估算；83–98 秒保留估算结果。准确时标以实录生成的 timeline.json 为准。

## 复现

先在相邻 withdraw-post 目录执行 npm ci，并安装 Playwright Chromium。当前目录执行 npm run rehearse 验证；执行 npm run record 采集；执行 npm run render 导出 MP4。record.cjs 支持 --prototype、--approved-sha、--work-dir；正式采集必须匹配批准摘要。采集原帧、截图、事件与页面错误保存在 raw 目录。

本片展示本机规则模拟，不代表真实后端、远程设备或模型推理。成员带 Agent 和最小上下文审批均沿用已批准原型。

当前成片取 take-1 实录的前 98 秒，未改变动作速度。原始 103.08 秒画面和当次脚本保留在 raw/take-1。finalize.cjs 可按当次 events.json 从原帧重建字幕时标并截去末尾停留。原始脚本中的两条空群名输入标记未改变输入，成片时间轴已删除这两条标记。
