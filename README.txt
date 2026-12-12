========================================
ZEROFORGE v6.6.2 - TECHNICAL PASSPORT
Status: OPEN RELEASE PACKAGE (No personal data)
========================================

IN PLAIN ENGLISH (What this does in 20 seconds)
Think of ZeroForge as an automated blacksmith's workshop that evolves and stress-tests code in a safe sandbox before touching your files. Driven by a resident vector swarm, it generates candidate patches or compact MicroOpVM bytecode programs, tests them inside an isolated RAM arena, and keeps only changes that improve the score without breaking invariants. Every winning improvement is locked in with an atomic git commit, while failed attempts are cleanly discarded. You get autonomous, self-calibrating code refinement with full auditability and zero leftover trash.

1. PURPOSE OF THIS VERSION
Autonomous AST and MicroOpVM bytecode evolutionary forge powered by a resident 5-axis vector-byte cluster swarm (VectorCore + ClusterSubstrate), in-memory tournament preflight, stigmergic task queue, and atomic git ratchet.
Author & Ecosystem: https://github.com/VictorCorth

2. DIRECTORY MAP (./)
- swarm_node.py          : Main evolutionary orchestrator, DualSwarmOrchestrator (5-axis VectorCore), stigmergic inbox.
- ram_preflight.py       : In-memory AST tournament & VectorCore RAM bytecode synthesis (ram_evolve_micro_op_bytecode).
- ast_surgeon.py / canonical_ast.py / synthesizer.py / calibrator.py / forge_db.py : AST patching, hashing, SQLite memory.
- vector_core.py / vector_translator.py / vc05_codec.py / micro_op_vm.py / cluster_substrate.py / swarm_engine.py : Vector-byte swarm stack.
- ARCHITECT_PROMPT.md / dry_run_test.py / test_forge_v4.py / AXIOMS_TEMPLATE.py : Cloud AI prompt template & offline test suites.
- LICENSE / .gitignore / .gitattributes : MIT License (VictorCorth), clean repo ignores, * text=auto.

3. ARCHITECTURE & CONTROL FLOW
1) DualSwarmOrchestrator tunes temperature, ctx_limit, filter_mode, session_ttl, and candidate_budget via VectorCore.
2) Candidates are pre-screened in RAM (AST tournament or MicroOpVM bytecode arena) before touching target files.
3) Verified winners are committed atomically; failed candidates are sterilized via git checkout/clean.

4. KEY INVARIANTS & CONSTRAINTS
- Target AXIOMS.py SHA-256 baseline protection; zero external runtime dependencies beyond Python stdlib + OpenAI-compatible HTTP client.

5. RUN & VERIFICATION INSTRUCTIONS
python dry_run_test.py && python test_forge_v4.py

6. CURRENT STATUS
- dry_run_test.py: ALL OK | test_forge_v4.py: 36/36 (100%) PASSED | MicroOpVM 16B bytecode synthesis verified in 1 tick.
