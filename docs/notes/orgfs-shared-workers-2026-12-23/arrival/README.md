# 同步队首等待实验（#2017）

评审在 `4c41b31416` 上用五个空间和三台模拟设备控制回复顺序。`S/P` 表示空间 S 向设备 P 同步。脚本保留真实文件、计划同步和传输会话，模拟合法无差量应答。相对评审原脚本，改用仓库相对路径，共用测试准备代码，另加取消队首对照。未启动 daemon，未访问外网。

## 复跑

从仓库根目录用 Bash 执行。沿用[两池实验](../pools/README.md)的环境和 native 模块。三项各用独立进程和临时目录。最后一项需要等待模拟设备超时，时间随运行而变。

```bash
set -eu
D=docs/notes/orgfs-shared-workers-2026-12-23/arrival
run_orgfs_arrival() (
    T=$(mktemp -d "${TMPDIR:-${PWD}}/$1.XXXXXX")
    trap 'rm -rf "${T:?}"' EXIT
    mkdir "$T/home"
    env -i PATH="$PATH" HOME="$T" TMPDIR="$T" UV_CACHE_DIR="$T/uv" \
      MOBE_HOME="$T/home" MOBE_NETWORK_ISOLATED=1 MOBE_PEER_DISCOVERY=0 \
      uv run --offline --no-sync python -I -B -u "$D/$2.py"
)
run_orgfs_arrival rg meshfair
run_orgfs_arrival rg protect
run_orgfs_arrival .o3 finite
```

## 评审记录与复跑

评审目录留有三份脚本和报告，未单独保存原始标准输出。下列评审值摘自报告。[原始输出](rerun.txt)来自本次从仓库复跑，按上面三条命令依次排列。

- [meshfair.py](meshfair.py) 先让 A/P 和 B/P 占满设备 P 的名额，再排 S/P 和 S/Q。S/Q 先跑。每次释放 P 的一个名额时保持 S 忙，每次释放 S 时保持 P 满。20 轮后共完成 40 次查询，S/P 仍在队首。停止补入后共 44 次应答，队列清空。两次实验一致。输出中的 `AttributeError` 是额外的预期对照。注入供应方探测资格后，旧原型按 `__name__` 判断任务，无法识别 `partial`，留下待处理项。脚本断言并清掉该项。
- [protect.py](protect.py) 只改取任务的条件。S 忙时，C/P 不能拿走 P 的最后一个空位，不相关的任务仍能运行。S/Q 结束后 S/P 先于 C/P 和 S/R 启动，共 6 次应答。两次实验一致。复跑另测直接从池中取消 S/P，S/Q 和 B/P 都没结束时 C/P 已能启动。此项只验证选取条件解除，未测产品删除流程或探测资格归还。
- [finite.py](finite.py) 借用 [原计时脚本](../probe.py) 的定义，临时给选取循环加条件。16 个共享空间另加一个独立空间。`cap2` 仅限额并跳过忙设备，`protect` 再给全队最早一项留名额。各组均有 17 次健康应答。下表每格来自单次运行，单位为毫秒。耗时差不能作为稳定开销或等待上限。

| 运行 | 仅限额并跳过（共享最慢） | 再留名额（共享最慢） | 仅限额并跳过（独立） | 再留名额（独立） |
|---|---:|---:|---:|---:|
| 评审 | 4273.620 | 4275.189 | 0.553 | 0.647 |
| 复跑 | 4275.632 | 4280.309 | 0.634 | 0.601 |

[设计](../../../design/orgfs-shared-workers-2026-12-23.md)表格沿用原有调度样本，仅末列新增评审结果。原 16 空间限额样本为 4273.504 ms，和本次评审的 4273.620 ms 按秒保留三位小数都为 4.274。
