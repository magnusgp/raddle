"""A fake Claude Code that speaks the real stream-json protocol.

Each turn follows a plan from ``FAKE_PLAN`` (a JSON list, one entry per turn;
the last entry repeats). An entry may set ``text``, ``write`` (a file to create
in the working directory), ``ledger`` (a Forge ledger to write) and ``mode``
(the permission mode to report) and ``command`` (the Bash command to
show). ``FAKE_ADVISOR=1`` makes ``--help`` list an Advisor option.
``FAKE_FAIL`` makes every call fail with that message.
"""

FAKE = r'''#!/usr/bin/env python3
import json, os, sys

HELP = """Usage: claude [options]
  --effort <level>        Effort level
  --model <model>         Model
  --permission-mode <mode>  Permission mode to use for the session
                          (choices: "acceptEdits", "auto", "bypassPermissions",
                          "manual", "dontAsk", "plan")
"""
if "--help" in sys.argv:
    extra = "  --advisor <model>       Advisor model\n"
    print(HELP + (extra if os.environ.get("FAKE_ADVISOR") else ""))
    raise SystemExit(0)

log = os.environ["FAKE_LOG"]
prompt = sys.stdin.read()
with open(log, "a") as stream:
    stream.write(json.dumps({"argv": sys.argv[1:], "prompt": prompt}) + "\n")
turn = sum(1 for _ in open(log))
if os.environ.get("FAKE_FAIL"):
    print(json.dumps({"type": "result", "is_error": True, "session_id": "sess-1",
                      "result": os.environ["FAKE_FAIL"], "usage": {}}))
    raise SystemExit(1)
plan = json.loads(os.environ.get("FAKE_PLAN", "[]"))
step = plan[min(turn, len(plan)) - 1] if plan else {}
argv = sys.argv
flag = "--permission-mode"
requested = argv[argv.index(flag) + 1] if flag in argv else ""
init = {"type": "system", "subtype": "init", "session_id": "sess-1"}
mode = step.get("mode", requested)
if mode:
    init["permissionMode"] = mode
print(json.dumps(init))
print(json.dumps({"type": "assistant", "message": {"content": [
    {"type": "tool_use", "name": "Bash",
     "input": {"command": step.get("command", "uv run x")}}]}}))
if step.get("write"):
    with open(step["write"], "w") as out:
        out.write("changed on turn %d\n" % turn)
ledger = step.get("ledger")
if ledger:
    folder = os.path.join(".raddle", "campaigns", ledger["id"])
    os.makedirs(folder, exist_ok=True)
    rows = [
        {"event": "forge-campaign", "record": {
            "campaign_id": ledger["id"], "baseline": ledger["baseline"],
            "baseline_score": ledger.get("baseline_score", 1.0),
            "contract": {"case_identity": ledger.get("case", {"case": ledger["id"]}),
                         "reference_identity": {"revision": "ref1234"},
                         "validation_policy": {"id": "exact"}}}},
        {"event": "forge-experiment", "record": {
            "experiment_id": "e1", "status": "experiment", "accepted": True,
            "score": ledger.get("score", 0.5), "benchmark": ledger["candidate"],
            "validation": {"status": "matched"}}},
    ]
    with open(os.path.join(folder, "forge.jsonl"), "w") as out:
        out.write("\n".join(json.dumps(r) for r in rows) + "\n")
text = step.get("text", "Turn %d \x1b[2Jdone. Approve?" % turn)
print(json.dumps({"type": "result", "session_id": "sess-1", "result": text,
    "total_cost_usd": 0.1,
    "usage": {"input_tokens": 10, "output_tokens": 5,
              "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}))
'''
