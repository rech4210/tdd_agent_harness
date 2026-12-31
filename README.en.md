# tdd-agent-harness

A quality harness for coding agents: **build first, receive an isolated fresh-session review (`--probe`; skippable for small safe changes, and after `REVISE`, fixing and closing required findings allows closing without a second review), and pass configured required gates outside the session.**

`core-v0.9` · [MIT](LICENSE) · [한국어](README.md) · [Changelog](CHANGELOG.md) · [Security](SECURITY.md)

![core-v0.9 build_first 5-step workflow: Start, Build and commit, Isolated review (--probe), Full verify (required gates), and Close and merge](assets/flow.en.svg)

---

## 1. Core Usage

| Step | Command | Purpose |
|:---|:---|:---|
| 1. Start | `python harness/flow.py start --slice <ID>` | Verify `config/slices.toml` entry and start |
| 2. Build & commit | (AI agent) | Implement code + tests and commit |
| 3. Isolated review | `python harness/flow.py review --slice <ID> --agent codex` | Fresh-session `--probe` review *(skippable for small safe changes; after `REVISE`, closing required findings allows closing without a second review)* |
| 4. Full verify | `python harness/flow.py verify --slice <ID>` | Run configured required gates matching changed `when` paths (`G1`, `G2`, `G4`, `G5`, `G7` if defined; default `G1`, `G2`, `G7`; `G3` advisory; skips gates already passed on unchanged code/tests) |
| 5. Close | `python harness/flow.py close --slice <ID>` | Check criteria and attach closing tag (merge manually) |

> [!TIP]
> Not sure what to run next? Run `python harness/step.py --slice <ID>` or `python harness/resume.py`. *(Use the `.venv` Python after setup.)*

<details>
<summary><b>Show/hide utility commands & gate list</b></summary>

```bash
python harness/run_gates.py --role implementer --base HEAD --only G1,G2,G7
python adapters/tools/harness_models.py show                # Model & session config
python adapters/tools/harness_models.py slots               # Preview empty config slots
python adapters/tools/handoff.py make                       # Generate handoff note
python adapters/tools/handoff.py check                      # Check handoff state
```

| ID | Gate | Purpose |
|:---|:---|:---|
| **G1** | Architecture | Layer boundaries & forbidden imports |
| **G2** | Unit / contract tests | JUnit XML blocks 0-run, skipped, failed |
| **G3** | Coverage | Branch & function summary *(advisory)* |
| **G4** | Acceptance / UI | Optional (web/UI suites) |
| **G5** | Integration | Optional (real DB / concurrency) |
| **G7** | Static quality | `xenon` · `mypy --strict` · `bandit` |

*(Legacy `GA`, `G0`, `GS`, `GT`, `GC`, and `G6` entries are safely skipped with a notice by `run_gates.py`.)*

</details>

---

## 2. Install & Start

Prerequisites: **Git 2.28+** · **Python 3.12+** (Windows `py -3.12`, macOS/Linux `python3`) · *(optional)* **WSL2** (pass `--no-wsl` otherwise) · **Codex CLI** (`flow.py review` always uses `--probe`, which requires the Codex CLI sandbox; `--agent claude` needs both Codex CLI and Claude CLI)

```bash
# 1. Clone the upstream tool repository
git clone https://github.com/rech4210/tdd_agent_harness.git
cd tdd_agent_harness

# 2. Scaffold a new consumer repository (with initial commit)
python harness/new_project.py ../my-project --package my_project --commit

# 3. Set up the Python environment (add --no-wsl if not using WSL)
cd ../my-project
python adapters/python/setup_env.py --dry-run
python adapters/python/setup_env.py

# 4. Verify with the .venv interpreter (use .venv Python for subsequent commands too)
.venv\Scripts\python.exe harness/doctor.py   # Windows
.venv/bin/python harness/doctor.py           # macOS / Linux
```

### Upgrade

```bash
python harness/upgrade.py --remote upstream --ref core-v0.9 --dry-run
python harness/upgrade.py --remote upstream --ref core-v0.9
```

![Consumer project and upstream harness layout showing upgrade.py sync from tdd_agent_harness plus board/ and skills/](assets/structure.en.svg)

---

## 3. Useful Skills (5)

Copy global skills (`skills/global/*`) to `~/.agents/skills/`, and project skills (`templates/skills/*`) to `.agents/skills/` or `.claude/skills/` inside your consumer repository.

| Skill | When to use | Path |
|:---|:---|:---|
| `/harness-install` | Check PC tools, detect upstream vs consumer repo, guide upgrades | [skills/global/harness-install/SKILL.md](skills/global/harness-install/SKILL.md) |
| `/harness-new-repo` | Create a new consumer repo, link specs, run initial checks | [skills/global/harness-new-repo/SKILL.md](skills/global/harness-new-repo/SKILL.md) |
| `/handoff` | Collect repo state and context when switching sessions or models | [templates/skills/handoff/SKILL.md](templates/skills/handoff/SKILL.md) |
| `/harness-models` | Inspect or update model, effort, fallback, and session policy | [templates/skills/harness-models/SKILL.md](templates/skills/harness-models/SKILL.md) |
| `/harness-info` | Read-only explanation of gates, config, and failure causes | [templates/skills/harness-info/SKILL.md](templates/skills/harness-info/SKILL.md) |

---

## 4. Live Board

Run from the upstream repo for a read-only view across all projects and sessions on this machine. *(Screenshots use a synthetic `demo-shop` fixture.)*

```bash
python -c "import sys; sys.path.insert(0, 'board'); import board; board.serve('.', open_browser=True)"
```

![Items tab showing pending approval banner, work plan sidebar, and active/returned cards](assets/board-items.png)
*Items tab — pending approvals (`H3`), review return reasons, run status, and token totals*

![Constellation map showing six demo work items around the center star with status legend](assets/board-map.png)
*Constellation map — whole-project status and iteration rounds*

![Flow tab showing stage columns, timeline slider, and return arcs](assets/board-flow.png)
*Flow tab — stage transitions (`Test → Build → Check → Review → Merge`) and timeline replay*

> [!NOTE]
> By default, the board reads local logs only (no credentials, no outbound requests). Live Claude/AGY quota lookups are opt-in via `HARNESS_BOARD_QUOTA_LIVE=1` (stop and restart if already running). See [SECURITY.md](SECURITY.md).

---

## Docs

[HOW-IT-WORKS.md](HOW-IT-WORKS.md) (KO) · [CHANGELOG.md](CHANGELOG.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [Architecture](docs/architecture.md) · [Sync](docs/harness-sync.md) · [Threat Model](docs/threat-model.md)
