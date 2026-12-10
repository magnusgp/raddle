# Security

## Report a vulnerability

Report suspected vulnerabilities in private. Use
[GitHub security advisories](https://github.com/magnusgp/raddle/security/advisories/new).
Do not open a public issue. Do not include secrets or customer data in a report.

We acknowledge a report within 5 working days. We aim to publish a fix and an
advisory within 90 days of the report. We credit reporters who want it.

## Supported versions

Only the latest release receives security fixes.

## What Raddle does with your code

Raddle runs in your environment. It sends no source or workload data to a
Raddle-hosted service. Your coding agent keeps its own sign-in and data policy.
Claude Code runs with a fixed tool allowlist and Codex in its workspace sandbox.
The agent never commits, pushes or opens a
pull request. Raddle does that only when you choose "Create a pull request" on the
summary screen. See [ADR-0011](docs/architecture/ADR-0011-guided-session.md).
