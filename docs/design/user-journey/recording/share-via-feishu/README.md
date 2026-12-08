# 从飞书演示消息打开原帖

**预演通过，成片待重录。** 本目录保存第 3 支的新流程。原有 `../share-and-find/`、已录素材及审批保持原样。新流程尚无正式 WebM 或 MP4。

## 体验什么

Alice 从帖子底部第 2 个“分享”复制原帖链接，在“飞书 · 演示会话”粘贴并发送。小周在自己的演示私聊收到消息，点击链接打开同一 mobe 原帖。小周再点赞、收藏、刷新，分别从“我赞过的”和“我的收藏”找回。

演示页面一直标明“本机演示”。消息只在本机浏览器页面间传递，不连接飞书服务、不发送真人消息。链接按标题显示，实际 href 保持完整。接收端点击真实 anchor，脚本不用 goto 代替该动作。本流程不验证生产剪贴板权限、跨设备同步或原生客户端唤起。

活动预演入口为 [固定预演输入](../../../../evidence/user-journey-prototypes-2026-12-08/sha256-0a1603d06717202df45bb41b9e6a8b1ee0be758a92e624dd3e516e7acb09e205.html)，摘要单独记录在 [rehearsal-input.json](rehearsal-input.json)。静态服务原样返回传入文件，不修改原型。全部非本机网络请求均被阻断。

## 安装依赖

在本目录执行：

```sh
npm ci
npx playwright install chromium
uv sync --frozen
```

需要 Node.js 22 或更新版本及 uv。`package-lock.json` 固定 Playwright 1.64.1；`uv.lock` 固定 Python 3.12 和 Pillow 依赖。生成与检查素材时还需要 FFmpeg、FFprobe 和外部传入的 Source Han Sans CN 字体文件。

本机预演使用 Node.js 22.22.3。`npm ci` 的浏览器依赖与系统工具分开安装，不读取真人账号或日常浏览器数据。

## 复跑流程

```sh
npm test
npm run rehearse -- --prototype ../../../../evidence/user-journey-prototypes-2026-12-08/sha256-0a1603d06717202df45bb41b9e6a8b1ee0be758a92e624dd3e516e7acb09e205.html --out output/rehearsal
```

每次复跑先核对活动预演输入摘要，再使用新的浏览器上下文。脚本在真实控件中完成加入演示组织、发布来源小结等前置操作，再预演新流程。

浏览器仅对本机安全地址授予真实剪贴板权限。产品“分享”实际写入剪贴板；脚本读取并核对，再用粘贴快捷键输入。脚本不替换剪贴板接口。

`output/rehearsal/events.json` 记录当次帖子编号、消息编号、可信粘贴和链接点击，以及刷新和两个筛选结果。截图只保留在被忽略的本机输出目录，不入库。

核对以下结果：

1. 复制成功，实际粘贴内容与剪贴板一致。
2. Alice 发送后，小周页面收到同一条演示消息。
3. 小周点击消息后保持小周及演示组织身份，打开同一帖子编号。
4. 点赞和收藏刷新后保留；两个筛选点击结果均定位该原帖。

## 手动打开演示

```sh
npm run serve -- --prototype ../../../../evidence/user-journey-prototypes-2026-12-08/sha256-0a1603d06717202df45bb41b9e6a8b1ee0be758a92e624dd3e516e7acb09e205.html --port 4173
```

服务会输出 Alice 原型页及两个演示私聊地址。完整双角色流程使用上节复跑命令。脚本从原型的实际组织绑定读取当前组织名，核对小周绑定后再进入私聊；不硬编码组织名，不向分享链接添加假身份参数。

## 待重录与导入

计划时长为 66 秒，分镜和字幕见 [SCRIPT.md](SCRIPT.md) 与 [recording-plan.json](recording-plan.json)。这是待拍计划，不是实测成片时间轴。原录制计划继续绑定此前候选摘要；活动预演摘要单独保存，不改写旧准拍或审批。

当前不提供准拍命令。正式重录前，协调者须冻结入镜原型、更新录制计划绑定，并取得该版本的独审和明确放行。既有审批继续对应原摘要。

正式素材生成后，执行构建和检查：

```sh
node control.cjs build output/take
node control.cjs verify output/take ./SourceHanSansCN-Regular.otf
```

正式模式必须读取实际独审记录 `phase1-review.json`，并核对原型和演示页面摘要。还须有协调者明确放行后的 `capture-authorization.json`。两份记录不随本目录附送；当前仍未准拍。

生成后，`share.webm` 为完整 1920×1080 界面、25 帧/秒、无声、无烙入字幕。单条 `film.json` 的 `id` 为 `ShareAndFind`，`asset` 为 `share.webm`。独立字幕区间含起始帧、不含结束帧。

只有新素材完成审查并获准替换后，才执行导入：

```sh
node control.cjs import --film output/take/film.json --project ../../remotion --replace
node control.cjs import --film output/take/film.json --project ../../remotion --replace --write
```

第一条预览改动。第二条只复制新素材并替换同名 JSON 项，保留其他影片；不修改渲染组件。默认不运行导入，也不覆盖原版素材。PR 集成、合成与最终成片审查由协调者处理。
