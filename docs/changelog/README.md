# 未发布的变更条目

每个面向用户的 PR 在 `next/` 下新增一个文件，不再改根目录 CHANGELOG.md，这样 PR 之间不会互相冲突。

- 文件名：`<名称>.<类型>.md`，名称用小写字母、数字和连字符，建议带议题号；类型为 `added`、`changed`、`fixed`、`removed`。例：`1941-flush-directory.fixed.md`。
- 内容：一行或几行以 `- ` 开头的条目，写给用户看，末尾带 PR 号。
- 写法略有出入也能汇总，例如名称用大写、条目不带 `- `；但类型必须是上面四种之一，文件里不要写标题。
- 已写在 `## [Next]` 下的条目仍然有效。因 CHANGELOG.md 冲突而需要重推时，把自己那行移到这里，CHANGELOG.md 恢复成 dev 的内容。

在仓库根目录运行，查看所有未发布的条目：

```sh
uv run --no-project --python 3.12 python scripts/release/changelog_fragments.py preview
```

准备发版时运行 `assemble <版本>`：`[Next]` 改为该版本的一节，并入全部片段后删除片段。之后又有片段进来，可再运行一次。
