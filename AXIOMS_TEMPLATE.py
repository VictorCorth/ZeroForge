import ast
import json
from pathlib import Path

TARGET = Path(__file__).resolve().parent


def verify_runtime_contracts() -> tuple[float, list[str]]:
    """Замени на живые рантайм-тесты поведения (вызовы функций, сокеты, инварианты)."""
    return 1.0, []


def main() -> None:
    problems: list[str] = []
    for p in TARGET.rglob("*.py"):
        if any(part in {".git", "__pycache__", ".forge", "swarm_logs"} for part in p.parts):
            continue
        if p.name in {"AXIOMS.py", "AXIOMS_TEMPLATE.py"}:
            continue
        try:
            src = p.read_text(encoding="utf-8")
            compile(src, str(p), "exec")
            ast.parse(src)
        except SyntaxError as exc:
            problems.append(f"{p.name}: {exc}")

    score, notes = (0.0, problems) if problems else verify_runtime_contracts()
    invariants_ok = not problems
    passed = invariants_ok and score >= 1.0
    summary = "; ".join((problems or notes)[:4]) or "ok"
    print(json.dumps({
        "passed": passed,
        "score": round(score, 3),
        "invariants_ok": invariants_ok,
        "summary": summary,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()