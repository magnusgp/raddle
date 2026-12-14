# ADR-0012: One entry point, a workload queue and one result record

Status: accepted for v0.8.0.

## Context

v0.7.0 split setup (`raddle init`) from the session (`raddle start`). The
session ran one workload. A field report showed an agent that reported an
accepted candidate and a Forge ledger at `.raddle/campaigns/loop1/forge.jsonl`.
The terminal showed no campaign and said the code was unchanged.

## Decisions

1. **`raddle` is the entry point.** It opens a guide. First use runs setup and
   starts a session. Later use shows Start, Resume, Stats and Help, and hides
   the entries that have nothing to show. `raddle init` and
   `raddle start --resume` are removed. `raddle resume` and `raddle resume --last`
   replace the second.
2. **Two approval settings, kept apart.** The *Raddle workflow* (review each
   step or full auto) decides who approves the target, the plan and adoption.
   The *agent tool permissions* decide what the agent may do without asking.
   Both appear on the setup screen, in the sidebar and in the receipt. Full auto
   no longer changes the Claude permission mode. Native Claude Auto is a choice
   in its own step. Raddle keeps its allowlist and its permission bridge in every
   mode, and reports the mode that Claude Code says it runs in.
3. **Capabilities come from the installed CLI.** Raddle reads `claude --help`
   for the permission modes and for an Advisor option. It offers only what it
   finds. Codex uses `-c sandbox_mode` and `-c approval_policy` on start and on
   resume, because `codex exec resume` has no `--sandbox` flag.
4. **A queue of one to four workloads.** The agent offers options in a fenced
   `raddle-workloads` block. The user selects several. Raddle runs them in order,
   saves the queue and each state in the receipt, and asks for a new baseline
   when an earlier workload changed files.
5. **One result record.** `raddle.results.Result` feeds the terminal summary,
   the saved report, `raddle stats` and the pull request text. Numbers from a
   Forge ledger beat numbers that the agent reports. Agent-reported numbers are
   labelled as such.
6. **Files are tracked on their own.** A Git snapshot at the start and the end
   decides "changed" and "unchanged". Missing timing evidence never produces
   "unchanged". Outside Git the answer is "cannot tell".
7. **Packaging stays optional for a first result.** `ForgeCampaign.next_loop`
   still requires a recorded parent artifact. The artifact ties the next
   campaign to the verified winner by hash. Without it, the agent starts a new
   independent campaign with a fresh baseline.
8. **The pull request names the build.** The footer links the installed version
   and revision, from the install record or a clean source checkout. It says
   "Accelerated and checked with" only when ledger evidence shows the reference
   check matched. Otherwise it says "Prepared with". An unknown revision is left
   out. A resumed session keeps the identity of the build that started it.

## Why the ledger reader missed the campaign

`summarize` required `baseline.median_ns` and each `benchmark.median_ns` to be
integers. Forge treats that evidence as opaque, so a workload that records float
nanoseconds, milliseconds or seconds produced a campaign that the reader dropped
silently. The summary then fell back to "No Forge campaign was recorded. Your code
is unchanged." The fix reads the median in ns, ms or s, as int or float. It falls
back to the `baseline_score` and `score` fields that Forge always writes. It reads
experiment records under any event name. Packaging had nothing to do with it:
`forge-artifact` only sets a flag.

## Consequences

- Receipts have schema 2. Old receipts stay readable. A name is derived for them.
- A session has three IDs: the stable Raddle session ID (the file name), the
  provider conversation ID (latest and original), and the display name.
- Stats group by workload name, case identity and timing scope. Nothing is
  multiplied across sessions, and a resumed session counts once.
