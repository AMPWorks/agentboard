# Contributing to AgentBoard

Bug reports, feature requests and pull requests are welcome. Report a bug or request a feature by
opening a [GitHub issue](https://github.com/AMPWorks/agentboard/issues), and please open one before
a large change too. Report a security problem privately instead: see [SECURITY.md](SECURITY.md).

## Running the tests

```
python3 -m unittest discover core/tests   # the CLI, hooks and scripts; Python 3.11 or newer
scripts/swift-test.sh                     # the app
```

If your `python3` is older, name a newer one, such as `python3.12`. Both suites have to pass, and a
change in behavior needs a test. GitHub runs both on every pull request; if it is your first one
here, the run may wait for a maintainer's approval. [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)
covers the layout, the rules that keep tests away from your real data, and the screenshots.
[CLAUDE.md](CLAUDE.md) lists the code's conventions.

## File headers

Every new code file starts with these two lines, in its own comment style and after any `#!` line:

```
# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0
```

A test checks them. A new image or `.jsonl` file goes in the list in `REUSE.toml` instead.

## Licence of contributions

AgentBoard is under the [Apache License, Version 2.0](LICENSE). As its section 5 says, what you
submit is accepted under the same licence. There is no separate agreement to sign.
