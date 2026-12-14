# ADR-0011: Guided session owned by Raddle

Status: Accepted. It replaces the launch and approval parts of ADR-0010 for
`raddle start`. The rest of ADR-0010 stays in force.

## Context

In v0.6.0, `raddle start` handed the terminal to the agent. The agent ended its
turn at each approval gate and gave the turn back with no prompt. Users did not
know what to type. Raddle could not report tokens, tool calls or results.

## Decision

`raddle start` runs a guided session in the terminal. Raddle owns four things:

1. **Setup.** The user chooses the agent, confirms the project, chooses
   "inspect" or "describe a workload", picks the model and the effort, and picks
   the mode. Raddle shows what the agent may do.
2. **Turns.** Raddle runs the agent headless, one turn at a time. It resumes the
   same session for each answer. Claude Code runs `-p --output-format stream-json`.
   Codex runs `exec --json`. The prompt goes to stdin, not to argv.
3. **Gates.** The user answers each gate in Raddle: approve, request changes or
   ask, decline, or finish. The agent never decides that a gate is passed.
   In full auto Raddle answers for the user, including adoption into the working
   tree. The agent ends a turn with `RADDLE: continue`, `RADDLE: finished` or
   `RADDLE: blocked`. Raddle sends "Continue." or "Approve." until `finished`,
   which goes to the summary. `blocked`, a stop (Esc) or 20 loops return control
   to the user. Commits, pushes and pull requests never happen without the
   user choosing them in the summary.
4. **Summary.** Raddle reads the Forge ledger and the runtime's usage events.
   It shows the baseline, each experiment, the speedup, the tokens, the tool
   calls and the time. It saves a receipt without absolute paths or host names.
5. **Resume.** Raddle saves a receipt after every turn, with the agent session
   id. `raddle resume` continues it (v0.8.0; it was `raddle start --resume`).

`raddle start --direct` keeps the v0.6.0 behavior: the agent's own interactive
session. Use it as an escape hatch. `raddle start --dry-run` prints the first
turn's argument array as JSON and starts nothing.

## Consequences

- Authentication and subscription stay with the agent. Raddle reads no
  credentials. Backend routing stays unsupported.
- Claude Code runs with `acceptEdits` and a fixed allowlist of tools
  (`CLAUDE_ALLOWED_TOOLS`). A tool outside the list is denied. Codex runs with
  `sandbox_mode="workspace-write"`. Raddle never uses a bypass flag.
- Raddle asks the agent to create worktrees under `.raddle/worktrees/` so they
  stay inside the project and the sandbox. Raddle adds `.raddle/` to
  `.git/info/exclude`. It does not edit tracked files.
- Text from the agent is stripped of terminal control sequences before display.
- Raddle finds results by reading ledgers in the project and its Git worktrees.
  It does not trust a path that the agent reports.
- Forge and artifact schemas do not change. No migration is needed.
- Tokens and tools come from runtime events. A runtime that reports less shows
  less. Codex reports no cost.

## Full-screen interface and permission asks

The session runs in a full-screen terminal interface (`raddle.ui`, standard-library
`curses`). A top bar shows the agent and its status. A sidebar shows session
numbers and the agent's recent tool calls. The main pane shows the agent's report,
rendered from Markdown (`raddle.markdown`) and scrollable with the arrow keys.
Buttons at the bottom take the decision. Setup uses the same keys.

Claude Code can send every permission decision to an MCP tool
(`--permission-prompt-tool`). Raddle starts a small MCP server for each turn
(`raddle.permission`). The server forwards each ask over a private Unix socket (a
0700 directory and a random token) to the interface. The user answers once, for
the session, or denies. Raddle never approves a permission ask on its own, not even in full auto. A denial goes back to
the agent as a message. Codex has no such hook in headless mode, so it keeps its
sandbox and cannot ask during a turn.

## Verification limits

Claude Code was verified through a complete session: target, plan, build,
validation, benchmark, artifact and adoption gates. Codex was verified for
session start, resume and usage events only. A complete Codex session is not yet
verified.
