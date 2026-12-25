# 组织空间保留了本机内容，但没有打开

适用于这条提示：

> local data was kept, but an unfinished join was found, so the space was not opened

意思是：上次加入这个空间时没有正常收尾，空间目录里留着「未完成」标记（文件 `join.pending`）。
目录里有本机写入的内容，所以 daemon 保留了它，没有改动，也没有打开。

## 1. 先试：再加入一次

让另一个成员的设备在线，然后运行：

```sh
mobe org fs space join <空间ID>
```

组织有两个空间：目录空间，和名字以 `-acl` 结尾的访问控制空间。两个都没有打开时，先加入目录空间，再加入
访问控制空间；提示里会按这个次序列出两条命令，照着运行即可：

```sh
mobe org fs space join <目录空间ID>
mobe org fs space join <访问控制空间ID>
```

访问控制空间名叫 `group-<目录空间ID>-acl` 时，中间那段就是目录空间的 ID。提示里没有列出命令时，请组织所有者
发一条邀请，再运行 `mobe org join <邀请链接>`。

仍是有效成员时，不需要新邀请。加入后本机内容还在，并会和其他成员同步。

报 `no-holder-online` 表示当前没有其他成员在线。能等就等对方上线再试，本机内容不会因为等待而丢失。

## 2. 最后办法：没有其他成员能上线

只有提示里写了本页（`orgfs-unfinished-join.md`）时，才能用这个办法。

**不能用的情况**：提示里没有写本页，或提示要求恢复缺失、损坏的文件。这时空间目录不完整。
删掉标记后，daemon 下次启动可能把**整个目录**当作没建好的空间删除。请保留目录，用备份恢复缺失的文件，
或等其他成员上线后按第 1 节做。

步骤：

1. 停止 daemon，并确认已停止：

   ```sh
   mobe daemon stop
   mobe daemon status
   ```

2. 备份整个空间目录。没有备份不要继续：

   ```sh
   STATE="${HARNESS_STATE_DIR:-${MOBE_HOME:-$HOME/.mobe}/state}"
   SPACE="<空间ID>"
   cp -Rp "$STATE/orgfs/spaces/$SPACE" "$HOME/mobe-space-backup-$SPACE"
   diff -r "$STATE/orgfs/spaces/$SPACE" "$HOME/mobe-space-backup-$SPACE" && echo "backup ok"
   ```

3. 看到 `backup ok` 后，只删标记这一个文件，不要动其他文件：

   ```sh
   rm "$STATE/orgfs/spaces/$SPACE/join.pending"
   ```

4. 启动 daemon：

   ```sh
   mobe daemon start
   ```

## 3. 确认内容还在

```sh
mobe org fs space list
mobe org fs ls <空间ID>
mobe org fs read <空间ID> <文件路径>
```

空间应出现在列表里，文件应能列出并读出。至少打开一个只在本机写过的文件。

空间没有出现，或缺少文件时：停止 daemon，不要再次启动，保留第 2 步的备份，并带上提示原文反馈。
确认内容无误，并且已经和其他成员同步之后，再删除备份。

这个办法不会恢复成员资格。已被移除的成员这样打开空间后，只能看到本机已有的内容，推送的改动会被其他成员拒绝。
