# E2E-006: Pi, Codex and Claude start, answer and go on

Each program runs in a terminal of the isolated daemon and reaches its model
through an isolated Magpie.

## Preconditions

- The real `pi`, `codex` and `claude` executables are on `PATH`. A missing one
  is `BLOCKED` for that program only.
- `MOBE_E2E_MAGPIE` names the Magpie executable under test. The runner starts
  its own copy with its own settings and never looks for one on `PATH`.
- [REAL ENV] `DEEPSEEK_API_KEY` holds a DeepSeek key; all three programs use
  `deepseek-flash`. The key goes to the isolated Magpie on standard input and
  is removed from the environment of the daemon and the Agents. Without it the
  run is `BLOCKED`. No Claude or ChatGPT account is used.
- `--scripted-model` answers from a script instead and needs no key. It proves
  the wiring, not that a real model can do the task.
- The pinned `hc` version on `PATH` is copied into the test home. Without it
  the daemon downloads its own.
- `MOBE_HOME`, `HARNESS_STATE_DIR` and `HOME` are disposable. The production
  daemon socket is never used.

## Steps

For Pi, then Codex, then Claude:

1. Create the Agent, save its program and model with `mobe agent model
   configure`, and start it with `mobe agent start`. Pi starts with `--approve`
   in a Git project that holds a test skill in `.pi/skills`.
2. Read the running program from the daemon and the saved start settings.
3. Send a message with a new word and wait for the reply that the program gives
   with `harness_reply`. Acknowledge it.
4. Stop and start the daemon, and wait until the program runs.
5. Compare the session, then send a second message and wait for its reply.
6. Pi only: check that the test skill was loaded. A real model is asked for the
   check word that only this run's copy of the skill has. With the scripted
   model, the word must be in what Pi sent to the model.

## Assertions

- The program is running and the daemon reports its process.
- Nickname, folder, arguments and the model connection are saved exactly, and
  the Agent is saved as a terminal Agent.
- Every message gets exactly one reply, made by the program itself, with the
  word that was asked for.
- After a daemon restart the program runs, keeps its session and answers again.
  The process number is printed and may stay the same, because the terminal
  does not end with the daemon.
- Pi has the skill of its project.
- Every line and the summary is `PASS`, `FAIL` or `BLOCKED`. The exit code is
  0, 1 or 2.

Run:

```sh
uv run python contract/e2e/run-resident-providers.py
uv run python contract/e2e/run-resident-providers.py --scripted-model
```
