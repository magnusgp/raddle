# ADR-0013: Resume the saved screen, browse stats, run another round

Status: accepted for v0.9.0.

## Context

Resume restored the provider's conversation ID and then sent a new turn. The
agent re-explained the state and the Raddle workflow started again. A person who
quit at an approval got a new question instead of the old one.

## Decision

**Save the screen.** Each checkpoint writes `screen` into the receipt (schema 3):

- `decision`: the shown reply, whether it is final, the turn, the step
  (`target`, `plan`, `adoption` or `result`, counted from the approvals given to
  the workload) and the pinned question.
- `options`: the workload options as offered.
- `turn`: the message in flight, the project snapshot taken when the turn began,
  and whether it starts a workload.
- `summary`: the session finished.

The receipt also holds the latest replies, the queue, results, round numbers and
the agent time.

**Reopen without a turn.** A `decision`, `options` or `summary` screen is painted
from the receipt. Nothing reaches the provider until the person answers.

**Interrupted turns.** Raddle cannot reattach to a provider turn (Claude Code and
Codex expose no such call). It compares the saved snapshot with the project now,
tells the person which files changed, and sends one message on request. That
message repeats the user's last message as already sent, lists the changed files
and tells the agent not to apply a change twice.

**Safe retries.** The receipt is written to a temporary file and renamed. The
queue advances in memory and is saved once, together with the next screen, so a
crash leaves either the old decision or the new turn. `close_item` ignores a
workload that is not running. A decision that was reopened is answered once.

**Old receipts.** Without `screen`, a finished receipt with a queue reopens its
summary. Other receipts show what was restored and ask: continue with one turn,
open the summary, or cancel.

**Agent time.** The terminal adds the time of each interval of a turn that was not
spent waiting for the person (permission asks, the stop dialog). It uses a
monotonic clock. The value is written at checkpoints and frozen before the summary.
Receipts before v0.9.0 have wall time only, so a resumed old session counts from
the resume.

**Stats view.** `statsview.py` reads the groups that `stats.collect` builds. It
never combines results with other inputs or timing scopes and never multiplies
speedups. Bars and plots appear only for runs with a baseline and a candidate.

**Another round.** The summary reopens a chosen workload in the same session.
`Item.round` counts rounds and results keep their number. The new baseline is the
project as it is. Forge's `next_loop` stays tied to a packaged parent artifact: it
binds the new campaign to the verified winner by hash. Without an artifact the
round starts a fresh campaign. Raddle does not weaken that rule.

**Advisor.** Raddle reads only `advisorModel` from Claude Code's settings, in
Claude Code's order. The value is shown on screen and kept out of receipts.

## Consequences

- Receipts grow by the replies (40 at most, 30,000 characters each).
- The agent's own history is still the provider's. Raddle restores only what the
  person saw.
- Windows is unverified.
