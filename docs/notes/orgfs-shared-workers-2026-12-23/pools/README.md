# 每空间一个状态 actor 的两池实验（#2017）

2026-12-23。[脚本](pools.py)和[原始输出](results.txt)对应[修订设计](../../../design/orgfs-shared-workers-2026-12-23.md)。上级目录的故障实验保留作历史对照。未启 daemon，没有外部网络。

## 实测范围

- Python 3.12，macOS。Python 代码取 `1c1239a40713904cdb8fe3f0d58877e5e468c83d`，已安装的 native 模块取 `5d6065e23e9f8acdfa4816cf3150f77320632ac9`。核对了模块字节与构建记录，以及两次提交的 Cargo 输入摘要。输出依次列模块、构建输入、当前源码的摘要前 12 位。两个版本的 OrgFS 相同，后者的 native 模块早于停止与迟到失败的修复。两组共用同一模块。实验没有覆盖该修复。
- 每行独立进程。`today` 保留原有执行线程。`split` 保留每空间原生 actor 和状态命令、结果确认路径，构造状态执行队列时禁用专属线程，按项交给写入池。将尚未启动的两个单空间执行器替换成池的入口。实验用显示名定位状态队列，先断言前缀无碰撞，池按完整空间 ID 排队。
- 空间创建并绑定传输后，确认尚无这些空间的状态 actor，记下进程系统线程数。每空间写入 4 KiB 并读回，经接收入口交付一条向量已覆盖的合法元数据公告，再通过传输会话发起计划同步。两台模拟设备交替分配给各空间，返回无需更新的合法答复。核对接收完成、对端记录、每空间恰一次答复和同步观测。首批最多 8 次接收、4 次查询分别在屏障处会合，在 `split` 中确认两池并发峰值和每台设备同时最多 2 项。没有模拟远端内容落盘。
- 队列空闲后再读系统线程数，增量与独立 actor 数加实存工作线程数逐项核对。基线含目录、传输等固定开销，未开检出。`after close delta` 比较整个实验前后。只验证空闲关闭，未测带在途请求的关闭、删除、重开、回调和合批竞态。
- 在 8 个空间完成上述工作后，给同一个空间直接投递会抛错的池任务。`red-write` 和 `red-sync` 让异常逃出循环，检查原线程全部退出、还剩一项无人执行，专用退出码为 3。其他错误退出不算复现。`green` 沿用这两个测试，在任务边界捕获异常，核对所有错误的空间、逐项结果和名额释放。每组故障后另两个空间写入新值、读回、接收公告并完成同步，再核对全部原线程对象仍存活。故障注入测试的是池的最外层，未改变存储错误的处理。

## 复跑

使用已安装测试依赖和带构建记录的 native 模块，在仓库根目录用 Bash 执行。系统线程总数可随环境变化。

```bash
set -eu
D=docs/notes/orgfs-shared-workers-2026-12-23/pools
run_orgfs_pools() (
    T=$(mktemp -d "${TMPDIR:-${PWD}}/rg.XXXXXX")
    trap 'rm -rf "${T:?}"' EXIT
    mkdir "$T/home"
    env -i PATH="$PATH" HOME="$T" TMPDIR="$T" UV_CACHE_DIR="$T/uv" \
      MOBE_HOME="$T/home" MOBE_NETWORK_ISOLATED=1 \
      uv run --offline --no-sync python -I -B -u "$D/pools.py" "$@"
)
for model in red-write red-sync; do
    rc=0
    run_orgfs_pools "$model" 8 || rc=$?
    printf 'exit %d\n' "$rc"
    test "$rc" = 3
done
run_orgfs_pools green 8
for n in 1 16 100; do
    run_orgfs_pools today "$n"
    run_orgfs_pools split "$n"
done
```
