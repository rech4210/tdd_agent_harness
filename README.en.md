# tdd-agent-harness

A harness that makes coding-agent work trustworthy through locked tests, out-of-session quality gates, and session-separated reviews. Current version: `core-v0.7` · License: [MIT](LICENSE) · [한국어](README.md) · [Changelog](CHANGELOG.md).

Unconstrained coding agents often take non-adversarial shortcuts: editing or skipping tests to pass, writing lazy implementations tuned only to visible examples, or claiming "all tests pass" from inside the same session. **tdd-agent-harness** locks human-approved specs and tests (`G0`), evaluates changes strictly outside the worker session, and enforces branch/function coverage (`G3`), mutation scoring (`G6`), and session-separated reviews (`GA`).

## Quick Start (3 minutes)

Prerequisites: Git 2.28+, Python 3.12+ (`python3` on macOS/Linux), and WSL2 + Ubuntu on Windows if you run the `G6` mutation gate (otherwise pass `--no-wsl`).

```bash
# In this repository: create the project, make the first commit, install the tools, check the setup
python harness/cli.py start ../my-project --package my_project

# In the new project: see where you are and what to do next
cd ../my-project
python harness/cli.py status
```

Then open your AI coding tool in that folder and describe the feature you want. It reads `AGENTS.md` and follows the process. If something fails, `python harness/cli.py check` says what failed and why. These commands and the guides currently print Korean.

Upgrading: projects made with `core-v0.6` or earlier have no `cli.py` yet. The first time, run `python harness/upgrade.py --remote upstream --ref core-v0.7 --dry-run` to see the changes, then again without `--dry-run`. After that, `python harness/cli.py upgrade` shows what would change and applies it only with `--apply`.

In the daily workflow, humans focus on three decisions: defining invariants and boundaries (`H1`/`H2`), approving and locking tests before implementation (`H3`, direct by default with explicit `--delegated` logging when pre-delegated), and reviewing/merging validated results. Quality gates run in order: `GA` (session separation blocks; model-family separation is advisory by default), `G0` (protected paths and lock), `GS` (slice graph contracts), `GT` (SDD traceability), `GC` (constitution matches config), `G1` (architecture), `G2` (unit/property tests via JUnit XML), `G3` (branch and function coverage), optional `G4`/`G5`, `G6` (mutation testing), and `G7` (complexity, strict typing, security scan).

This is not a general-purpose security product or OS sandbox; it targets non-adversarial shortcuts and relies on remote branch protection plus required CI checks for real merge enforcement. Only the Python adapter is bundled today, and `G1` blocks direct and dynamic `getattr` in inner layers but does not track indirect aliases of `getattr` itself or same-name re-imported aliases across functions.

For details, see [CHANGELOG.md](CHANGELOG.md), [SECURITY.md](SECURITY.md), [CONTRIBUTING.md](CONTRIBUTING.md), [docs/threat-model.md](docs/threat-model.md), [docs/enforcement.md](docs/enforcement.md), and the Korean guides under `docs/`.
