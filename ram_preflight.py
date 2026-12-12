"""ram_preflight.py - Full In-Memory RAM Tournament for ZeroForge v6.5.0."""

import ast
import importlib.util
from pathlib import Path
import sys
import textwrap
import types
from typing import Dict, List, Optional, Sequence, Tuple
from canonical_ast import compute_canonical_ast_hash, measure_complexity_penalty

DANGEROUS_IMPORTS = {"subprocess", "shutil", "socket", "ctypes"}
DANGEROUS_CALLS = {"eval", "exec", "compile", "__import__"}

def _collect_class_methods(tree: ast.AST) -> Dict[str, set]:
    return {n.name: {m.name for m in n.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))} for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}

def _check_phantom_self_calls(func_node: ast.AST, allowed_methods: set) -> Optional[str]:
    for node in ast.walk(func_node):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id == "self":
                if node.func.attr not in allowed_methods and not node.func.attr.startswith("__"):
                    return f"Phantom self.{node.func.attr}() call in RAM preflight"
    return None

def _splice_symbol_in_ram(orig_src: str, target_symbol: str, new_code: str) -> Optional[str]:
    tree = ast.parse(orig_src)
    lines = orig_src.splitlines(keepends=True)
    parts = target_symbol.split(".")
    target_node = None
    if len(parts) == 1:
        target_node = next((n for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == parts[0]), None)
    elif len(parts) == 2:
        cls = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == parts[0]), None)
        if cls:
            target_node = next((m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and m.name == parts[1]), None)
    if target_node is None or not hasattr(target_node, "lineno") or not hasattr(target_node, "end_lineno"):
        return None
    start = min([target_node.lineno - 1] + [d.lineno - 1 for d in getattr(target_node, "decorator_list", [])])
    indented = textwrap.indent(textwrap.dedent(new_code).strip("\n"), " " * target_node.col_offset) + "\n"
    return "".join(lines[:start]) + indented + "".join(lines[target_node.end_lineno:])

def _run_axioms_in_ram(target: Path, patched_sources: Dict[str, str]) -> Tuple[bool, float, str]:
    axioms_path = Path(target) / "AXIOMS.py"
    if not axioms_path.is_file():
        return True, 0.0, "NO_AXIOMS"
    saved_modules, root_str = {}, str(Path(target).resolve())
    added_sys = root_str not in sys.path
    if added_sys:
        sys.path.insert(0, root_str)
    try:
        for rel, code in patched_sources.items():
            mod_name = Path(rel).stem
            if mod_name in sys.modules:
                saved_modules[mod_name] = sys.modules[mod_name]
            mod = types.ModuleType(mod_name)
            mod.__file__ = str(Path(target) / rel)
            exec(compile(code, mod.__file__, "exec"), mod.__dict__)
            sys.modules[mod_name] = mod
        spec = importlib.util.spec_from_file_location("_ram_axioms_eval", str(axioms_path))
        ax_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ax_mod)
        ast_map = getattr(ax_mod, "BASELINE_AST_MAP", None)
        counts = None
        if hasattr(ax_mod, "check_static_invariants"):
            try: counts = ax_mod.check_static_invariants(Path(target), overrides=patched_sources)
            except TypeError:
                try: counts = ax_mod.check_static_invariants(Path(target))
                except TypeError: counts = ax_mod.check_static_invariants()
        if hasattr(ax_mod, "check_runtime_behavior"): ax_mod.check_runtime_behavior()
        elif hasattr(ax_mod, "check_functional_behavior"): ax_mod.check_functional_behavior()
        if isinstance(ast_map, dict) and isinstance(counts, dict):
            base_tot = sum(ast_map.values())
            cur_tot = sum(counts.values())
            if cur_tot > base_tot:
                return False, 0.0, f"RAM_AST_BLOAT: {cur_tot} > {base_tot}"
            saved = base_tot - cur_tot
            off = float(getattr(ax_mod, "SCORE_OFFSET", 5.0))
            step = float(getattr(ax_mod, "SCORE_STEP", 0.025))
            return True, round(off + saved * step, 4), f"RAM_AXIOMS_OK | TOTAL_AST: {base_tot}->{cur_tot} | saved={saved}"
        base_nodes = getattr(ax_mod, "BASELINE_AST_NODES", None)
        if isinstance(base_nodes, int) and len(patched_sources) == 1:
            cur_nodes = sum(1 for _ in ast.walk(ast.parse(next(iter(patched_sources.values())))))
            if cur_nodes > base_nodes:
                return False, 0.0, f"RAM_AST_BLOAT: {cur_nodes} > {base_nodes}"
            saved = base_nodes - cur_nodes
            return True, round(min(10.0, max(1.0, 5.0 + saved * 0.025)), 4), f"RAM_AXIOMS_OK | AST_NODES: {base_nodes}->{cur_nodes} | saved={saved}"
        return True, 5.0, "RAM_AXIOMS_OK"
    except Exception as exc:
        return False, 0.0, f"RAM_AXIOMS_FAIL: {type(exc).__name__}: {exc}"
    finally:
        for rel in patched_sources:
            mn = Path(rel).stem
            if mn in saved_modules: sys.modules[mn] = saved_modules[mn]
            else: sys.modules.pop(mn, None)
        if added_sys and root_str in sys.path: sys.path.remove(root_str)

def ram_preflight_tournament(target: Path, candidates: Sequence[dict], db=None, candidate_budget: int = 2) -> Tuple[List[dict], List[str]]:
    approved, rejections, seen_hashes, file_cache = [], [], set(), {}
    for cand in list(candidates)[: max(1, min(2, int(candidate_budget)))]:
        if not isinstance(cand, dict): continue
        edits = [e for e in (cand.get("edits") or []) if isinstance(e, dict)]
        if not edits or len(edits) > 3 or any(Path(str(e.get("file", ""))).name == "AXIOMS.py" for e in edits): continue
        combined = "\n".join(str(e.get("new_code", "")) for e in edits)
        try: ahash = compute_canonical_ast_hash(combined)
        except SyntaxError as exc: rejections.append(f"SyntaxError: {exc.msg}"); continue
        if (db and db.is_duplicate(ahash)) or ahash in seen_hashes: continue
        seen_hashes.add(ahash)
        patched_sources, ok_cand = {}, True
        for ed in edits:
            rel, sym, new_src = str(ed.get("file", "")).strip(), str(ed.get("target_symbol", "")).strip(), str(ed.get("new_code", ""))
            if not rel or not sym or not new_src.strip(): ok_cand = False; break
            if rel not in file_cache:
                fp = Path(target) / rel
                if not fp.is_file(): ok_cand = False; break
                ot = fp.read_text(encoding="utf-8")
                file_cache[rel] = (ot, _collect_class_methods(ast.parse(ot)))
            ot, cls_m = file_cache[rel]
            spliced = _splice_symbol_in_ram(patched_sources.get(rel, ot), sym, new_src)
            if spliced is None: rejections.append(f"Symbol {sym} not found"); ok_cand = False; break
            try: ft = ast.parse(spliced, filename=rel)
            except SyntaxError as exc: rejections.append(f"SyntaxError in {sym}: {exc.msg}"); ok_cand = False; break
            if any(isinstance(n, ast.Import) and any(a.name.split(".")[0] in DANGEROUS_IMPORTS for a in n.names) for n in ast.walk(ft)): ok_cand = False; break
            if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in DANGEROUS_CALLS for n in ast.walk(ft)): ok_cand = False; break
            if "." in sym and sym.split(".", 1)[0] in cls_m:
                ph = _check_phantom_self_calls(ast.parse(textwrap.dedent(new_src)), cls_m[sym.split(".", 1)[0]])
                if ph: rejections.append(ph); ok_cand = False; break
            patched_sources[rel] = spliced
        if not ok_cand: continue
        ram_ok, ram_score, ram_summary = _run_axioms_in_ram(target, patched_sources)
        if not ram_ok: rejections.append(ram_summary); continue
        pen, _ = measure_complexity_penalty(combined)
        approved.append({**cand, "_ram_score": round(ram_score - pen, 4), "_ram_raw_score": ram_score, "_ram_summary": ram_summary, "_ram_ahash": ahash})
    approved.sort(key=lambda c: -c.get("_ram_score", 0.0))
    return approved, rejections

def evaluate_micro_op_candidates_in_ram(target: Path, card: dict, candidates: Sequence[dict], best_score: float = 0.0) -> Tuple[Optional[dict], str]:
    from micro_op_vm import MicroOpVM
    from vc05_codec import Vc05ProtocolError
    dims = max(1, min(16, int(card.get("dims") or 4)))
    vm = MicroOpVM(dims=dims, max_steps=32)
    ax_path = Path(target) / "AXIOMS.py"
    eval_fn = None
    if ax_path.is_file():
        spec = importlib.util.spec_from_file_location("_ram_vm_axioms", str(ax_path))
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        eval_fn = getattr(mod, "eval_bytecode", None)
    best_win, last_err = None, "NO_VALID_BYTECODE"
    for cand in list(candidates)[:2]:
        if not isinstance(cand, dict): continue
        raw_bc = cand.get("bytecode_hex") or cand.get("bytecode") or ""
        if not raw_bc and cand.get("edits"):
            raw_bc = str((cand["edits"][0] or {}).get("new_code", "")).strip()
        try:
            clean_hex = "".join(ch for ch in raw_bc.replace("0x", "").replace("0X", "") if ch in "0123456789abcdefABCDEF") if isinstance(raw_bc, str) else ""
            bc = bytes.fromhex(clean_hex) if isinstance(raw_bc, str) else bytes(int(x) & 0xFF for x in raw_bc)
            if len(bc) < 16 or len(bc) > 64:
                last_err = f"Bytecode length {len(bc)} out of 16..64"; continue
            vm.validate_bytecode(bc)
            out_reg = vm.execute(bc, [0.5] * dims)
            sc = float(eval_fn(bc, out_reg)) if callable(eval_fn) else round(sum(out_reg) / dims, 4)
            if sc > best_score and (best_win is None or sc > best_win["score"]):
                best_win = {"cand": cand, "edits": [], "micro_op_bytes": bc, "score": sc, "raw_score": sc, "diff": f"micro_op_bytecode({len(bc)}B)", "res": {"passed": True, "invariants_ok": True, "score": sc, "summary": f"RAM_VM_OK len={len(bc)}B score={sc:.4f}"}}
            else:
                last_err = f"RAM_VM_NO_GAIN score={sc:.4f} <= {best_score:.4f}"
        except (ValueError, Vc05ProtocolError) as exc:
            last_err = f"RAM_VM_REJECT: {exc}"
    if best_win is not None:
        return best_win, best_win["res"]["summary"]
    return None, last_err

def ram_evolve_micro_op_bytecode(target: Path, card: dict, ticks: int = 2500) -> Optional[dict]:
    from micro_op_vm import MAX_OPCODE, MicroOpVM, OP_NOP
    from vector_core import VectorCore
    dims = max(1, min(16, int(card.get("dims") or 4)))
    n_ops = 4
    vm = MicroOpVM(dims=dims, max_steps=32)
    ax_path = Path(target) / "AXIOMS.py"
    eval_fn = None
    if ax_path.is_file():
        spec = importlib.util.spec_from_file_location("_ram_ev_axioms", str(ax_path))
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        eval_fn = getattr(mod, "eval_bytecode", None)
    if not callable(eval_fn):
        return None
    vc = VectorCore(dims=n_ops * 2, num_arms=8, num_objectives=2, seed=0x5EED661)
    best_bc, best_sc = b"", 0.0
    for _ in range(max(200, int(ticks))):
        arm, vec = vc.ask_vec()
        buf = bytearray(16)
        for k in range(n_ops):
            op = int(round(vec[k * 2] * MAX_OPCODE))
            dst = int(round(vec[k * 2 + 1] * (dims * dims - 1))) // dims
            src = int(round(vec[k * 2 + 1] * (dims * dims - 1))) % dims
            buf[k * 2] = op
            buf[k * 2 + 1] = ((dst & 0x0F) << 4) | (src & 0x0F)
        bc = bytes(buf)
        try:
            vm.validate_bytecode(bc)
            sc = float(eval_fn(bc, None))
        except Exception:
            sc = 0.0
        norm = max(0.0, min(1.0, sc / 15.0))
        vc.tell_vec(arm, vec, (norm, 1.0), norm)
        if sc > best_sc:
            best_sc, best_bc = sc, bc
    if best_sc > 0.0 and best_bc:
        return {"rationale": f"VectorCore RAM synthesis ({ticks} ticks)", "bytecode_hex": best_bc.hex()}
    return None
