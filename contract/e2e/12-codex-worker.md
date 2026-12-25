# E2E-012: Codex starts, answers and goes on in the same session

E2E-006 asks Pi, Codex and Claude the same questions. This scenario adds what is
special to Codex: the arguments mobe starts it with, and its own session file.

## Preconditions

- The real `codex` executable is on `PATH`.
- `MOBE_E2E_MAGPIE` names the Magpie executable under test.
- [REAL ENV] `DEEPSEEK_API_KEY` holds a DeepSeek key for `deepseek-flash`.
  Without it the run is `BLOCKED`; `--scripted-model` needs no key.
- `MOBE_HOME`, `HARNESS_STATE_DIR` and `HOME` are disposable. Codex keeps its
  sessions in the test home; no real Codex folder is read or written.

## Steps

1. Create the Agent, save program and model, and start it with
   `mobe agent start codex`. No approval or sandbox argument is given.
2. Read the running program from the daemon, its command line and the saved
   start settings.
3. Send a message with a new word, wait for the `harness_reply` and acknowledge
   it.
4. Stop and start the daemon, and wait until Codex runs.
5. Compare the session, send a second message and wait for its reply.
6. Find the Codex session file whose name has the saved session, and look for
   both words in it.

## Assertions

- Codex runs with `--ask-for-approval on-request`, `--sandbox workspace-write`,
  `approvals_reviewer="auto_review"` and `--no-alt-screen`.
- Nickname, folder, arguments and the model connection are saved exactly, and
  the Agent is saved as a terminal Agent.
- Every message gets exactly one reply, made by Codex itself.
- After a daemon restart Codex runs, keeps its session and answers again. The
  process number is printed and may stay the same.
- One Codex session file holds the messages from before and after the restart.
- Every line and the summary is `PASS`, `FAIL` or `BLOCKED`. The exit code is
  0, 1 or 2.

Run:

```sh
uv run python contract/e2e/run-codex-worker.py
uv run python contract/e2e/run-codex-worker.py --scripted-model
```
