# -*- coding: utf-8 -*-
"""
Canonical AST-хеш и штраф сложности (Muzzle / CBF) — v4.0.

compute_canonical_ast_hash: обезличивает ТОЛЬКО реальные локальные
переменные и аргументы функций (var_0, var_1, ...), вырезает docstrings
и вычисляет SHA-256 от нормализованного ast.dump(). Имена вызываемых
функций, модулей, встроенные функции (len, min, max, range, isinstance,
Exception и т.д.) и константы в ВЕРХНЕМ_РЕГИСТРЕ не трогаются.
Позволяет отсекать семантические дубликаты за ~0.5 мс.

measure_complexity_penalty: подсчитывает строки и ветвления
(If, For, While, Try, With, BoolOp) для ограничителя Muzzle / CBF.
"""

import ast
import builtins
import hashlib
import re


_BUILTIN_NAMES = set(dir(builtins))
_UPPER_CONST_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


class CanonicalTransformer(ast.NodeTransformer):
    """Обезличивает только локальные переменные и аргументы функций."""

    def __init__(self, tree=None):
        self.counter = 0
        self._map = {}
        self._keep = set()          # имена, которые нельзя обезличивать
        self._call_func_ids = set() # id() узлов Name внутри ast.Call.func
        self._scopes = [set()]      # стек локальных областей; [0] — модуль
        if tree is not None:
            self._collect_keeps(tree)

    # --- сбор имён, которые нельзя обезличивать ---
    def _collect_keeps(self, tree):
        keep = self._keep
        call_ids = self._call_func_ids
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                f = node.func
                if isinstance(f, ast.Name):
                    keep.add(f.id)
                    call_ids.add(id(f))
                elif isinstance(f, ast.Attribute):
                    # корень цепочки атрибутов: модуль/объект
                    root = f
                    while isinstance(root, ast.Attribute):
                        root = root.value
                    if isinstance(root, ast.Name):
                        keep.add(root.id)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for a in node.names:
                    keep.add(a.asname or a.name.split(".")[0])
                    if a.asname:
                        keep.add(a.asname)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                   ast.ClassDef)):
                keep.add(node.name)
            if isinstance(node, ast.Name) and _UPPER_CONST_RE.match(node.id):
                keep.add(node.id)

    # --- docstrings ---
    def _strip_docstring(self, node):
        if (node.body and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)):
            node.body = node.body[1:] or [ast.Pass()]
        return node

    def visit_FunctionDef(self, node):
        self._push_scope(node)
        self.generic_visit(node)
        self._pop_scope()
        return self._strip_docstring(node)

    def visit_AsyncFunctionDef(self, node):
        return self.visit_FunctionDef(node)

    def visit_ClassDef(self, node):
        self.generic_visit(node)
        return self._strip_docstring(node)

    def visit_Module(self, node):
        self.generic_visit(node)
        return self._strip_docstring(node)

    # --- области видимости ---
    def _push_scope(self, node):
        loc = set()
        a = node.args
        for arg in (list(getattr(a, "posonlyargs", [])) + list(a.args)
                    + list(a.kwonlyargs or [])):
            loc.add(arg.arg)
        if a.vararg:
            loc.add(a.vararg.arg)
        if a.kwarg:
            loc.add(a.kwarg.arg)
        # Локальные привязки: присваивания, for/with-цели, comprehensions,
        # aug-присваивания (всё это Name с ctx=Store).
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                loc.add(n.id)
        self._scopes.append(loc)

    def _pop_scope(self):
        if len(self._scopes) > 1:
            self._scopes.pop()

    def _anon(self, name):
        if name not in self._map:
            self._map[name] = "var_%d" % self.counter
            self.counter += 1
        return self._map[name]

    def _should_keep(self, name):
        if (name in self._keep or name in _BUILTIN_NAMES
                or _UPPER_CONST_RE.match(name)):
            return True
        # Имя есть в какой-нибудь локальной области?
        return not any(name in scope for scope in self._scopes)

    def visit_Name(self, node):
        if id(node) in self._call_func_ids:
            return node  # вызываемая функция — не обезличиваем
        if self._should_keep(node.id):
            return node
        node.id = self._anon(node.id)
        return node

    def visit_arg(self, node):
        if (node.arg in self._keep or node.arg in _BUILTIN_NAMES
                or _UPPER_CONST_RE.match(node.arg)):
            return node
        node.arg = self._anon(node.arg)
        return node


def compute_canonical_ast_hash(code_str):
    """SHA-256 от нормализованного ast.dump() обезличенного дерева."""
    tree = ast.parse(code_str)
    transformer = CanonicalTransformer(tree)
    transformer.visit(tree)
    ast.fix_missing_locations(tree)
    normalized = ast.dump(tree)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


BRANCH_TYPES = (ast.If, ast.For, ast.While, ast.Try, ast.With,
                ast.AsyncFor, ast.AsyncWith)


def measure_complexity_penalty(code_str, line_norm=65, branch_norm=18,
                               penalty_per_unit=1.0):
    """
    Подсчитывает строки и ветвления. Возвращает штраф:
    -2.0 балла за каждые 30 строк/10 ветвлений сверх нормы.
    """
    lines = len([l for l in code_str.splitlines() if l.strip()])
    branches = 0
    try:
        tree = ast.parse(code_str)
    except SyntaxError:
        tree = None
    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, BRANCH_TYPES):
                branches += 1
            elif isinstance(node, ast.BoolOp):
                branches += len(node.values) - 1
    excess_lines = max(0, lines - line_norm)
    excess_branches = max(0, branches - branch_norm)
    penalty = (excess_lines / line_norm + excess_branches / branch_norm) \
        * penalty_per_unit
    return round(penalty, 3), {"lines": lines, "branches": branches}
