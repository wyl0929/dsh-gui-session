# dsh-gui-session

[中文说明](README.zh.md) · MIT

A **DSH skill** that creates and drives **visible GUI sessions** from the command line.

Two things it does, with one script:

1. **Create a session in a workspace** — the session lands in that workspace's group in the
   `dsh web` sidebar, not in "ungrouped", and can start with a prompt.
2. **Talk to an existing session** — wake it, continue it, or steer it mid-turn, so sessions can
   hand work to each other.

```bash
# create a session in the current workspace, immediately running a task
python3 scripts/dsh_session.py --title "nightly regression" \
  --command "run tests/ and paste the first 20 failures" --expect "OK"

# wake an existing session
python3 scripts/dsh_session.py --session session-xxxx --command "summarize your progress"

# steer a session that is in the middle of a long task
python3 scripts/dsh_session.py --session session-xxxx --mode steer \
  --command "stop the remaining steps and reply STEERED-OK"

# pick provider / model / reasoning effort
python3 scripts/dsh_session.py --title "astra" \
  --provider openai-codex --model gpt-6.3-astra --effort medium --command "hi"

python3 scripts/dsh_session.py --list-models      # what is available
python3 scripts/dsh_session.py --list-workspaces  # which workspaces exist
```

## Why this exists

`dsh headless "<task>"` runs an agent headlessly, but its session has only a `cwd`: it carries no
`workspaceId`, so the workspace registry never records it and the GUI files it under **ungrouped**.
The only thing that produces a properly grouped, GUI-visible session is `dsh web`'s own
`session/create` call with a `workspaceId` — which the web UI makes from the browser.

This skill makes that same call from the CLI, and also exposes `session/prompt`, which is the only
way to make *another* GUI session move (DSH has no native session-to-session channel).

How it works, the RPC wire format, and the failure modes are documented in
[`references/protocol.md`](references/protocol.md); the session-to-session semantics (and the A/B
experiment behind the `queue` vs `steer` distinction) are in
[`references/inter-session.md`](references/inter-session.md).

## ⚠️ Security model — read this first

`dsh web` protects `/api/*` with a process launch token that is exchanged for a signed cookie. This
skill **mints that cookie itself**, using the persistent signing secret stored in
`~/.dsh/.credentials.yaml` (`client-connection/browser-session`). In effect it acts **as your
browser**, against the `dsh web` instance running on your machine.

What that means:

- It **bypasses the application-layer auth**. It does **not** bypass any OS-level sandbox.
- It is meant for **localhost, your own user account, your own workspaces**.
- Any process that can read `~/.dsh/.credentials.yaml` can already do this; the skill just makes it
  convenient.
- Messages injected into another session arrive as `source.kind: "user"` — **indistinguishable from
  something you typed**. Always prefix injected text with its origin (e.g. `[from session foo]`).
  Do not use it to impersonate a human.

If you want a supported, auditable integration path instead, look at the `dsh-webhook` plugin (event
→ workspace session). This skill is the immediate, local-only alternative.

## Requirements

| Requirement | Notes |
|---|---|
| `dsh web` running | The script discovers the port from the process command line, or pass `--port` |
| Python 3.10+ | Uses `X \| None` annotations |
| `PyYAML` | `pip install pyyaml` |
| `zstd` CLI *(optional)* | Only needed by `--expect` / transcript verification |

## Install

Skills are discovered from a directory of `<name>/SKILL.md` bundles. Copy (or symlink) this
repository into your skills root, and keep the script executable:

```bash
git clone https://github.com/wyl0929/dsh-gui-session.git ~/dsh-gui-session
ln -s ~/dsh-gui-session ~/.agents/skills/gui-session   # adjust to your skills root
chmod +x ~/dsh-gui-session/scripts/dsh_session.py
```

Then ask your agent to "start a GUI session", or run the script directly as shown above.

## Command reference

| Flag | Meaning |
|---|---|
| `--command / -c` | Message to deliver. Omit to create an empty session |
| `--session <id>` | Reuse an existing session instead of creating one |
| `--mode queue\|steer` | Delivery semantics, see below. Default `queue` |
| `--title / -t` | Session title (create or rename) |
| `--workspace / -w` | Workspace path / id / title. Default: the current `cwd` |
| `--provider`, `--model`, `--effort` | Model route and reasoning effort; must be given together for provider/model |
| `--expect <text>` | Block until `<text>` appears in the transcript; exit 5 on timeout |
| `--wait <seconds>` | Wait for transcript growth instead of a specific text |
| `--preset <name>` | Agent preset |
| `--register` | Register an unregistered `cwd` as a workspace (creates one) |
| `--list-models`, `--list-workspaces`, `--json` | Inspect / machine-readable output |

### `queue` vs `steer`

DSH keeps two pending lists per agent. `session/prompt` can target either:

| Mode | Lands in | Processed at | Interrupts the running tool call? |
|---|---|---|---|
| `queue` (default) | `next-turn` | after the current turn ends → new turn | no |
| `steer` | `next-step` | next step boundary of the **current** turn | **no** |

Measured behaviour: with `sleep 20` tool calls in flight, a `steer` sent at `02:04:33` was consumed
at `02:04:46` — right after the in-flight call returned — and the agent dropped the remaining steps.
`steer` changes *direction*; it does not save *time*. To actually stop work, abort it.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | OK |
| 2 | Bad arguments (e.g. `--provider` without `--model`) |
| 3 | Target workspace / session not registered |
| 4 | Session created but not attached to the workspace group |
| 5 | `--expect` text never appeared |

## Layout

```
SKILL.md                    # agent-facing action list (the skill proper)
references/protocol.md      # RPC wire format, descriptors, auth, pitfalls
references/inter-session.md # session-to-session semantics + experiment data
scripts/dsh_session.py      # the CLI (single file, stdlib + PyYAML)
```

## Compatibility

The script targets the **internal** HTTP API of `dsh web` (`POST /api/<endpoint>`). It was verified
against DSH as of 2026-12; endpoint names, argument shapes, and the cookie format are internal and
may change without notice. If a release breaks it, `references/protocol.md` documents how to
re-derive the calls from the installed packages.

## License

MIT — see [LICENSE](LICENSE).
