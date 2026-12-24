# Raddle documentation

- [v0.10.0 release notes](releases/v0.10.0.md): the problem and the features, stated first.
- [Resume, stats view and rounds](architecture/ADR-0013-resume-stats-and-rounds.md)
  and [v0.9.0 release notes](releases/v0.9.0.md): how resume reopens a session.
- [Entry point, queue and results](architecture/ADR-0012-entry-point-queue-and-results.md)
  and [v0.8.0 release notes](releases/v0.8.0.md): how `raddle` works now.
- [Guided session decision](architecture/ADR-0011-guided-session.md) and
  [v0.7.0 release notes](releases/v0.7.0.md): how the guided session was built.
- [Accelerate an existing project](guides/accelerate.md): install, inspect, plan,
  isolate a candidate, and choose local or manual SSH evaluation.
- [External workload integration](guides/external-workload.md): Forge callbacks,
  identities, acceptance, artifact packaging, and checked readback.
- [Executable example](../examples/external-workload/README.md): a complete CPU
  integration with no hosted services or performance claim.
- [Accelerator contracts](concepts/accelerator.md): inputs, outputs, validation,
  provenance, and artifact formats.
- [Manual SSH evaluation](guides/ssh-evaluation.md): current manual workflow and
  deferred executor design.
- [Public Python API](../src/raddle/): `forge.py`, `artifact.py`, `contracts.py`,
  and `evidence.py` are the implementation and contract source of truth.
- [Architecture decisions](architecture/): one record per durable decision.

Run `task ci` for locked tests, strict mypy typing, lint, evidence checks,
security scans, and package builds. Run `task example` for the external integration.
