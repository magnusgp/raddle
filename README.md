<p align="center">
  <img src="docs/brand/mark.svg" alt="Raddle logo" width="72">
</p>

<h1 align="center">Raddle</h1>

<p align="center">
  Make existing code faster with the coding agent you already use.
  Every change is checked against the original.
</p>

<p align="center">
  <a href="https://github.com/magnusgp/raddle/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/magnusgp/raddle/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-356341"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-356341">
</p>

## Quickstart

Run these commands at the root of a Git repository that you already use. Install
[uv](https://docs.astral.sh/uv/) and one coding agent first: Claude Code or Codex.
Sign in to the agent as you usually do.

```sh
uv tool install --python 3.12 git+https://github.com/magnusgp/raddle@v0.7.0
raddle init
raddle start
```

`raddle init` adds the Raddle skill to your project. `raddle start` opens a guided
session. You choose the agent, its model and effort, the project and the workload.
You approve the target, the plan and any change before it goes into your code, or
switch to full auto and let the agent loop until it finds no more improvements.
The summary offers to save a report or open a pull request. `raddle start --resume`
continues a session, for example to run one more loop.

Raddle commits, pushes or opens a pull request only when you choose that on the
summary screen. Your source and data stay on your machine. The agent uses the sign-in that you already have. For other
options, read the [setup guide](docs/guides/accelerate.md).

## Raddle in action

<img src="docs/media/raddle-run.svg" alt="Raddle in a terminal. The user chooses a model and a mode, approves a target and a plan, and reads the validated result with its timings, tokens and tool calls." width="820">

The screens show `raddle start` on the public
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
