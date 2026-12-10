# UC11 接收设备交接与原回执恢复

2026-12-08，提交 `0e2e1a81a18867036cdef0bc8707202877d70169`。云端普通测试账号运行旧接收设备，开发机运行新接收设备。双方各有独立临时 home，通过 SSH 环回端口转发传输 Zenoh 请求。云端源码包 SHA-256 为 `25a0e8ee19740cf4189653dc03a790720f9299fd4abd36b0e268f6f7e63f60c7`。

`scripts/verify/user_cell_device_handoff.py --require-two-hosts` 确认两台主机不同。旧设备共执行两次适配器推送，新设备一次。响应丢失后重试取回原回执 `posted-1`。第二项操作结果未知时交接受阻，恢复原回执 `posted-2` 后才完成交接。接收设备切换后，旧设备拒绝新操作。观测到的网络请求依次为 `push, receipt, push, push, receipt, receipt, push`。

设备批准输入和适配器由夹具提供。真实外部 IM 缺少授权测试租户。
