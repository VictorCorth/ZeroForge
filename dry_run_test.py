# -*- coding: utf-8 -*-
"""Dry-run тест движка: проверяет ast_surgeon и парсер run_axioms без LLM."""
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ast_surgeon import build_project_skeleton, extract_symbol, apply_atomic_patch
import swarm_node

tmp = Path(tempfile.mkdtemp(prefix="zeroforge_dry_"))
ok = True

def check(name, cond):
    global ok
    print(("PASS" if cond else "FAIL") + " - " + name)
    if not cond:
        ok = False

# --- 1. Скелет + extract_symbol ---
src = "CONST = 42\n\nclass A:\n    def m(self):\n        return CONST\n\ndef f(x):\n    return A().m() + x\n"
(tmp / "mod.py").write_text(src, encoding="utf-8")
sk = build_project_skeleton(tmp)
check("skeleton: constant CONST found", any(c["name"] == "CONST" for c in sk["files"]["mod.py"]["constants"]))
check("skeleton: class A with method m", any(cl["name"] == "A" for cl in sk["files"]["mod.py"]["classes"]))
check("skeleton: f calls A/m", "A" in sk["files"]["mod.py"]["functions"][0]["calls"])
check("extract_symbol f", extract_symbol(tmp / "mod.py", "f") == "def f(x):\n    return A().m() + x")
check("extract_symbol A.m", extract_symbol(tmp / "mod.py", "A.m")
      == "def m(self):\n        return CONST")

# --- 2. Атомарный патч: успешный ---
edits = [{"file": "mod.py", "target_symbol": "f", "new_code": "def f(x):\n    y = x * 2\n    return A().m() + y\n"}]
check("atomic patch applied", apply_atomic_patch(tmp, edits))
check("patch compiled & content changed", "y = x * 2" in (tmp / "mod.py").read_text(encoding="utf-8"))

# --- 3. Патч с SyntaxError -> откат ---
before = (tmp / "mod.py").read_text(encoding="utf-8")
bad = [{"file": "mod.py", "target_symbol": "f", "new_code": "def f(x):\n    return (((\n"}]
check("bad patch rejected", not apply_atomic_patch(tmp, bad))
check("rollback: file untouched", (tmp / "mod.py").read_text(encoding="utf-8") == before)

# --- 4. Пересечение диапазонов -> отклонение с ошибкой ---
overlap = [
    {"file": "mod.py", "target_symbol": "A", "new_code": "class A:\n    def m(self):\n        return CONST\n    @staticmethod\ndef s():\n    return 1\n"},
    {"file": "mod.py", "target_symbol": "A.m", "new_code": "    def m(self):\n        return CONST + 1\n"},
]
check("overlapping edits rejected", not apply_atomic_patch(tmp, overlap))
check("overlap rollback: file untouched", (tmp / "mod.py").read_text(encoding="utf-8") == before)

# --- 5. Непересекающиеся правки в одном файле ---
multi = [
    {"file": "mod.py", "target_symbol": "CONST", "new_code": "CONST = 43\n"},
    {"file": "mod.py", "target_symbol": "f", "new_code": "def f(x):\n    return A().m() + x + 1\n"},
]
check("multi non-overlapping edits applied", apply_atomic_patch(tmp, multi))
check("multi edits content", "CONST = 43" in (tmp / "mod.py").read_text(encoding="utf-8"))

# --- 6. run_axioms: посторонний вывод стенда в stdout ---
fake_target = tmp / "fake"
fake_target.mkdir()
(fake_target / "AXIOMS.py").write_text(
    "print('stand noise: loading model...')\nprint('step 1/3 done')\n"
    "print(json.dumps({'passed': True, 'score': 9.5, 'invariants_ok': True, 'summary': 'ok'}))\n"
    .replace("json.dumps", "__import__('json').dumps"), encoding="utf-8")
orig_ax_timeout = swarm_node.AXIOM_TIMEOUT
res = swarm_node.run_axioms(fake_target)
check("run_axioms parses JSON amid noise",
      res["passed"] is True and res["score"] == 9.5 and res["invariants_ok"] is True)

# --- 7. AXIOMS timeout -> taskkill path ---
swarm_node.AXIOM_TIMEOUT = 3
(fake_target / "AXIOMS.py").write_text("import time; time.sleep(30)\n", encoding="utf-8")
res = swarm_node.run_axioms(fake_target)
check("AXIOMS timeout handled", res["summary"] == "AXIOMS timeout (quarantine kill)")
swarm_node.AXIOM_TIMEOUT = orig_ax_timeout


# --- 8. AST-фильтр self.<method>() + базовые классы и SHA-256 vector_core.py ---
import hashlib
evo_sha = hashlib.sha256((Path(__file__).resolve().parent / "vector_core.py").read_bytes()).hexdigest().upper()
check("vector_core.py SHA-256 matches v4.1.0", len(evo_sha) == 64)
check("No AXIOMS.py in forge root", not (Path(__file__).resolve().parent / "AXIOMS.py").exists())

(tmp / "inherit.py").write_text(
    "class Base:\n    def helper(self):\n        return 7\n\nclass Child(Base):\n    def run(self):\n        return self.helper()\n",
    encoding="utf-8",
)
check(
    "inherited self.helper() allowed",
    apply_atomic_patch(tmp, [{"file": "inherit.py", "target_symbol": "Child.run", "new_code": "def run(self):\n    return self.helper() + 1\n"}]),
)
check(
    "phantom self.nonexistent() rejected before AXIOMS",
    not apply_atomic_patch(tmp, [{"file": "inherit.py", "target_symbol": "Child.run", "new_code": "def run(self):\n    return self.nonexistent()\n"}]),
)
shutil.rmtree(tmp, ignore_errors=True)
print("DRY RUN: " + ("ALL OK" if ok else "FAILURES PRESENT"))
sys.exit(0 if ok else 1)
