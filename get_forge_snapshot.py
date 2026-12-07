import os
from pathlib import Path

FORGE_DIR = Path(__file__).resolve().parent
OUT_FILE = FORGE_DIR / "zero_forge_v63_bundle.md"

INCLUDE_FILES = [
    "ast_surgeon.py",
    "canonical_ast.py",
    "forge_db.py",
    "swarm_node.py",
    "AXIOMS_TEMPLATE.py",
    "test_forge_v4.py",
    "patterns/index.json",
    "patterns/ring_replay_buffer.py",
    "patterns/nonblocking_drain_gate.py",
    "patterns/jitter_backoff_fsm.py",
    "patterns/jury_rig_adapter.py",
]


def main() -> None:
    parts = [
        "# Полный актуальный срез движка `zero_forge v6.3` («Гет / Жнец / Кварианец»)\n",
        f"Исходная директория: `{FORGE_DIR}`\n",
    ]
    collected = 0
    for rel in INCLUDE_FILES:
        fpath = FORGE_DIR / rel
        if not fpath.exists():
            continue
        ext = fpath.suffix.lstrip(".") or "text"
        content = fpath.read_text(encoding="utf-8", errors="replace")
        parts.append(f"\n---\n\n## Файл: `{rel}`\n\n```{ext}\n{content}\n```\n")
        collected += 1

    OUT_FILE.write_text("".join(parts), encoding="utf-8")
    print(f"Упаковано файлов: {collected} -> {OUT_FILE}")


if __name__ == "__main__":
    main()
