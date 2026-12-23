# OrgFS 共用工作线程的隔离实验（#2017）

2026-12-23。脚本在独立进程使用文件存储和 native actor，不启动 daemon，不访问外网。空间、设备与成员均为测试数据。实验分别替换 actor 和调度入口，未运行完整实现。生产节点空间数未知。

## 复跑

从仓库根目录执行。使用已安装测试依赖和 native 扩展的 Python 3.12 环境。每条命令有单独的临时目录，输出取 stdout。故障注入会在 stderr 产生 actor 事件。

```bash
set -eu
D=docs/notes/orgfs-shared-workers-2026-12-23
run_orgfs_probe() (
    script=$1
    shift
    T=$(mktemp -d "${TMPDIR:-${PWD}}/.o3.XXXXXX")
    trap 'rm -rf "${T:?}"' EXIT
    mkdir "$T/home"
    env -i PATH="$PATH" HOME="$T" TMPDIR="$T" UV_CACHE_DIR="$T/uv" \
      MOBE_HOME="$T/home" MOBE_NETWORK_ISOLATED=1 \
      uv run --offline --no-sync python -I -B -u "$D/$script" "$@"
)
run_orgfs_probe fault.py today
rc=0
run_orgfs_probe fault.py naive || rc=$?
test "$rc" = 1
run_orgfs_probe fault.py guard
run_orgfs_probe probe.py --fair
run_orgfs_probe probe.py --cap
run_orgfs_probe probe.py --fifo
run_orgfs_probe probe.py --network-cap
run_orgfs_probe probe.py --network
run_orgfs_probe probe.py
run_orgfs_probe probe.py
```

## 故障范围

[fault.py](fault.py) 和 [三组输出](fault.txt) 基于 `5d6065e23e9f8acdfa4816cf3150f77320632ac9`。先让同一空间连续发生仅新建写入冲突和 `pending.rename` 失败，检查原值和另两个空间的写后读。`healthy_pairs` 每次计一笔健康写入及其读回。再向该空间传入错误类型的内部消息，触发当前处理函数的 `TypeError`。这是独立注入的程序错误，普通写入错误不会触发它。

- `today` 用当前每空间 actor。另外单独创建 16 个没有工作队列的空闲串行 actor，在同一引擎上测进程操作系统线程差，停掉后复测。支持 macOS 和 Linux。
- `naive` 把所有空间的命令和完成通知交给一个原生 actor，沿用原处理函数。预期退出 1，必须同时看到 `FAIL healthy writes after shared quarantine=0/2`。其他异常退出不算复现。
- `guard` 只接收已有的命令和完成通知类型。另在一个空间的入队前检查中注入错误，返回现有的拒绝结果，检查无未结命令。健康空间写入执行中向公共处理函数注入一次未标空间的异常，核对代次增加、只执行一次。再让故障空间写盘和重建都失败，检查它单独停写。关闭并从相同目录重开，先核对健康空间旧值，再重复整组。保留原有每空间执行线程和重启回调，未验证换池后的关闭竞态、节点隔离时的在途结算或任意内部异常。

## 调度与等待

[probe.py](probe.py) 使用原有 `schedule_sync_from`、共享失败记录、重试、文件和传输授权层。模拟原生查询，沉默设备等满请求指定的超时，健康设备立即返回向量一致的合法空页。等待用真实时间。传输层有 4 条查询线程。先让沉默设备占满对应数量的线程再发起第二批请求。各组独立创建运行时。网络实验每格一轮，时间为毫秒，最大值只覆盖该样本。

- [同步完成](fairness.txt)（`--fair`、`--cap`、`--fifo`）。N 个空间同时有两台对端设备，另一个空间只接纳健康设备。先排 N 个慢同步，再从提交健康设备整批请求前计时，先提交独立空间，再提交全部共享空间，直到各自的计划同步任务返回。断言全部 N+1 次健康响应都被接纳并记入观察。`other_ms` 是独立空间，`shared_max_ms` 是共享空间最慢值。`today` 每空间一条同步线程，`sync4` 节点四条，`cap2` 在选择可运行任务时略过已占两条的设备，`fifo2` 则要求每个空间只能取队首。后两者都保证同一空间同时最多一个同步。这里没有传送正文或文件块。
- [网络等待中的本地写入](network.txt)（`--network`、`--network-cap`）。所有空间均先排慢同步，再各并发覆写 4096 字节，计 `write_text` 调用到返回，全部核对读回值。`single8` 让同空间写入等同步完成才可运行，`split8+4` 分开排队，`split-cap2` 再加每设备上限。`max_initial_ms` 只计写入前已发起查询的空间，`max_all_ms` 计全部。`attempts` 包含重试。
- [慢写](writes.txt)（无参数，两次）。在状态命令体之前卡住指定数量的线程，每个其余空间同时写一笔，各组共 12 轮。饱和对照单独记录 1 秒内完成数、放行后恢复数。卡 8 条的对照共 4 轮。保留原来的分发线程，只把命令体交给候选池。

公平性和限额后的写入使用上述 `5d6065e23e`。限额前的网络写入和慢写来自 O2a `bb1b8395d952facebe2e360c037afaa5456cf0ef`，这两个版本的 OrgFS、传输会话 actor、引擎和批量写入测试支持代码相同。脚本合并了各实验的入口。未测真实设备时延、持续负载或进程崩溃恢复。

## 实现时核对（2026-12-23）

以下是[两池设计](../../design/orgfs-shared-workers-2026-12-23.md)的实现提示。[线程与任务故障实验](pools/README.md)未覆盖这些关停场景。

- `__directory__` 创建空间时持有全局锁。给目录命令单独的排队键，关节点也要等它结清。原型把目录线程计入固定基线。
- 排队和取消都按空间实例区分。同一 ID 重开后，拒绝旧同步的迟到写入和回执。
- 加入回滚先等常驻同步退出，再执行 `abandon_join`。临时同步关闭超时要随待清理记录保留，关写入池前等回滚结束。
- 模拟 Tailnet 状态查询停滞，测 8 个空间同时接收时的本地写入。查询并发合并，失败不缓存。根据实测评估短暂缓存失败的收益和恢复延迟。
- 后台文件块拉取在块间和 `store.put` 前检查关停。已经开始的落盘仍须等完。取消排队任务与线程取走任务互斥，只有一方结清，按实际占用归还名额和探测资格。
- actor 隔离时逐项结清 `owner.deferred`，每笔已暂存的合批结果仍交给原调用方。
- `application/shutdown.py` 目前清掉运行时引用后只调用一次 `close`。明确由谁保留引用并重试。检出也要等执行线程、actor 和宿主退出后才算关闭，避免重试仅凭 `_closed` 提前成功。
