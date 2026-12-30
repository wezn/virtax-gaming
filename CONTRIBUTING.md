# Contributing to Virtax Gaming

Start with [the local demo](README.md#try-the-studio-on-linux). The [architecture guide](docs/architecture.md) follows a game through capture, play and return. Most work can be tested on Linux using software rendering.

## Make a change

Use a topic branch and keep your change focused. From the project root, run the following as an ordinary user.

```sh
make check
```

This installs the locked development environment, builds the games, checks formatting and runs the Python tests. To iterate on one area, run `.venv/bin/python -m pytest -q tests/test_starter.py` or `make lint`. Keep `uv.lock` in sync with dependency changes.

For browser changes, exercise a real player, refresh and handback in Chromium.

```sh
.venv/bin/python -m playwright install chromium --only-shell
.venv/bin/python -m tools.practice_test
```

Use `make browser` for the broader software suite and `make test-release` for an isolated install and rollback. See [hardware checks](docs/guide.md#verify-it) before claiming a change works in a VM. Label results with the backend you used.

## Share your work

Describe the user-visible change, steps to reproduce it and tests you ran. Include a small replay fixture for a regression when possible. Use original examples and test data you can redistribute. Check the diff for local paths, player data and private links before sharing it. [Report security issues privately](SECURITY.md).

Keep runtime assets on the explicit list in [the packager](tools/package.py). Preserve the [license](LICENSE), [notices](NOTICE) and dependency credits. The worker is developed separately in [the ARM64 GPU fork](https://github.com/wezn/virtax-arm64).
