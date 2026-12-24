# Changelog

## v0.10.0 (release candidate)

### Changed

- Open the README with the problem that Raddle solves and six short feature lines.
- Use the same plain description for the package on PyPI.

## v0.9.0 (2026-12-14)

This release includes the v0.8.0 candidate below. v0.8.0 was never tagged.

### Feat

- Resume reopens the saved screen. A saved target, plan or adoption approval returns as the same proposal and sends no turn. A finished session reopens its summary. An interrupted turn shows where it stopped and which files changed before you continue.
- Add an interactive Stats view to `raddle stats` and to the guide menu: a workload picker with search, a run history, a before/after bar and a history plot. Redirected output keeps the Markdown.
- Add "Run another round" to the summary. It keeps the session and the earlier results.
- Keep the latest replies in a browsable pane ("2 of 4"). Select a tool call by keyboard or click to read the whole command.
- Show "Agent time": active agent work, frozen on the summary and kept across a resume.
- Show the Claude Advisor setting from Claude Code's own settings, with an honest label when Raddle cannot confirm it. Skip the picker when the installed CLI has no Advisor option.
- Ask the agent for a short probe or a stated estimate before it offers workloads. A probe is never shown as the baseline.
- Rotate short phrases while the agent works.

### Changed

- Say "benchmark record" instead of "ledger". Show benchmarked results first, then agent-reported ones. Say "No comparable timing recorded" when there is none.
- Save receipts atomically. Receipts are schema 3. Older receipts stay readable.

## v0.8.0 (release candidate, never tagged)

### Feat

- Make `raddle` the entry point. It sets up the repo on first use and shows Start, Resume, Stats and Help after that.
- Add `raddle resume`, `raddle resume --last`, `raddle stats` and `raddle help`.
- Select one to four workloads. Raddle runs them in order, saves the queue and the state of each workload, and re-measures a baseline when an earlier workload changed files.
- Give each session a short name from its workload. The agent can refine it in the final report. The name is separate from the stable session ID.
- Add the *Raddle workflow* and *Agent tool permissions* as separate setup steps. Offer native Claude Auto and an optional Advisor when the installed Claude Code lists them. Show the mode that Claude Code reports.
- Show "The agent is working." with one to three moving dots only while the agent runs. Pin the agent's question above the buttons.
- Show results before token counts: baseline, candidate, speedup, timing scope, checks and adoption state. One result record feeds the summary, the report, `raddle stats` and the pull request text.
- Start pull requests with the change, the result, the checks and the steps to reproduce. End them with the installed Raddle version and revision.

### Fixed

- Read Forge ledgers whose timings are floats or in milliseconds or seconds. Before, the summary dropped the campaign and said the code was unchanged.
- Never say that files are unchanged because timing evidence is missing. Git decides, and outside Git Raddle says it cannot tell.
- Commit only the files that the session changed when opening a pull request.

### Removed

- Remove `raddle init`. `raddle` and `raddle start` set up the project.
- Remove `raddle start --resume`. Use `raddle resume`.

## v0.7.0 (2026-12-10)

### Feat

- Add a full-screen guided terminal session with a status bar, a tool-call sidebar, a scrollable Markdown report and arrow-key controls. `raddle start` lets you choose the agent, the project and the workload, and it asks for your approval at each gate.
- Run Claude Code or Codex one headless turn at a time and resume the same session for each answer.
- End each session with a summary of the baseline, each experiment, the speedup, the tokens, the tool calls and the time. Save a receipt in `.raddle/sessions/` without absolute paths or host names.
- Add `raddle start --direct` for the agent's own interactive session, `--agent` to choose the agent, and a JSON `--dry-run` preview of the first turn.
- Show Claude Code's permission asks in the terminal. You allow once, allow for the session or deny. Raddle never approves a permission ask on its own, not even in full auto.
- Choose the model and the effort in `raddle start`. Results vary with both.
- Add a full auto mode. Raddle answers the agent's approvals for the user. The agent plans, builds, validates and adopts in a loop until it finds no more improvements, then the session ends with the summary. Esc stops it. A loop cap of 20 turns applies.
- Offer "Save report to a file" and "Create a pull request" from the summary. Raddle acts only on that choice.
- Add `raddle start --resume` to continue a saved or finished session. Raddle saves its receipt after every turn.
- Ring the terminal bell and send a desktop notice when the session needs you.
- Show the model and the effort in the sidebar. Label the final decision "Run another loop" and "Wrap up".
- Install the skill from `raddle start` when the project does not have it yet.
- Add a README animation that is drawn from the screens of a guided session. Rebuild it with `task media`.
- Add community files: code of conduct, support guide, issue forms, code owners, citation file, release workflow with build provenance and an OpenSSF Scorecard workflow.
- Add package classifiers and project URLs.

### Changed

- `raddle start` no longer needs `raddle init` first. Direct mode still does.
- Strip terminal control sequences from agent text before display.
- Wrap long rows on the summary screen instead of cutting them off.
- Show input and output tokens in the sidebar. Cached tokens no longer inflate the count.
- Render inline code inside bold text in the agent's report.

### Changed dependencies

- Update the build backend (uv-build 0.13.0), ruff 0.17, mypy 2.4, commitizen 4.20, numpy 2.5.5 and the setup-uv action.

### Fix

- Update the external-workload example documentation to the current wheel name.

## v0.6.0 (2026-10-08)

### Feat

- Add guided local agent setup, safe project launch configuration and interactive runtime launch.
- Add read-only general and approved-workload preflight with JSON reports and explicit unchecked requirements.
- Use capability-aware approval choices and concise onboarding over unchanged Forge contracts.
- Preserve skill-only setup and refuse modified skill replacement; document supported interfaces and routing limitations.

## v0.5.0 (2026-10-06)

### Feat

- Support explicit user-approved acceleration loops with fresh baselines, profiles, plans and budgets.
- Preserve the original correctness reference and approved target across loops.
- Record parent campaign/artifact and adopted source lineage in independent Forge ledgers without migrating historical contracts.
- Finish the bundled skill with reviewed adoption, apply/verify and a next-loop offer that stops for user opt-in.
- Add a focused two-loop fixture with real artifact validation and readback.

## v0.4.0 (2026-10-01)

### Feat

- Add validated Accelerator artifacts and external workload artifact contracts.
- Add generic Forge campaign coordination and historical ledger compatibility.

### Fix

- Reject a missing external reference result with a runtime error.
- Read historical artifact wheels against their recorded Raddle version.
