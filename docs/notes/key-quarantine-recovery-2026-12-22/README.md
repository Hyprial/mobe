# 误判一次后两种用户密钥的结果

2026-12-22 · #1938 · 为[设计](../../design/key-quarantine-recovery-2026-12-22.md)第 1 节提供依据

在空的临时目录中直接调用两种密钥存储，机器指纹由脚本给出：先用 A 创建，再用 B 读一次（模拟误判），最后回到 A。没有启动 daemon，没有读取真实 home。macOS arm64，基线 `2b5063aeb3a`；Linux x86_64 上由审查者用同一脚本复跑，结果相同。

```text
encryption: created on A local x25519:c36f43c850585
encryption: read once as B quarantined x25519:c36f43c850585
encryption: private key still stored: True
encryption: back on A, status quarantined x25519:c36f43c850585
encryption: back on A, ensure refused USER_KEY_QUARANTINED
encryption: archived private key: []
signing: created on A unbound ed25519:19238d672384
signing: read once as B quarantined ed25519:19238d672384
signing: private key still stored: True
signing: back on A, status quarantined ed25519:19238d672384
signing: back on A, ensure unbound ed25519:9ede0e8eceaa
signing: archived private key: [False]
```

- 加密密钥：私钥一直在，但回到 A 后仍被拒绝。
- 签名密钥：回到 A 后的 `ensure` 生成了另一把密钥，归档中没有私钥。

脚本，参数是一个空目录：

```python
import json, sys
from pathlib import Path
from mobe.identity import EncryptionKey, UserKey
root = Path(sys.argv[1]).resolve()
A, B = "a" * 64, "b" * 64
def enc(fp): return EncryptionKey.Store(state_dir=root, kind="user", subject="sub", device_uid="c" * 32, fingerprint=fp)
def sig(fp): return UserKey.Store(state_dir=root, owner="alice", subject="sub", device_uid="c" * 32, fingerprint=fp)
def run(label, call):
    try: value = call(); print(label, value["state"], value["keyId"][:20])
    except UserKey.Error as error: print(label, "refused", error.code)
def private(store): return "privateKey" in json.loads((store.root / "key.json").read_text())
for name, make in (("encryption", enc), ("signing", sig)):
    run(f"{name}: created on A", make(A).ensure)
    run(f"{name}: read once as B", make(B).status)
    print(f"{name}: private key still stored:", private(make(A)))
    run(f"{name}: back on A, status", make(A).status)
    run(f"{name}: back on A, ensure", make(A).ensure)
    print(f"{name}: archived private key:", [("privateKey" in json.loads(p.read_text())) for p in (make(A).root / "quarantine").glob("*.json")])
```
