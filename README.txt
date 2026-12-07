================================================================================
ZERO_FORGE_V63 — TECHNICAL PASSPORT
Status: OPEN RELEASE CANDIDATE (No personal data)
================================================================================

1. PURPOSE OF THIS VERSION
--------------------------------------------------------------------------------
zero_forge_v63 (ZeroForge) is an autonomous evolutionary code repair and
optimization engine combining atomic AST patching, SQLite mutation memory
with Soft-Freeze, bidirectional task queues (.forge/inbox/ and --task-file),
automatic LLM endpoint calibration (./calibrator.py), and dual-loop EvoCore
orchestration (guardian + generator).

2. DIRECTORY MAP (./)
--------------------------------------------------------------------------------
- ./swarm_node.py               : main evolutionary orchestrator v6.3.
- ./calibrator.py               : adaptive LLM endpoint & model calibrator.
- ./evo_core.py                 : pure-AST evolutionary core (PURE_AST == True).
- ./ast_surgeon.py              : AST skeleton, symbol extractor & patcher.
- ./canonical_ast.py            : canonical AST SHA-256 & complexity penalty.
- ./forge_db.py                 : SQLite storage (.forge/forge_state.db).
- ./synthesizer.py              : auxiliary function synthesizer.
- ./AXIOMS_TEMPLATE.py          : reference validator template for --target.
- ./patterns/                   : reusable AST repair patterns.
- ./dry_run_test.py             : offline integration dry-run tests.
- ./test_forge_v4.py            : 29 unit & invariant tests.
- ./get_forge_snapshot.py       : single-bundle source snapshot utility.
- ./README.md                   : GitHub documentation in English.
- ./README.txt                  : this 6-point technical passport.
- ./LICENSE                     : MIT License.
- ./.gitattributes              : line-ending normalization (* text=auto).
- ./.gitignore                  : ignores __pycache__/, *.pyc, swarm_logs/, .forge/, *.zip.

3. ARCHITECTURE & CONTROL FLOW
--------------------------------------------------------------------------------
1) main() validates AXIOMS.py in --target, verifies ensure_clean_worktree(),
   resolves API_BASE and ACTIVE_MODEL, initializes Calibrator, and creates
   DualSwarmOrchestrator (guardian + generator).
2) Each cycle asks guardian for session_ttl and candidate_budget and asks
   generator for temperature, ctx_limit, and filter_mode. Tournament winners
   are committed to git; both cores receive tell() feedback and Calibrator
   updates its profile via observe().
3) Triggering session_ttl runs session_reset() (sterilize + soft_reset_branch
   preserving taboo). Upon completion, write_final_report() writes
   swarm_logs/final_report.md.

4. SECURITY MODEL & KEY INVARIANTS
--------------------------------------------------------------------------------
- Primary validation isolation is enforced by a separate subprocess boundary
  with timeouts and atomic git rollbacks (sys.modules nullification is an
  auxiliary hygienic guard).
- ZeroForge root directory must NOT contain AXIOMS.py so it never collides
  with target repositories.
- PURE_AST == True for ./evo_core.py; ./calibrator.py <= 140 code lines.
- All repository files are encoded strictly in UTF-8 without BOM and contain
  zero third-party lore or trademark terms.

5. RUN & VERIFICATION INSTRUCTIONS
--------------------------------------------------------------------------------
1) Offline engine tests (no LLM required):
     cd ./zero_forge_v63
     python dry_run_test.py
     python test_forge_v4.py
2) Run against a target repository:
     python swarm_node.py --target ./path/to/target_project --base-url http://127.0.0 --model auto --task-file ./task.json

6. CURRENT STATUS
--------------------------------------------------------------------------------
- All 29 checks in test_forge_v4.py and all 15 checks in dry_run_test.py pass.
- Repository is verified clean of banned terms, UTF-8 BOM, and cache files.
- Packaged externally into ../zero_forge_v63_github.zip for GitHub release.
================================================================================