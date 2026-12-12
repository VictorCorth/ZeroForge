# -*- coding: utf-8 -*-
"""
ast_surgeon.py — смысловая свертка проекта с графом вызовов и атомарная хирургия кода.

Модуль для эволюционного движка: строит компактный скелет проекта (AST + граф
вызовов), извлекает точные символы и применяет атомарные микро-патчи с
мгновенной проверкой компиляции и откатом при любой ошибке.
"""

import ast
import os
import sys
import textwrap
from pathlib import Path

# Директории, которые игнорируются при свертке проекта.
IGNORED_DIRS = {".git", "swarm_logs", "archives", "__pycache__", ".venv", "venv", "node_modules"}


def _iter_py_files(target_dir):
    """Итератор по всем .py файлам проекта (без игнорируемых директорий)."""
    root = Path(target_dir)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS]
        for name in filenames:
            focus_env = os.environ.get("FORGE_FOCUS_FILES", "").strip()
            if focus_env and name not in {x.strip() for x in focus_env.split(",") if x.strip()}:
                continue
            if name.endswith(".py"):
                yield Path(dirpath) / name


def _rel(p, target_dir):
    try:
        return str(Path(p).relative_to(target_dir)).replace("\\", "/")
    except ValueError:
        return str(p)


def _collect_calls_and_names(tree):
    """Собирает имена вызовов и обращений к именам (граф вызовов узла)."""
    calls, names = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name):
                calls.add(f.id)
            elif isinstance(f, ast.Attribute):
                calls.add(f.attr)
        elif isinstance(node, ast.Name):
            names.add(node.id)
    return sorted(calls), sorted(names - calls)


def build_project_skeleton(target_dir, frozen_symbols=None):
    """
    Строит компактную карту проекта: глобальные константы, классы, сигнатуры
    функций/методов с номерами строк, docstrings и граф вызовов.
    frozen_symbols — имена в режиме Soft-Freeze: для них выводится только
    публичная сигнатура, без docstrings, calls и names.
    Возвращает dict вида:
    {
      "files": {
        "path/file.py": {
           "constants": [{"name": ..., "line": ...}],
           "classes": [{"name": ..., "line": ..., "docstring": ..., "methods": [...]}],
           "functions": [{"name": ..., "line": ..., "signature": ..., "docstring": ...,
                          "calls": [...], "names": [...]}]
        }, ...
    }
    """
    frozen = set(frozen_symbols or [])
    skeleton = {"files": {}}
    for path in _iter_py_files(target_dir):
        rel = _rel(path, target_dir)
        try:
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src)
        except (SyntaxError, UnicodeDecodeError):
            continue

        entry = {"constants": [], "classes": [], "functions": []}

        for node in tree.body:
            # Глобальные константы: Assign / AnnAssign с простыми целями.
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    if isinstance(t, ast.Name):
                        calls, names = _collect_calls_and_names(node)
                        entry["constants"].append(
                            {"name": t.id, "line": node.lineno,
                             "calls": calls, "names": names}
                        )
            elif isinstance(node, ast.ClassDef):
                methods = []
                for m in node.body:
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        args = [a.arg for a in m.args.args]
                        methods.append({
                            "name": m.name, "line": m.lineno,
                            "signature": "%s.%s(%s)" % (node.name, m.name, ", ".join(args)),
                            "calls": _collect_calls_and_names(m)[0],
                        })
                entry["classes"].append({
                    "name": node.name, "line": node.lineno,
                    "docstring": ast.get_docstring(node),
                    "methods": methods,
                })
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in frozen:
                    entry["functions"].append({
                        "name": node.name, "line": node.lineno,
                        "signature": "%s(%s)" % (node.name, ", ".join(
                            a.arg for a in node.args.args)),
                        "frozen": True,
                    })
                    continue
                calls, names = _collect_calls_and_names(node)
                entry["functions"].append({
                    "name": node.name, "line": node.lineno,
                    "signature": "%s(%s)" % (node.name, ", ".join(
                        a.arg for a in node.args.args)),
                    "docstring": ast.get_docstring(node),
                    "calls": calls, "names": names,
                })

        skeleton["files"][rel] = entry
    return skeleton


def _find_node(tree, symbol_name):
    """Ищет узел по имени: 'func', 'Class', 'Class.method' или глобальное присваивание."""
    if "." in symbol_name:
        cls_name, meth_name = symbol_name.split(".", 1)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == cls_name:
                for m in node.body:
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and m.name == meth_name:
                        return m
        return None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and node.name == symbol_name:
            return node
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name) and t.id == symbol_name:
                    return node
    matches = [
        m for node in tree.body if isinstance(node, ast.ClassDef)
        for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and m.name == symbol_name
    ]
    return matches[0] if len(matches) == 1 else None


def extract_symbol(file_path, symbol_name):
    """Извлекает точный исходный код символа (функции/метода/класса/присваивания)."""
    src = Path(file_path).read_text(encoding="utf-8")
    tree = ast.parse(src)
    node = _find_node(tree, symbol_name)
    if node is None:
        return None
    return ast.get_source_segment(src, node)



def _find_phantom_self_call(tree: ast.AST) -> str | None:
    class_defs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}

    def _collect_known(cls_node: ast.ClassDef, visited: set[str]) -> set[str]:
        if cls_node.name in visited:
            return set()
        visited.add(cls_node.name)
        known = {
            m.name for m in cls_node.body
            if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for sub in ast.walk(cls_node):
            if isinstance(sub, ast.Assign):
                for tgt in sub.targets:
                    if isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Name) and tgt.value.id == "self":
                        known.add(tgt.attr)
            elif isinstance(sub, ast.AnnAssign):
                tgt = sub.target
                if isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Name) and tgt.value.id == "self":
                    known.add(tgt.attr)
        for base in cls_node.bases:
            base_name = base.id if isinstance(base, ast.Name) else (base.attr if isinstance(base, ast.Attribute) else None)
            if base_name and base_name in class_defs:
                known |= _collect_known(class_defs[base_name], visited)
        return known

    for node in class_defs.values():
        known = _collect_known(node, set())
        for m in node.body:
            if not isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for call in ast.walk(m):
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
                    if isinstance(call.func.value, ast.Name) and call.func.value.id == "self":
                        if call.func.attr not in known:
                            return f"{node.name}.{call.func.attr}"
    return None

def apply_atomic_patch(target_dir, edits, errors_out=None):
    def _fail(msg: str) -> bool:
        if isinstance(errors_out, list):
            errors_out.append(msg)
        return False
    """
    Атомарно применяет список из 1–3 правок:
        [{"file": "...", "target_symbol": "...", "new_code": "..."}, ...]
    Для каждой правки находит границы узла (lineno..end_lineno, включая
    decorator_list), выравнивает отступ и заменяет код. Все правки применяются
    в памяти; затем каждый изменённый файл компилируется. При SyntaxError —
    полный откат (файлы не трогаются).
    Возвращает True при успехе, False при ошибке.
    """
    if not edits or len(edits) > 3:
        return _fail('edits count must be 1..3')

    # Нормализация ключей: "symbol" / "target" -> "target_symbol".
    normalized = []
    for e in edits:
        if not isinstance(e, dict):
            return False
        if "target_symbol" not in e:
            for alt in ("symbol", "target"):
                if alt in e:
                    e = dict(e)
                    e["target_symbol"] = e.pop(alt)
                    break
        if not all(k in e for k in ("file", "target_symbol", "new_code")):
            return False
        normalized.append(e)
    edits = normalized

    root = Path(target_dir)
    # Считываем все затрагиваемые файлы заранее.
    touched = {}
    for e in edits:
        fp = root / e["file"]
        if fp not in touched:
            if not fp.is_file():
                return _fail(f'file not found: {e.get("file")}')
            touched[fp] = fp.read_text(encoding="utf-8")

    plan = {}  # fp -> список (start_line, end_line, replacement)
    # Группируем правки по файлам и проверяем пересечение диапазонов строк.
    by_file = {}
    for e in edits:
        by_file.setdefault(root / e["file"], []).append(e)
    for fp, file_edits in by_file.items():
        ranges = []
        for e in file_edits:
            src = touched[fp]
            try:
                tree = ast.parse(src)
            except SyntaxError:
                return False
            node = _find_node(tree, e["target_symbol"])
            if node is None:
                return _fail(f'symbol not found in {fp.name}: {e.get("target_symbol")}')
            # Границы узла: включая декораторы.
            start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
            end = node.end_lineno
            ranges.append((start, end))
        # Явная проверка наложений: перекрывающиеся правки отклоняются.
        for i in range(len(ranges)):
            for j in range(i + 1, len(ranges)):
                a, b = ranges[i], ranges[j]
                if a[0] <= b[1] and b[0] <= a[1]:
                    print("[apply_atomic_patch] Отклонено: правки в %s пересекаются "
                          "(строки %d-%d и %d-%d)" % (fp.name, a[0], a[1], b[0], b[1]),
                          file=sys.stderr)
                    return False

    for e in edits:
        fp = root / e["file"]
        src = touched[fp]
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return False
        node = _find_node(tree, e["target_symbol"])
        if node is None:
            return False
        # Границы узла: включая декораторы.
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        end = node.end_lineno
        lines = src.splitlines(keepends=True)
        old_block = "".join(lines[start - 1:end])
        # Базовый отступ заменяемого узла (учитывая декораторы).
        base_indent = " " * getattr(node, "col_offset", 0)
        new_code = textwrap.dedent(e["new_code"]).rstrip("\n")
        # Выравниваем новый код под исходный отступ.
        new_lines = []
        for ln in new_code.splitlines():
            if ln.strip():
                new_lines.append(base_indent + ln)
            else:
                new_lines.append(ln)
        replacement = "\n".join(new_lines) + "\n"
        plan.setdefault(fp, []).append((start, end, replacement, old_block))

    # Применяем правки в памяти (с конца файла к началу, чтобы номера строк не съезжали).
    new_contents = dict(touched)
    for fp, ops in plan.items():
        lines = new_contents[fp].splitlines(keepends=True)
        for start, end, replacement, old_block in sorted(ops, key=lambda o: -o[0]):
            lines[start - 1:end] = [replacement]
        new_contents[fp] = "".join(lines)

    # Мгновенная проверка компиляции всех изменённых файлов.
    try:
        for fp, content in new_contents.items():
            compile(content, str(fp), "exec")
            phantom = _find_phantom_self_call(ast.parse(content))
            if phantom:
                return _fail(f"phantom self.{phantom.split('.', 1)[1]}() call in {phantom.split('.', 1)[0]}")
    except SyntaxError as exc:
        return _fail(f'SyntaxError after patch: {exc}')

    # Атомарная запись на диск.
    for fp, content in new_contents.items():
        fp.write_text(content, encoding="utf-8")
    return True
