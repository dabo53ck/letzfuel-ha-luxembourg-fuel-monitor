# Contributing

Bug reports, ideas and pull requests are welcome.

## Reporting a problem

Use the [issue forms](https://github.com/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/issues/new/choose).
Diagnostics and a debug log help most (see
[Troubleshooting](README.md#troubleshooting)).

For questions about how to use it, use
[Discussions](https://github.com/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/discussions).

## Making a change

1. Fork the repository and branch from `main` (`fix/…`, `feat/…`, `docs/…`).
2. Write a test for the behaviour first (the tests live in `tests/`).
3. Keep the checks green:

   ```bash
   pip install -r requirements-test.txt
   ruff check . && ruff format --check . && mypy && pytest
   ```

4. Add a line to the `Unreleased` part of [CHANGELOG.md](CHANGELOG.md).
5. Open a pull request against `main`. Commit messages are one plain English
   sentence in the imperative, for example `Fix duplicate devices after a restart`.

Home Assistant does not run on native Windows; run the tests on Linux, macOS,
WSL or in a container.

## AI-assisted contributions

AI help is welcome. Say in the pull request which tool you used and for what.
You are responsible for every line you submit, so read and test it yourself.
[AI-DECLARATION.md](AI-DECLARATION.md) describes how this project uses AI.
