<p align="center">
  <img src="docs/brand/mark.svg" alt="Raddle logo" width="72">
</p>

<h1 align="center">Raddle</h1>

<p align="center">
  Make existing code faster with the coding agent you already use.
  Every change is checked against the original.
</p>

<p align="center">
  <a href="https://pypi.org/project/raddle/"><img alt="PyPI" src="https://img.shields.io/pypi/v/raddle"></a>
  <a href="https://github.com/magnusgp/raddle/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/magnusgp/raddle/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-356341"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-356341">
</p>

Coding agents can rewrite slow code, but it is hard to know whether the new version
is really faster and still gives the right results.

Raddle:

- Works in your Git repository with Claude Code or Codex.
- Checks each candidate against your original code before timing it.
- Shows the baseline, the new time and the speedup for each workload.
- Lets you approve the target, the plan and each change, or run full auto.
- Keeps your original code if nothing is faster.
- Runs on your machine. Raddle receives none of your source or data.

## Quickstart

Run these commands at the root of a Git repository that you already use. Install
[uv](https://docs.astral.sh/uv/) and one coding agent first: Claude Code or Codex.
Sign in to the agent as you usually do.

```sh
uv tool install raddle
raddle
```

`raddle` opens the guide for this repo. On first use it sets up the project, adds
the Raddle skill and starts a session. Later it offers Start, Resume, Stats and Help.
You choose the agent, its model and effort, how much you approve, and the workload.
The agent can offer up to four workloads. Pick one or several. Raddle runs them in
order and shows every result.

| Command | What it does |
|---|---|
| `raddle` | Open the guide. |
| `raddle start` | Start a new session. |
| `raddle resume` | Pick a saved session from this repo. Raddle reopens the screen where you left it. |
| `raddle resume --last` | Reopen the most recent session. |
| `raddle stats` | Browse saved results by workload. In a script it prints Markdown. |
| `raddle help` | Show the commands and where to get help. |

Two settings stay apart. The Raddle workflow decides who approves the target, the
plan and adoption: you at each step, or full auto. The agent tool permissions decide
what Claude Code or Codex may do without asking. Raddle saves both on the session.

The summary shows the baseline, the candidate time, the speedup, the checks and
the adoption state first. It offers to save a report or open a pull request.
Raddle commits, pushes or opens a pull request only when you choose that on the
summary screen. Your source and data stay on your machine. The agent uses the
sign-in that you already have. For other options, read the
[setup guide](docs/guides/accelerate.md).

## Raddle in action

<img src="docs/media/raddle-run.svg" alt="Raddle in a terminal. The user chooses a model and a mode, approves a target and a plan, and reads the validated result with its timings, tokens and tool calls." width="820">

The screens show a Raddle session on the public
[external-workload example](examples/external-workload/README.md). The example is a
simple calculation. It shows the workflow, not the speed you will get on your code.
Rebuild the animation with `task media`.

## Try the runnable example

The [external-workload example](examples/external-workload/README.md) needs no GPU.
It shows how a reference, a candidate, a validation policy and a benchmark fit
together.

```sh
git clone https://github.com/magnusgp/raddle.git
cd raddle
uv sync --frozen
task example
```

## Learn more

- [Accelerator contract](docs/concepts/accelerator.md): inputs, outputs, validation and provenance.
- [Integration guide](docs/guides/external-workload.md): the Python API for your own workload.
- [Manual SSH evaluation](docs/guides/ssh-evaluation.md): run on hardware that you own.
- [All documentation](docs/README.md), [changelog](CHANGELOG.md) and [contributing](CONTRIBUTING.md).

## License

[Apache-2.0](LICENSE). Report security problems as described in [SECURITY.md](SECURITY.md).
