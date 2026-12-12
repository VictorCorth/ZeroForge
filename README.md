# ZeroForge

Autonomous AST & `MicroOpVM` bytecode evolutionary forge for local LLMs — verified in RAM, committed to Git only when all axioms pass.

Author: https://github.com/VictorCorth

## 1. The Problem & What This Solves

**The Pain:** Unsupervised local LLMs running on a consumer GPU tend to bloat their context window, repeat the exact same mistakes in loops, and overwrite working source files on disk with broken half-edits.

**The Solution:** **ZeroForge** is an autonomous dispatcher and quality gate for local models. It slices work into small atomic cards, keeps context tight via a resident 5-axis vector swarm, and stress-tests every candidate patch directly in **RAM** in fractions of a millisecond — without touching disk or modifying your files. Only a single verified winner that passes every test in `AXIOMS.py` ever reaches your disk and Git history.

## 2. How You Use It in Real Life

You do not need to write complex test suites or babysit your local GPU by hand:
1. **Describe your goal in plain words:** Open `ARCHITECT_PROMPT.md`, copy the prompt into a cloud AI (ChatGPT, Gemini, or Claude), and describe what your script should do.
2. **Drop in the blueprint:** The cloud AI generates a strict `AXIOMS.py` validator and `.forge/inbox/*.json` task cards.
3. **Let ZeroForge run unattended:** Point ZeroForge at your target folder (`python swarm_node.py --target ./my_project`). Your local GPU iterates in RAM, quarantines bad ideas automatically, and commits clean, verified code to Git.

## 3. Quick Start (Copy & Run)

Run from the repository root (`./`):

```bash
# 1. Run the offline AST & preflight verification suite
python dry_run_test.py

# 2. Run the full 36-check orchestrator, calibrator & swarm test suite
python test_forge_v4.py

# 3. Launch ZeroForge against a target repository with a local OpenAI-compatible server
python swarm_node.py --target ./path_to_target_repo --model local-model
```

## 4. Under the Hood (Deep Technical Dive)

### Architecture & Control Flow
- **5-Axis Vector Hyperparameter Control (`DualSwarmOrchestrator`):** Uses `VectorCore` (`dims=5`) and `VectorTranslator` to tune `temperature` (`[0.10, 0.75]`), `ctx_limit` (`[3500, 12000]`), `filter_mode` (`compact | balanced | full`), `session_ttl`, and `candidate_budget` in real time. Winning configurations persist in binary `VC05` format via `BinaryExperienceVault` (`calibrator_experience.vc05`).
- **Zero-Disk RAM Preflight Arena (`ram_preflight.py`):** Candidate edits are applied to in-memory AST trees (`ast_surgeon.py`), checked for symbol/import integrity, and evaluated against the target's `AXIOMS.py` inside isolated memory namespaces before any disk write.
- **Hybrid `MicroOpVM` Bytecode Synthesis (`ram_evolve_micro_op_bytecode`):** When a card specifies `"target_mode": "micro_op_bytecode"`, ZeroForge combines `VectorCore` search (`2,500` ticks in `< 0.3s`) with flat `BYTECODE_SCHEMA` LLM proposals to synthesize 16–64 byte register programs.
- **CUSUM Drift Reset & Git Ratchet:** `CusumDetector` monitors normalized reward streams and triggers `zero_trace()` branch resets on stagnation, while winning patches are locked in via atomic `git commit`.

### Performance & Invariants

| Subsystem | Metric / Property | Verified Value |
| :--- | :--- | :--- |
| Preflight AST Validation | Disk writes during failed trials | `0` bytes (100% in-memory) |
| Hyperparameter Core | `PURE_AST == True` & Zero-Dict | `1,729` AST nodes (`VectorCore`) |
| Hybrid Bytecode Arena | `2,500`-tick `VectorCore` synthesis | `< 0.30 s` (`16 B` `MicroOpVM` winner) |
| Regression Suites | `dry_run_test.py` + `test_forge_v4.py` | `100%` passing |

For the complete 6-section specification and directory map, see [`README.txt`](./README.txt) and [`ARCHITECT_PROMPT.md`](./ARCHITECT_PROMPT.md).
