# ZeroForge (`zero_forge_v63`)

**ZeroForge** is a lightweight, self-calibrating evolutionary code repair and optimization engine driven by AST-level surgical patching, SQLite mutation memory, and a dual-loop evolutionary controller (`Calibrator -> Guardian -> Generator`).

## Best-Fit Use Cases

ZeroForge is built for **search, diagnostic repair, and code optimization** under strict deterministic validation (`AXIOMS.py`):
- **Automated Bug Fixing:** Iterative root-cause repair guided by structured test failure reports and anti-pattern hints (`patterns/`).
- **AST Shrinking & Deduplication:** Reducing code size and AST node complexity while preserving 100% test compatibility.
- **Configuration & Parameter Search:** Tuning runtime parameters via one-shot `ask() -> tell()` evolutionary tickets.

## Architecture (`Calibrator -> Guardian -> Generator`)

1. **Calibrator (`calibrator.py`):** Normalizes `endpoint|model_id`, caches capabilities (HTTP 400 safe probing), and dynamically adapts `max_tokens` (up to `16384`) and `ctx_limit`.
2. **DualSwarmOrchestrator (`evo_core.py` — `PURE_AST == True`):**
   - **Guardian Loop:** tunes `session_ttl` (`2..6`), `candidate_budget` (`1..3`), `session_reset()`, and `compress_now`.
   - **Generator Loop:** evolves `temperature`, `ctx_limit`, and AST filter modes.
3. **AST Surgeon & Tournament (`ast_surgeon.py` + `forge_db.py`):** Non-overlapping AST node replacement with compile checks, canonical AST SHA-256 deduplication, Soft-Freeze memory, and atomic `git` commits or clean rollbacks.

## Repository Layout

| Path | Description |
| :--- | :--- |
| `./swarm_node.py` | Main evolutionary orchestrator (`DualSwarmOrchestrator`, CLI flags, Zero-Idle exit, `final_report.md` generator). |
| `./calibrator.py` | Endpoint/model auto-calibrator (`CalibrationProfile`, `Calibrator`, `.forge/calibration.json`). |
| `./evo_core.py` | Pure-AST evolutionary core (`PURE_AST == True`, `ask`/`tell`, `soft_reset_branch` preserving `taboo`). |
| `./ast_surgeon.py` | AST skeleton builder, symbol extractor, and atomic node patcher. |
| `./canonical_ast.py` | Rename-invariant canonical AST SHA-256 hasher and complexity penalty scorer. |
| `./forge_db.py` | SQLite persistence (`.forge/forge_state.db`) for mutation deduplication and symbol Soft-Freeze. |
| `./synthesizer.py` | Auxiliary function synthesizer with shrinking. |
| `./AXIOMS_TEMPLATE.py` | Reference validator template for target repositories. |
| `./patterns/` | Reusable AST repair patterns (`ring_replay_buffer`, `nonblocking_drain_gate`, `jitter_backoff_fsm`, `jury_rig_adapter`). |
| `./dry_run_test.py` | Offline integration dry-run test suite (no LLM required). |
| `./test_forge_v4.py` | Full unit and invariant test suite (29 checks). |

## Installation & Quick Start

Requires **Python 3.11+** and the `openai` SDK (`pip install openai`).

- **Offline Self-Tests:** `python dry_run_test.py` and `python test_forge_v4.py`
- **Target Run:** `python swarm_node.py --target ./path/to/target_project --base-url http://127.0.0 --model auto --task-file ./tasks.json`
- **Environment Variables:** `FORGE_BASE_URL` and `FORGE_MODEL`

## Validation Contract (`AXIOMS.py`)

`AXIOMS.py` in `--target` must print a single JSON line: `{"passed": true, "score": 10.0, "invariants_ok": true, "summary": "..."}`.

## Security Model & License

- **Process Boundary Isolation:** Validation (`AXIOMS.py`) runs in a dedicated child `subprocess` with strict execution timeouts, followed by atomic `git` rollbacks (`sterilize()`) on failure. Nullifying dangerous modules in `sys.modules` acts as an additional lightweight hygienic filter rather than a kernel sandbox.
- **Worktree & Validator Guards:** `ensure_clean_worktree()` blocks runs on dirty repositories, `AXIOMS.py` is excluded from mutation and SHA-256 verified, and `MAX_CYCLES = 25` / Zero-Idle exit bound execution.

Released under the [MIT License](./LICENSE).