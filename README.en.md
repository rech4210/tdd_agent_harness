# tdd-agent-harness

A harness that checks coding-agent work through locked tests, out-of-session automated checks (quality gates), and session-separated reviews instead of self-reported results.

Current version: `core-v0.8` · License: [MIT](LICENSE) · [한국어](README.md) · [Changelog](CHANGELOG.md)

[![Film preview: a robot climbs a cliff on a rope. A person decides the work, tests are locked, checks and a review follow, and a person merges](assets/preview.webp)](assets/film.mp4)

▶ [Watch the 66-second film](assets/film.mp4) (sound, on-screen text in Korean) · [Harness map](HOW-IT-WORKS.md) (Korean) · [Get started](#2-quick-start-3-minutes)

## How It Works

![A person decides, the AI writes tests, a person approves and they are locked, the AI builds, the harness checks, a different session reviews, and a person merges](assets/flow.en.svg)

The yellow boxes are your part. The AI and the harness do the rest, and the harness blocks a session from reviewing its own code.

### What a Block Looks Like

Suppose the AI adds one line, `@pytest.mark.skip`, to a test you approved and locked. The test run alone shows no failure:

```text
$ python -m pytest -q
1 passed, 1 skipped in 0.02s
```

The harness blocks the same change and says why. This is the key part of the real output, translated from Korean:

```text
$ python harness/cli.py check --only G0
G0 FAIL  protected paths, bypass patterns, test lock

Why it failed:
  implementer may not change tests/unit/test_todo.py
  tests/unit/test_todo.py:6 skipped test: @pytest.mark.skip
  test file changed after approval: tests/unit/test_todo.py
```

## 1. What It Prevents

Unconstrained coding agents often take non-adversarial shortcuts. **tdd-agent-harness** blocks three common failure modes:

- **Editing or skipping tests to pass**: Locks human-approved specs and tests (`G0`) so agents cannot quietly weaken them.
- **Lazy implementations tuned only to visible examples**: Enforces branch and function coverage (`G3`) plus mutation testing (`G6`, intentionally breaking code to check whether tests catch the bug).
- **Self-reported success and same-session self-review**: Evaluates changes strictly outside the worker session and enforces session-separated reviews (`GA`). Model-family separation is advisory by default.

## 2. Quick Start (3 minutes)

Prerequisites:

- **Git 2.28+**
- **Python 3.12+**: On Windows, if `python` is older than 3.12, use `py -3.12` instead of `python`. On macOS and Linux, use `python3`.
- **WSL2 + Ubuntu (Windows, optional)**: Needed on Windows if you run the `G6` mutation gate. Otherwise, add `--no-wsl` to the `start` command below.

First, clone this repository:

```bash
git clone https://github.com/rech4210/tdd_agent_harness.git
cd tdd_agent_harness
```

Next, create a new project next to it. The `start` command creates the project, makes the first commit, installs the tools, and checks the setup:

```bash
python harness/cli.py start ../my-project --package my_project
```

On Windows without WSL2, run this instead:

```bash
python harness/cli.py start ../my-project --package my_project --no-wsl
```

Move into the new project to see where you are and what to do next:

```bash
cd ../my-project
python harness/cli.py status
```

> [!IMPORTANT]
> **Two separate repositories**
> - `tdd_agent_harness` is the **tool source** repository you cloned.
> - `../my-project` is **your project** (a separate Git repository) created next to it by `start`. The first commit is made for you.
> - Write your code only inside `my-project`.

Then open your AI coding tool in `my-project` and describe the feature you want. It reads `AGENTS.md` and follows the process.

If something fails, run `python harness/cli.py check` to see what failed and why.

Note: These commands and the guides under `docs/` currently output Korean.

### Push to Your GitHub (Optional)

If you want to push your project to GitHub, create an empty repository on GitHub and run these commands inside `my-project`:

```bash
git remote add origin <your-repo-url>
git push -u origin main
```

### Upgrading an Existing Project

- Projects created with `core-v0.6` or earlier do not have `cli.py` yet. The first time, run `python harness/upgrade.py --remote upstream --ref core-v0.8 --dry-run` to preview the changes, then run it again without `--dry-run`.
- After that, `python harness/cli.py upgrade` previews what would change and applies changes only when you pass `--apply`.

## 3. Daily Workflow

Humans focus on three decisions:

1. **Define boundaries (`H1` / `H2`)**: Set invariants and boundaries that cannot be inferred automatically.
2. **Approve tests (`H3`)**: Review and lock tests before implementation. Direct approval is the default; pre-delegated work is logged explicitly with `--delegated`.
3. **Review and merge**: Check validated out-of-session results (including surviving-mutant `H9` decisions when needed) and merge.

## 4. Quality Gates

<details>
<summary><b>Show/hide full list of quality gates</b></summary>

Quality gates (automated checks) run in order:

| ID | Gate | What it checks |
|:---|:---|:---|
| **GA** | Role assignment | Session separation blocks; model-family separation is advisory by default |
| **G0** | Protected paths and lock | Protects approved paths and locked tests/specs |
| **GS** | Slice graph contracts | Contracts across slices (small features built one at a time) |
| **GT** | SDD traceability | Traceability between specs, decisions, and tests |
| **GC** | Constitution sync | Constitution matches config |
| **G1** | Architecture | Architecture boundaries and rules |
| **G2** | Functional tests | Unit and property tests via JUnit XML |
| **G3** | Coverage | Branch and function coverage |
| **G4 / G5** | Acceptance / integration | Optional acceptance and integration checks (off by default) |
| **G6** | Mutation testing | Intentionally breaks code to check whether tests catch the bug |
| **G7** | Static quality | Complexity, strict typing, and security scan |

</details>

## 5. Limitations

> [!NOTE]
> **Board quota monitor defaults**
> `python harness/cli.py board` performs no credential reads and no outbound network requests by default; it only reads local Codex, Claude, and AGY session logs on this machine to count tokens (and display session titles/questions without showing chat bodies). Pass `--live-quota` (or set `HARNESS_BOARD_QUOTA_LIVE=1`) to opt in to live Claude/Gemini (AGY) quota lookups (restart required if a board is already running), or set `HARNESS_BOARD_QUOTA_DISABLE=1` to disable all quota reading. See [SECURITY.md](SECURITY.md) for details.

> [!WARNING]
> **Not a general-purpose security product or OS sandbox**
> This harness targets non-adversarial shortcuts. Real merge enforcement relies on remote branch protection plus required CI checks ([docs/enforcement.md](docs/enforcement.md)). See [SECURITY.md](SECURITY.md) and [docs/threat-model.md](docs/threat-model.md) for details.

- **Python adapter only**: Only the Python adapter is bundled today.
- **G1 static analysis limits**: `G1` blocks direct and dynamic `getattr` in inner layers, but does not track indirect aliases of `getattr` itself or same-name re-imported aliases across functions.

## 6. Documentation

- **Getting started and policies**: [CHANGELOG.md](CHANGELOG.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [LICENSE](LICENSE)
- **Enforcement and threat model**: [docs/enforcement.md](docs/enforcement.md) · [docs/threat-model.md](docs/threat-model.md)
- **Guides**: Detailed workflow guides live under `docs/` (currently in Korean).
