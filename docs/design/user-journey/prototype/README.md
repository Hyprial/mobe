# 12 月 8 日原型与录像输入

## 直接打开当前版

[下载当前原型 current.html](current.html)。在 GitHub 文件页点 **Raw / Download raw file**，保存为 `.html` 后双击；不必运行 Python。真实仓库路径为 `docs/design/user-journey/prototype/current.html`。

可点击的 current.html 包含组织与群成员验收修订。下述摘要对应保存在 evidence 中的录制输入，使用 materialize.py 的 current 版本可以恢复。

12 月 8 日初次交接的公开版将同一历史示例组织名及其全部绑定统一替换为 **Acme**，其他字节不变。共替换 34 处。公开文件为 865163 字节，SHA-256：

`0a1603d06717202df45bb41b9e6a8b1ee0be758a92e624dd3e516e7acb09e205`

替换前的浮窗修正版为 865265 字节，原始摘要为 `1cdaf3faa9439a08ddb75f2def915714cf4b1fc14a60fda50b10a81e2abad213`。两者不能使用同一个审批摘要。新第 3 支按 rehearsal-input.json 指向的 Acme 快照复演；旧片需要原字节时按下文还原。

## 组织与群成员验收

从仓库根目录运行。使用已安装的 Playwright；如使用本机 Chrome，可设置 `PLAYWRIGHT_CHANNEL=chrome`。

```sh
PLAYWRIGHT_MODULE=/path/to/node_modules/playwright node docs/design/user-journey/prototype/membership.cjs
```

[B11、B12](../README.md#b11) 使用 Acme 的 Writer 和小周。每条用例使用独立的离线浏览器上下文。群外小周夹具从已保存的同组织读者状态移除其群成员资格，保留已取得的帖子。正常小周视角另测续写回原群。

## 旧片映射

[manifest.json](manifest.json) 同时记录每版原始/公开摘要、字节数、替换位置和差量摘要。

| 影片 / 用途 | 版本 | 原始 SHA-256 |
|---|---|---|
| Alice 84 秒 · 基线 | `alice-input` | `0bfa68c486d61b6b906ee9941f61d3031b68d109e096b11c6529bc1d079d18a9` |
| Alice 84 秒 · 实际录制场景 | `alice-capture` | `1dec526b043aa31b3abbd907a94113a311fc5b6ba0ee925c2570f0cb8a159407` |
| Zhou 30 秒 | `zhou-30` | `f6fd2adfba1a82858bb178757387b43d2aa7a74324abe9215cb4f55c251537b3` |
| ShareAndFind 54 秒 · 上版 | `share-54` | `f4bd226416beb5734f5dc80e48d9afb0ba1f27ef2b6cfcd306234417928b4702` |
| UpdateConclusion 108 秒 | `update-108` | `1ffaa7a13229073af1357f8b4158d2ab6fde7bee538508bcb32f58c498575fbf` |
| 当前浮窗修正版 | `current` | `1cdaf3faa9439a08ddb75f2def915714cf4b1fc14a60fda50b10a81e2abad213` |

公开快照保留一份中性 Alice 基线，其余旧输入由可读差量恢复。当前版另存完整 HTML，方便下载。Alice 的实际场景从找到的原始场景字节规范化后保存差量，不依赖正在修改的活动构建脚本；没有把新脚本输出冒充旧片输入。

## 取得公开版

在仓库根目录运行。脚本只用 Python 标准库，不安装包，也不自动联网。

```sh
uv run --no-project --python 3.12 python docs/design/user-journey/prototype/materialize.py --verify-all
uv run --no-project --python 3.12 python docs/design/user-journey/prototype/materialize.py --version share-54 --output /tmp/mobe-share-public.html
```

默认 `--mode neutral`。将版本换成上表中的名称即可。输出必须位于仓库外；已有不同内容不会被覆盖。公开版已更换样例组织名，不能传给要求原始摘要的旧录制审批。

## 还原原始输入

还原依赖一份**早已提交**的 Git 对象，来源明确记录在 manifest：

- commit：`287127d65a60a592ce0944a58a9f5a83f8bf3db9`
- path：`docs/design/user-journey/remotion/src/films.json`
- 对象内容 SHA-256：`e9bb3f2844473dcb3ebc4081e6a60a853c824547206caa3c5dc62616760e15f9`
- 数据位置：影片 `ShareAndFind` → `steps` → 唯一事件 `share.original.visible` → `org`。

脚本先校验完整 Git 对象摘要，再读取该字段并校验其长度和摘要。脚本只在 manifest 记录的替换位置恢复历史样例名，不把文件里所有 Acme 一概改写。最终输出必须再次匹配原始摘要和字节数；否则失败。新文件没有人工拼写历史名称，也没有用压缩或编码藏名。

浅克隆或导出的源码包没有该对象时，原始模式会明确失败。Git 克隆可先取得指定提交：

```sh
git fetch origin 287127d65a60a592ce0944a58a9f5a83f8bf3db9
uv run --no-project --python 3.12 python docs/design/user-journey/prototype/materialize.py --verify-all --mode original
uv run --no-project --python 3.12 python docs/design/user-journey/prototype/materialize.py --version share-54 --mode original --output /tmp/mobe-share-original.html
```

没有 Git 历史的源码包仍能打开 current.html、生成公开版；不能独立还原原始旧输入。不得把这个依赖写成已消除。

## 规范和验证

每版从实际找到的原字节出发，同一次、区分大小写、整文件替换同一示例名称为 Acme。原始与公开摘要均保存。差量只保存公开文本和字节范围，便于检查。

[历史数据目录](../../../evidence/user-journey-prototypes-2026-12-08/README.md) 保存规范化快照和差量；活动脚本、索引、测试和当前入口留在本目录。后续版本追加记录，不改已验收数据。所有页面仍是离线演示，不连接真实 Agent 或真实飞书。

```sh
uv run --no-project --python 3.12 python -m unittest discover -s docs/design/user-journey/prototype -p 'test_*.py'
```

浏览器复演可沿用录制工具的 `PLAYWRIGHT_MODULE` 配置，运行 `node docs/design/user-journey/prototype/smoke.cjs`。该检查在独立离线会话测试桌面/手机创建 Acme、发布、分享原帖、小周进入与收藏刷新，不操作真实飞书。

本次产物由协调者统一交独立 Reviewer，未自行签发审查通过。

作者实测还确认了一个原有边界：若 URL 保留分享片段，刷新会按该链接重新定位原帖并恢复全部列表；收藏关系不丢失，重选“我的收藏”可找回。原始版和公开版的行为相同，本轮没有修改这一行为。详细检查与文件摘要见 [verification.json](verification.json)。
