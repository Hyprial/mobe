---
id: member-agent-handoff
prototype: recorded-preview.html
prototypeSha256: 706df234633b5ad11485868a01e2035ab0e54140596e268d30dc2a20cbb41f36
fps: 25
width: 1920
height: 1080
audio: false
focus_mode: none
asset: public/member-agent-handoff.webm
output: out/member-agent-handoff.mp4
---

# 成员带 Agent 接力

[体验当前原型](preview.html) · [查看本片录制快照](recorded-preview.html)

## 录制主线

Alice 已创建演示组织。Alice 从＋打开新建群聊，勾选自己的 Research，创建设计评审群。Alice 从＋发组织邀请，后返回评审群。小周在画外接受邀请。Alice 的最近会话出现“小周 · 已加入 Acme”，此时群里仍只有 Alice 和 Research。

Alice 在原群点对象面板里的「＋ 添加成员」，搜索「小周」，勾选小周。页面显示「已选 1 位」，此时群名单不变。Alice 点「确定」后，小周才加入原群。字幕覆盖这次确认，画面保留确认前后的真实状态。

小周在自己的窗口输入并发送「@Research 小团队该怎么设计 memory 架构？」。Alice 的 Research 返回独立记忆、共享 blackboard 和 Postgres 单表方案。保留阅读时间。

小周从「＋ 添加成员」打开「群成员与 Agent 申请」，再点「申请带入 Code」。画面显示 Code 的所有者、设备和批准人。Alice 在自己的窗口从同一管理入口批准。小周点击 Research 原回答的原生「回复」，保留引用，再输入并发送「@Code 基于这个方案估算实现成本」。Code 从该消息的编号与正文取得上下文，返回单表方案模拟估算 2 天。小周无需粘贴方案。

## 镜头与字幕

全片持续显示 1920×1080 原始应用视口，不裁切、不缩放。两个实际页面在同一浏览器上下文通信；角色切换以字幕说明。鼠标仅作录制指示，不改变产品数据。字幕在 Remotion 独立叠加。片头标注「原型演示」，结果标注「模拟约 2 天」。

目标约 101 秒：0–15 秒 Alice 建群并发组织邀请；15–26 秒 Alice 在原群看到小周已加入 Acme；26–36 秒 Alice 搜索、选择并确认小周入群；40–55 秒小周提问及 Research 回答；55–76 秒申请及批准 Code；76–86 秒引用原回答并请求估算；最后保留约 14.6 秒阅读结果。准确时标以实录生成的 timeline.json 为准。

建群、看到新成员、确认入群、提问、批准和发送字幕按实际 event.frame 延长，并由下一条字幕限制。引用字幕在原生回复点击前 10 帧开始，持续覆盖输入和发送。两条结果字幕从实际可见事件后 1 帧开始。

## 复现

先在相邻 withdraw-post 目录执行 npm ci，并安装 Playwright Chromium。当前目录执行 npm run rehearse 验证；执行 npm run record 采集；执行 npm run render 导出 MP4；执行 npm run verify 核对来源、字幕、上下文、帧数及无音轨。record.cjs 支持 --prototype、--approved-sha、--work-dir；正式采集必须匹配批准摘要。默认使用本片 recorded-preview.html，当前体验页与测试不随录制修改。

采集原帧、截图、事件、页面错误和当次脚本保存在独立 raw 目录。timeline.json 记录角色、操作框位置、动态消息编号和 Code 实际收到的上下文。interface.json 描述录制接口。finalize.cjs 可从归档 events.json 与 frames.ffconcat 重建；指定 --reuse-asset 时校验已有素材摘要，仅重建时间轴。

本片展示本机规则模拟，不代表真实后端、远程设备或模型推理。旧片来源由 Git 历史保留。
