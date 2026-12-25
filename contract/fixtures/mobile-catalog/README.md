# Mobile catalog samples

Two samples, checked by `tests/daemon/mobile/paired/test_shared_samples.py`:

- `paired/`: the `methods` and `catalogDigest` of a `hello-ok` that negotiated
  `method-metadata-v1` and `server-stream`, with every method ready. The daemon and the phone
  client must compute each `revision` and the `catalogDigest` from the entries as they stand.
- `legacy/`: the exact frames a phone without `method-metadata-v1` receives. The daemon version is
  replaced by `VERSION`.

Each sample is split by name into files small enough for GitHub to show their difference. Together
the files are the sample. `PARTS` in `reissue.py` holds the first name of each file.

`paired/` follows the method declarations. Reissue it in the change that alters a published
method:

```sh
PYTHONPATH=src:. uv run python contract/fixtures/mobile-catalog/reissue.py paired --write
```

`legacy/` was issued by commit `891b26cf32`, before phones got the page's methods, and reissued on
`dev` without them: at `d54200b137`, when `daemon.subscribe` gained `groups`, and at `5e24ead6cc`,
when `daemon.status` gained the optional `network`. A difference means that an installed app gets
another answer. Reissue it only when that is the purpose of the change and the pull request says
so.
