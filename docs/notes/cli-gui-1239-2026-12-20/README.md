# 传输与注册表快照

2026-12-20 上海时间，`dev` 的 `35ad2673f6bbef28e40973ae0535fb840baf0188`，macOS arm64、Python 3.12.14、Node 26、Chromium 159，本地构建的原生引擎和 GUI。第二次取样前该快照即冻结。后续结果另记。

[传输表](transport-35ad2673.csv) 按注册名排序。每行来自同一版注册表、OpenAPI 和真实进程采样。源码位置为所标提交，OpenAPI 行指向 `contract/daemon-request/openapi.json`。客户端各列是 TypeScript 编译器在 384 个候选文件中解析得到的位置数，排除生成代码、测试、夹具和开发目录。对象解构和包装器会让直接调用数偏低。出现字符串不能证明有界面。

## 怎么读

- 使用独立临时目录，用户、设备、组织和消息为合成数据。未登录复用 `tests/integration/daemon_lifecycle/child_entry.py` 的三个受控身份端口。已绑定复用 `tests/support/gui_home/prepare.py`，通过 `gui/tests/acceptance/support/daemon.mjs` 启动隔离 daemon。两次均通过正式 GUI 会话 host 取得各自的真实目录。不使用日常 home。
- 通过 `ipcCall` 取 `daemon.catalog` 并分别请求 273、274 个方法，合集 275。未登录不发 shutdown、订阅，已绑定不触发自动更新。未登录的自动更新收到 ACCOUNT_REQUIRED。服务端状态 disabled 描述 HTTP 投影，IPC 仍可能工作。未登录和已绑定的 GUI 会话各列出 165 个方法，实际可调用集合不同。
- 在隔离浏览器内，用同源会话和该次目录版本向本机 host 发送 POST。已绑定逐一请求所有 177 个声明路径，未登录只请求会话列出的 165 个。HTTP 列记录状态码、业务码和可得的 dispatch。测试驱动直接请求的数量与界面点击次数分开。页面已经订阅时额外订阅可能得到 HTTP_BUSY。
- query 读本机状态或临时 Agent，dry-run 只预演，absent-fixture 查询没有准备的对象，negative 为缺参、空参数或额外字段，declared-only 使用契约成功示例检查实际拒绝，epoch-check 对临时 daemon 给出不匹配的代次，bootstrap-only 仅测未登录拒绝，stream 为订阅尝试。RESULT 表示拿到结果，仍要单独验证业务结果、持久化与重启。NA 为无 HTTP 映射，NOT_RUN 为此阶段未发请求。
- 复核入口包括 `uv run python scripts/verify/check_cli_help_inventory.py`、`uv run python scripts/verify/dump_daemon_openapi.py --check`、`npm --prefix gui run client:reference:check`。这些命令只检查静态产物。运行浏览器前须按仓库规范构建本版原生引擎和 GUI，使用隔离账号与临时 HOME。真实服务安装、外部账号、云端及跨物理机不在这张表的实测范围。
