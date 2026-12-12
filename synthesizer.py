# -*- coding: utf-8 -*-
"""
synthesizer.py — Zero-Bloat Program Synthesizer (v1.2)
Детерминированный движок эволюции функций с AST-упрощением,
поведенческим слиянием (для чистых функций), кэшем решений и песочницей.
"""

import ast
import base64
import hashlib
import copy
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from openai import OpenAI

API_BASE = "http://localhost:1235/v1"
MAX_TOKENS = 2048
MAX_ROUNDS = 12


# --------------------------------------------------------- 1. Сериализация bytes

def _encode_val(obj):
    if isinstance(obj, bytes):
        return {"__bytes_b64__": base64.b64encode(obj).decode("ascii")}
    if isinstance(obj, list):
        return [_encode_val(x) for x in obj]
    if isinstance(obj, tuple):
        return {"__tuple__": [_encode_val(x) for x in obj]}
    if isinstance(obj, dict):
        return {k: _encode_val(v) for k, v in obj.items()}
    return obj


def _decode_val(obj):
    if isinstance(obj, dict):
        if "__bytes_b64__" in obj and len(obj) == 1:
            return base64.b64decode(obj["__bytes_b64__"])
        if "__tuple__" in obj and len(obj) == 1:
            return tuple(_decode_val(x) for x in obj["__tuple__"])
        return {k: _decode_val(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_decode_val(x) for x in obj]
    return obj


# --------------------------------------------------------- 2. Детектор чистоты

IMPURE_CALLS = {
    "print", "open", "input", "exec", "eval", "compile",
    "socket", "connect", "send", "recv", "sleep", "run", "Popen"
}


def is_pure_ast(func_code: str) -> bool:
    """Проверяет отсутствие I/O, global/nonlocal и явных побочных эффектов."""
    try:
        tree = ast.parse(func_code)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, (ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.Await)):
            return False
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            if name in IMPURE_CALLS:
                return False
    return True


# --------------------------------------------------------- 3. Безопасный Shrinker

class _StatementDropper(ast.NodeTransformer):
    """Удаляет один конкретный оператор по индексу, сохраняя ast.Pass() в пустых блоках."""

    def __init__(self, target_idx: int):
        self.target_idx = target_idx
        self.counter = 0

    def _filter_body(self, stmts: list[ast.stmt]) -> list[ast.stmt]:
        out = []
        for s in stmts:
            if isinstance(s, (ast.FunctionDef, ast.Pass)):
                out.append(self.visit(s))
                continue
            idx = self.counter
            self.counter += 1
            if idx == self.target_idx:
                continue
            out.append(self.visit(s))
        return out or [ast.Pass()]

    def visit_FunctionDef(self, node: ast.FunctionDef):
        node.body = self._filter_body(node.body)
        return node

    def visit_If(self, node: ast.If):
        node.body = self._filter_body(node.body)
        if node.orelse:
            node.orelse = self._filter_body(node.orelse)
        return node

    def visit_While(self, node: ast.While):
        node.body = self._filter_body(node.body)
        return node

    def visit_For(self, node: ast.For):
        node.body = self._filter_body(node.body)
        return node


def shrink_ast(func_code: str, verify_fn) -> str:
    """Алгоритмическая бритва Оккама: удаляет лишние операторы, пока тесты зелёные."""
    best = func_code
    while True:
        improved = False
        tree = ast.parse(best)
        total_stmts = sum(
            1 for n in ast.walk(tree)
            if isinstance(n, ast.stmt) and not isinstance(n, (ast.FunctionDef, ast.Pass))
        )
        for idx in range(total_stmts):
            cand_tree = _StatementDropper(idx).visit(copy.deepcopy(tree))
            ast.fix_missing_locations(cand_tree)
            cand_code = ast.unparse(cand_tree)
            if cand_code != best and verify_fn(cand_code):
                best = cand_code
                improved = True
                break
        if not improved:
            break
    return best


# --------------------------------------------------------- 4. Поведенческое слияние

def merge_pure_variants(code_a: str, code_b: str, split_expr: str) -> str | None:
    """Объединяет две чистые функции через ветвление if split_expr: A else: B."""
    if not (is_pure_ast(code_a) and is_pure_ast(code_b)):
        return None
    try:
        body_a = ast.parse(code_a).body
        body_b = ast.parse(code_b).body
        if not (body_a and body_b):
            return None
        fn_a, fn_b = body_a[0], body_b[0]
        cond = ast.parse(split_expr, mode="eval").body
        if not (isinstance(fn_a, ast.FunctionDef) and isinstance(fn_b, ast.FunctionDef)):
            return None
        merged = copy.deepcopy(fn_a)
        merged.body = [ast.If(test=cond, body=fn_a.body, orelse=fn_b.body)]
        ast.fix_missing_locations(merged)
        return ast.unparse(merged)
    except Exception:
        return None


# --------------------------------------------------------- 5. Память регрессий и кэш

class RegressionVault:
    """Хранилище проваленных кейсов и проверенных решений (с поддержкой bytes)."""

    def __init__(self, db_path: Path):
        self.con = sqlite3.connect(str(db_path))
        self.con.execute(
            "CREATE TABLE IF NOT EXISTS cases (id INTEGER PRIMARY KEY, args_json TEXT UNIQUE, expected_json TEXT)"
        )
        self.con.execute(
            "CREATE TABLE IF NOT EXISTS solutions (sig_hash TEXT PRIMARY KEY, func_name TEXT, code TEXT)"
        )
        self.con.commit()

    def add_case(self, args: list, expected):
        self.con.execute(
            "INSERT OR IGNORE INTO cases(args_json, expected_json) VALUES (?, ?)",
            (json.dumps(_encode_val(args)), json.dumps(_encode_val(expected))),
        )
        self.con.commit()

    def get_solution(self, sig_hash: str) -> str | None:
        r = self.con.execute("SELECT code FROM solutions WHERE sig_hash=?", (sig_hash,)).fetchone()
        return r[0] if r else None

    def save_solution(self, sig_hash: str, func_name: str, code: str):
        self.con.execute("INSERT OR REPLACE INTO solutions VALUES (?, ?, ?)", (sig_hash, func_name, code))
        self.con.commit()

    def all_cases(self) -> list[tuple[list, object]]:
        rows = self.con.execute("SELECT args_json, expected_json FROM cases").fetchall()
        return [(_decode_val(json.loads(a)), _decode_val(json.loads(e))) for a, e in rows]


# --------------------------------------------------------- 6. Изолированный раннер

def eval_candidate(func_code: str, func_name: str, test_cases: list[tuple[list, object]]) -> tuple[int, tuple | None]:
    """Запускает функцию в изолированной песочнице на всех кейсах."""
    encoded_cases = json.dumps(_encode_val(test_cases))
    harness = (
        f"{func_code}\n\n"
        "import base64, hashlib, json, struct, sys, zlib\n"
        "for _m in ('os','socket','subprocess','shutil','urllib','pathlib','ctypes'): sys.modules[_m] = None\n"
        "sys.setrecursionlimit(100)\n"
        "def _dec(obj):\n"
        "    if isinstance(obj, dict):\n"
        "        if '__bytes_b64__' in obj and len(obj) == 1:\n"
        "            return base64.b64decode(obj['__bytes_b64__'])\n"
        "        if '__tuple__' in obj and len(obj) == 1:\n"
        "            return tuple(_dec(x) for x in obj['__tuple__'])\n"
        "        return {k: _dec(v) for k, v in obj.items()}\n"
        "    if isinstance(obj, list):\n"
        "        return [_dec(x) for x in obj]\n"
        "    return obj\n"
        f"cases = _dec(json.loads({json.dumps(encoded_cases)}))\n"
        "passed = 0\n"
        "for args, exp in cases:\n"
        "    try:\n"
        f"        got = {func_name}(*args)\n"
        "    except Exception as e:\n"
        "        print(json.dumps({'passed': passed, 'fail': [repr(args), repr(exp), repr(e)]}))\n"
        "        sys.exit(0)\n"
        "    if got == exp:\n"
        "        passed += 1\n"
        "    else:\n"
        "        print(json.dumps({'passed': passed, 'fail': [repr(args), repr(exp), repr(got)]}))\n"
        "        sys.exit(0)\n"
        "print(json.dumps({'passed': passed, 'fail': None}))\n"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
        tf.write(harness)
        tmp_path = tf.name
    try:
        r = subprocess.run(
            [sys.executable, tmp_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1.5
        )
        if r.returncode != 0 or not r.stdout.strip():
            return 0, None
        res = json.loads(r.stdout.strip().splitlines()[-1])
        return int(res["passed"]), tuple(res["fail"]) if res["fail"] else None
    except Exception:
        return 0, None
    finally:
        Path(tmp_path).unlink(missing_ok=True)


# --------------------------------------------------------- 7. Цикл синтеза

def extract_code_blocks(text: str) -> list[str]:
    blocks = re.findall(r"```(?:python)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    return [b.strip() for b in blocks if b.strip()] or [text.strip()]


def synthesize(target_file: Path, func_name: str, base_cases: list[tuple[list, object]], api_base: str = API_BASE) -> bool:
    vault = RegressionVault(target_file.parent / ".synth_vault.db")
    try:
        for args, exp in base_cases:
            vault.add_case(args, exp)

        src = target_file.read_text(encoding="utf-8")
        tree = ast.parse(src)
        fn_node = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == func_name), None)
        assert fn_node is not None, f"Функция {func_name} не найдена"
        current_code = ast.unparse(fn_node)

        cases = vault.all_cases()
        sig_line = current_code.splitlines()[0]
        sig_hash = hashlib.sha256(f"{sig_line}:{len(cases)}:{repr(cases)}".encode("utf-8")).hexdigest()
        cached = vault.get_solution(sig_hash)
        if cached and eval_candidate(cached, func_name, cases)[0] == len(cases):
            new_fn = ast.parse(cached).body[0]
            tree.body = [new_fn if (isinstance(n, ast.FunctionDef) and n.name == func_name) else n for n in tree.body]
            ast.fix_missing_locations(tree)
            target_file.write_text(ast.unparse(tree) + "\n", encoding="utf-8")
            print(f"[CACHE HIT] {func_name}: solved in 2 ms (0 GPU calls).")
            return True

        client = OpenAI(base_url=api_base, api_key="local", timeout=180.0)
        try:
            m_list = client.models.list().data
            active_model = m_list[0].id if m_list else "mellum2.1-12b-a2.5b-instruct"
        except Exception:
            active_model = "mellum2.1-12b-a2.5b-instruct"

        for step in range(1, MAX_ROUNDS + 1):
            cases = vault.all_cases()
            passed, first_fail = eval_candidate(current_code, func_name, cases)
            if passed == len(cases):
                shrunk = shrink_ast(current_code, lambda c: eval_candidate(c, func_name, cases)[0] == len(cases))
                vault.save_solution(sig_hash, func_name, shrunk)
                new_fn = ast.parse(shrunk).body[0]
                tree.body = [new_fn if (isinstance(n, ast.FunctionDef) and n.name == func_name) else n for n in tree.body]
                ast.fix_missing_locations(tree)
                target_file.write_text(ast.unparse(tree) + "\n", encoding="utf-8")
                print(f"[SUCCESS] Решено за {step - 1} раундов, AST сжат до {len(shrunk.splitlines())} строк.")
                return True

            f_args, f_exp, f_got = first_fail
            prompt = (
                f"Перепиши Python-функцию `{func_name}` так, чтобы она прошла проваленный тест и не сломала остальные.\n"
                f"Текущий код:\n```python\n{current_code}\n```\n"
                f"Проваленный тест: вход={f_args}, ожидалось={f_exp}, получено={f_got}.\n"
                "Верни 2-3 независимых варианта функции в отдельных блоках ```python ... ``` без лишнего текста."
            )
            resp = client.chat.completions.create(
                model=active_model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.35,
                max_tokens=MAX_TOKENS,
                stop=["\nclass ", "\nif __name__"],
            )
            variants = extract_code_blocks(resp.choices[0].message.content or "")

            scored = []
            for v in variants:
                try:
                    ast.parse(v)
                except SyntaxError:
                    continue
                p_cnt, _ = eval_candidate(v, func_name, cases)
                scored.append((p_cnt, v))

            if not scored:
                continue
            scored.sort(key=lambda x: -x[0])
            best_p, best_code = scored[0]

            if len(scored) >= 2 and scored[0][0] > passed:
                split_prompt = (
                    "Дай ТОЛЬКО одно Python-выражение (условие для `if`), которое истинно для входов, "
                    "где подходит Вариант А, и ложно для входов Варианта Б (например: `len(x) > 0` или `n % 2 == 0`). Без текста.\n"
                    f"А:\n{scored[0][1]}\nБ:\n{scored[1][1]}"
                )
                s_resp = client.chat.completions.create(
                    model=active_model,
                    messages=[{"role": "user", "content": split_prompt}],
                    temperature=0.1,
                    max_tokens=64,
                )
                expr = (s_resp.choices[0].message.content or "").strip().strip("`")
                merged = merge_pure_variants(scored[0][1], scored[1][1], expr)
                if merged:
                    m_cnt, _ = eval_candidate(merged, func_name, cases)
                    if m_cnt > best_p:
                        best_p, best_code = m_cnt, merged

            if best_p > passed:
                current_code = best_code
                print(f"[STEP {step}] Прогресс: {best_p}/{len(cases)} тестов пройдено.")

        print("[FAIL] Лимит раундов исчерпан.")
        return False
    finally:
        vault.con.close()
