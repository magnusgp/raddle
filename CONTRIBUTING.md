# Contributing

Thank you for helping. Small, focused pull requests are easiest to review.

## Set up

Install [uv](https://docs.astral.sh/uv/) and [Task](https://taskfile.dev/).

```sh
git clone https://github.com/magnusgp/raddle.git
cd raddle
task bootstrap
```

## Check your change

```sh
task ci          # lint, strict types, security scan, tests, build
task example     # the complete external-workload integration
task media       # rebuild the README animation
```

`task ci` must pass before you open a pull request.

## Rules

- Use `uv` for every Python task. Do not use `pip`.
- Write commit messages as [Conventional Commits](https://www.conventionalcommits.org/).
  Commitizen checks them.
- Add a test for every change in behavior. Update the docs and the
  [changelog](CHANGELOG.md) in the same pull request.
- Record a durable design decision as an ADR in `docs/architecture/`.
- Do not weaken a failing security check. Fix the cause.
- The package must work without accounts, hosted services or private packages.
- Never commit secrets, real data, or benchmark receipts with usernames,
  hostnames or private paths.
- A performance claim names the reference, the changed path, the workload, the
  hardware, the software versions and the validation result.

By contributing you agree that your work is released under the
[Apache-2.0 license](LICENSE). Follow the [code of conduct](CODE_OF_CONDUCT.md).
