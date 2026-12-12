# -*- coding: utf-8 -*-
"""test_forge_v4.py — самотестирование движка v6.2 во временной директории."""

import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import json
import os
import shutil
import tempfile
from pathlib import Path

FORGE = Path(__file__).resolve().parent
sys.path.insert(0, str(FORGE))

from ast_surgeon import apply_atomic_patch, extract_symbol, \
    build_project_skeleton
from canonical_ast import compute_canonical_ast_hash, measure_complexity_penalty
from forge_db import ForgeDB

PASS = []


def check(name, cond):
    PASS.append((name, bool(cond)))
    print("[%s] %s" % ("OK " if cond else "FAIL", name))


tmp = tempfile.mkdtemp(prefix="forge_v4_")
tmp = Path(tmp) / "proj"
tmp.mkdir(parents=True)
(tmp / "alpha.py").write_text(
    "import asyncio\n"
    "LIMIT = 10\n"
    "def send_loop(sock, items):\n"
    "    \"\"\"Отправка.\"\"\"\n"
    "    out = []\n"
    "    for it in items:\n"
    "        if it is None:\n"
    "            continue\n"
    "        out.append(sock + it)\n"
    "    return out\n"
    "class Mux:\n"
    "    def rebind(self, addr):\n"
    "        self.addr = addr\n"
    "        return True\n", encoding="utf-8")

# 1. apply_atomic_patch: замена метода с выравниванием отступа.
edits = [{"file": "alpha.py", "target_symbol": "Mux.rebind",
          "new_code": "def rebind(self, addr):\n"
                      "    self.addr = addr\n"
                      "    self.port = 1\n"
                      "    return True\n"}]
ok = apply_atomic_patch(tmp, edits)
src = (tmp / "alpha.py").read_text(encoding="utf-8")
check("apply_atomic_patch applies method patch", ok and "self.port = 1" in src)
check("indent preserved", "    self.port = 1" in src)

# 2. Атомарный откат при SyntaxError.
bad = [{"file": "alpha.py", "target_symbol": "send_loop",
        "new_code": "def send_loop(sock, items):\n    return (((((\n"}]
ok = apply_atomic_patch(tmp, bad)
src_after = (tmp / "alpha.py").read_text(encoding="utf-8")
check("SyntaxError -> atomic rollback", not ok and "((((((\n" not in src_after)

# 3. Канонический AST-хеш: переименование переменных не меняет хеш.
h1 = compute_canonical_ast_hash("def f(x, y):\n    z = x + y\n    return z\n")
h2 = compute_canonical_ast_hash("def f(a, b):\n    q = a + b\n    return q\n")
h3 = compute_canonical_ast_hash("def f(x, y):\n    z = x - y\n    return z\n")
check("canonical hash: rename-invariant", h1 == h2)
check("canonical hash: logic-sensitive", h1 != h3)

# 4. Muzzle / CBF штраф.
pen, m = measure_complexity_penalty("\n".join("x%d = %d" % (i, i) for i in range(80)))
check("complexity penalty grows with size", pen > 0 and m["lines"] == 80)

# 5. SQLite-дедупликация + Soft-Freeze + Manual Override.
db = ForgeDB(tmp)
check("dedup: first hash unseen", not db.is_duplicate(h1))
db.record_mutation(h1, "r1", "diff", 1.0, True, False, "s")
check("dedup: seen after record", db.is_duplicate(h1))

for _ in range(3):
    db.bump_clean_streak("send_loop")
st = db.get_symbol_state("send_loop")
check("soft-freeze after 3 clean cycles",
      st["clean_streak"] == 3 and st["is_frozen"])
frozen = db.frozen_symbols()
skel = build_project_skeleton(tmp, frozen)
fn = [f for f in skel["files"]["alpha.py"]["functions"]
      if f["name"] == "send_loop"]
check("frozen symbol: signature-only skeleton",
      fn and fn[0].get("frozen") and "docstring" not in fn[0])
db.reset_streak("send_loop")
check("regression unfreezes symbol",
      not db.get_symbol_state("send_loop")["is_frozen"])

# Manual Override после 3 пустых циклов (эмуляция логики main).
empty_cycles, override_mode = 0, False
for _ in range(3):
    empty_cycles += 1
    if empty_cycles >= 3:
        db.unfreeze_all()
        override_mode = True
        empty_cycles = 0
check("manual override after 3 empty cycles",
      override_mode and db.frozen_symbols() == [])

# 6. FORGE_CHANGED_SYMBOLS передаётся в дочерний процесс.
env = dict(os.environ)
env["FORGE_CHANGED_SYMBOLS"] = "alpha.py:send_loop,mux.py:rebind"
import subprocess
r = subprocess.run([sys.executable, "-c",
                    "import os,json;print(json.dumps(os.getenv("
                    "'FORGE_CHANGED_SYMBOLS','')))"],
                   capture_output=True, text=True, env=env, timeout=30)
check("FORGE_CHANGED_SYMBOLS propagated",
      json.loads(r.stdout.strip()) == "alpha.py:send_loop,mux.py:rebind")

# 7. extract_symbol и gitignore.
sym = extract_symbol(tmp / "alpha.py", "Mux.rebind")
check("extract_symbol returns method source", sym and "self.port" in sym)
db.ensure_gitignore(tmp)
check(".forge/ in gitignore", ".forge/" in
      (tmp / ".gitignore").read_text(encoding="utf-8"))
db.close()

# 8. Паттерны импортируются.
for mod in ("ring_replay_buffer", "nonblocking_drain_gate",
            "jitter_backoff_fsm", "jury_rig_adapter"):
    __import__("patterns." + mod)
check("all 4 patterns importable", True)


# 9. PURE_AST == True и отсутствие BOM в vector_core.py.
import ast as _ast
_evo_bytes = (FORGE / "vector_core.py").read_bytes()
_no_bom = not _evo_bytes.startswith(b"\xef\xbb\xbf")
_evo_tree = _ast.parse(_evo_bytes.decode("utf-8"))
_forbidden = {"os", "sys", "socket", "subprocess", "pathlib", "random", "time", "threading", "json"}
_pure_ast = _no_bom
for _n in _ast.walk(_evo_tree):
    if isinstance(_n, _ast.Import) and any(_a.name.split(".")[0] in _forbidden for _a in _n.names):
        _pure_ast = False
    elif isinstance(_n, _ast.ImportFrom) and _n.module and _n.module.split(".")[0] in _forbidden:
        _pure_ast = False
check("vector_core.py PURE_AST == True and UTF-8 no BOM", _pure_ast)

# 10. Цикл ask() -> map_forge_params() -> tell() и расширение роя в SwarmBreathingEngine.
import swarm_node as _sn
_breather = _sn.SwarmBreathingEngine(4.0)
_tid1, _m1, _ = _breather.prepare_step(False, "")
_acc1 = _breather.record_outcome(False, 0.0, 250.0)
_tid2, _m2, _ = _breather.prepare_step(False, "")
_acc2 = _breather.record_outcome(False, 0.0, 300.0)
_expanded = (_breather.active_count() >= 1) and (_breather.core.generation >= 2)
_tid3, _m3, _ = _breather.prepare_step(True, "")
_acc3 = _breather.record_outcome(True, 9.0, 120.0)
check("EvoCore ask/tell cycle and parameter mapping",
      _acc1 and _acc2 and _acc3 and _expanded and 0.1 <= _m1["temperature"] <= 0.7 and _m3["temperature"] >= 0.55)

# 11. Защита ensure_clean_worktree от потери незакоммиченных файлов при git clean -fd.
_git_tmp = Path(tempfile.mkdtemp(prefix="forge_guard_"))
_sn.git(_git_tmp, "init")
(_git_tmp / "tracked.py").write_text("x = 1\n", encoding="utf-8")
_sn.git(_git_tmp, "add", "tracked.py")
_sn.git(_git_tmp, "-c", "user.name=anon", "-c", "user.email=noreply@localhost", "commit", "-m", "init")
(_git_tmp / ".forge").mkdir(exist_ok=True)
(_git_tmp / ".forge" / "note.txt").write_text("ok\n", encoding="utf-8")
_clean_ok = True
try:
    _sn.ensure_clean_worktree(_git_tmp)
except RuntimeError:
    _clean_ok = False
(_git_tmp / "untracked_work.py").write_text("important = True\n", encoding="utf-8")
_blocked_dirty = False
try:
    _sn.ensure_clean_worktree(_git_tmp)
except RuntimeError:
    _blocked_dirty = True
shutil.rmtree(_git_tmp, ignore_errors=True)
check("ensure_clean_worktree blocks dirty repo & allows .forge/", _clean_ok and _blocked_dirty)

# 12. AXIOMS_TEMPLATE.py корректно пропускает @dataclass и Enum без __init__.
_tpl_tmp = Path(tempfile.mkdtemp(prefix="forge_tpl_"))
(_tpl_tmp / "AXIOMS.py").write_text((FORGE / "AXIOMS_TEMPLATE.py").read_text(encoding="utf-8"), encoding="utf-8")
(_tpl_tmp / "models.py").write_text(
    "from dataclasses import dataclass\nfrom enum import Enum\n\nclass Mode(Enum):\n    A = 1\n\n@dataclass\nclass Item:\n    val: int\n",
    encoding="utf-8",
)
_tpl_res = _sn.run_axioms(_tpl_tmp)
shutil.rmtree(_tpl_tmp, ignore_errors=True)
check("AXIOMS_TEMPLATE passes @dataclass and Enum", _tpl_res["passed"] is True)

# 13. VectorCore & ClusterSubstrate cycle, taboo_ring, and zero_trace:
from vector_core import VectorCore as _VC
from cluster_substrate import ClusterSubstrate as _CS
_vc = _VC(dims=4, num_arms=4, taboo_cap=16)
for _ in range(6):
    _arm, _vec = _vc.ask_vec()
    _vc.tell_vec(_arm, _vec, (0.8, 0.9), 0.8)
for _ in range(6):
    _arm, _vec = _vc.ask_vec()
    _vc.tell_vec(_arm, _vec, (0.0, 0.0), 0.0)
_cs = _CS(max_nodes=4)
_nid = _cs.spawn_node(0x5A46, dims=4)
_cs.begin_tick()
_ca, _cv = _cs.ask_vec(_nid)
_cs.tell_vec(_nid, _ca, _cv, [10.0, 10.1, 9.9, 10.0], (0.85, 0.9), 0.85)
_taboo_ok = len(_vc.taboo_ring) >= 1 and _vc.best_score >= 0.8
_vc.zero_trace()
check("VectorCore & ClusterSubstrate cycle, taboo_ring, and zero_trace",
      _taboo_ok and len(_vc.taboo_ring) == 0 and _vc.anchor == [0.5, 0.5, 0.5, 0.5] and _nid in _cs.active_ids())
# 14. Calibrator: ZeroForgeZeroForgeZeroForgeZeroForge ZeroForge\??, ZeroForgeZeroForgeZeroForge\? score_scale, capability-ZeroForgeZeroForge\? ? ZeroForgeZeroForgeZeroForge ZeroForgeZeroForge\?.
from calibrator import Calibrator as _Cal
_cal_src = (FORGE / "calibrator.py").read_text(encoding="utf-8")
_cal_lines = [ln for ln in _cal_src.splitlines() if ln.strip() and not ln.strip().startswith("#")]
class _FakeComp:
    def create(self, **kw):
        if "reasoning_effort" in kw or "enable_thinking" in kw:
            raise RuntimeError("Error code: 400 - Bad Request")
        return type("R", (), {"choices": [type("C", (), {"message": type("M", (), {"content": "ok"})()})()]})()
_fake_cli = type("Cli", (), {"chat": type("Ch", (), {"completions": _FakeComp()})()})()
_cal_tmp = Path(tempfile.mkdtemp(prefix="forge_cal_"))
_st_p = _cal_tmp / "calibration.json"
_ep_in = "http" + "://LOCALHOST:1235/v1/"
_ep_exp = "http" + "://127.0.0.1:1235/v1"
_cal = _Cal(_ep_in, "Qwen-27B", state_path=_st_p, client=_fake_cli)
_cal_data = json.loads(_st_p.read_text(encoding="utf-8"))
_norm_ok = (_cal.profile.endpoint == _ep_exp and "reasoning_effort" not in _cal.profile.extra_params and "score_scale" in _cal_data and f"{_ep_exp}|qwen-27b" in _cal_data.get("profiles", {}))
_cal.observe(9000.0, "stop", 1.0)
_warm_ok = _cal.profile.latency_baseline_ms is None
for _lat in (100.0, 200.0, 150.0):
    _cal.observe(_lat, "stop", 2.0)
_med_ok = _cal.profile.latency_baseline_ms == 150.0
_c0 = _cal.profile.ctx_limit
_cal.observe(500.0, "stop", 0.0); _cal.observe(500.0, "stop", 0.0)
_ctx_narrow_ok = _cal.profile.ctx_limit == max(3500, _c0 - 1500)
while _cal.profile.max_tokens < 16384:
    _cal.observe(120.0, "length", 0.0)
_c_ceil = _cal.profile.ctx_limit
_cal.observe(120.0, "length", 0.0)
_ceil_ok = (_cal.profile.max_tokens == 16384 and _cal.profile.ctx_limit < _c_ceil)
shutil.rmtree(_cal_tmp, ignore_errors=True)
check("Calibrator normalization, capability probing, warmup median & ctx/max_tokens adaptation",
      len(_cal_lines) <= 140 and _norm_ok and _warm_ok and _med_ok and _ctx_narrow_ok and _ceil_ok)

# 15. DualSwarmOrchestrator (guardian + generator) ? --task-file.
_dual_tmp = Path(tempfile.mkdtemp(prefix="forge_dual_"))
_cal2 = _Cal(_ep_exp, "qwen-27b", state_path=_dual_tmp / "cal.json")
_dual = _sn.DualSwarmOrchestrator(5.0, _cal2)
_gtid, _gm, _ = _dual.prepare_step(False, "")
_gok = _dual.record_outcome(True, 9.5, 110.0, "stop")
_dual.session_reset()
_tf_path = _dual_tmp / "task.json"
_tf_path.write_text(json.dumps({"id": "t1", "goal": "demo"}), encoding="utf-8")
_loaded = _sn.load_task_file_into_inbox(str(_tf_path), _dual_tmp / "inbox")
shutil.rmtree(_dual_tmp, ignore_errors=True)
check("DualSwarmOrchestrator (guardian + generator) & --task-file loader",
      _gok and 2 <= _gm["session_ttl"] <= 6 and 1 <= _gm["candidate_budget"] <= 3 and _dual.active_count() >= 1 and _loaded == 1)


# 16. Проверка отсутствия ZeroForge\? в README.txt, резолвера --model auto и записи Calibrator только при изменениях.
_rm_txt = (FORGE / "README.txt").read_text(encoding="utf-8")
check(r"README.txt has no ZeroForge\? corruption", r"ZeroForge\?" not in _rm_txt and "ZEROFORGE v6.6.2" in _rm_txt)

class _FakeModelsCli:
    class models:
        @staticmethod
        def list():
            return type("L", (), {"data": [type("M", (), {"id": "qwen-27b-auto"})()]})()

check("resolve_model_id auto & fallback",
      _sn.resolve_model_id(_FakeModelsCli(), "auto") == "qwen-27b-auto"
      and _sn.resolve_model_id(object(), "auto") == "local-model"
      and _sn.resolve_model_id(object(), "custom-id") == "custom-id")

_lazy_tmp = Path(tempfile.mkdtemp(prefix="forge_lazy_"))
_lazy_p = _lazy_tmp / "cal.json"
_lazy_cal = _Cal(_ep_exp, "qwen-27b", state_path=_lazy_p, warmup_calls=1, baseline_window=3)
_lazy_cal.observe(100.0, "stop", 1.0)
_mt1 = _lazy_p.stat().st_mtime_ns
_lazy_cal.observe(100.0, "stop", 1.0)  # 1-й замер окна: baseline ещё None, профиль не менялся
_mt2 = _lazy_p.stat().st_mtime_ns
shutil.rmtree(_lazy_tmp, ignore_errors=True)
check("Calibrator skips disk write when profile unchanged", _mt1 == _mt2)

# 17. Legal purity check: ensure zero banned lore/trademark words across the entire repo.
_BANNED_TERMS = tuple("".join(parts) for parts in [
    ("ge", "th"), ("?", "??"), ("rea", "per"), ("??", "??"),
    ("qua", "rian"), ("zeroforge?", "zeroforge??"), ("omni-", "tool"), ("mass ", "effect"),
])
_lore_hits = []
for _fp in sorted(FORGE.rglob("*")):
    if not _fp.is_file() or ".git" in _fp.parts or "__pycache__" in _fp.parts:
        continue
    if _fp.suffix.lower() in {".py", ".json", ".txt", ".md"}:
        _low = _fp.read_text(encoding="utf-8", errors="ignore").lower()
        for _term in _BANNED_TERMS:
            if _term in _low:
                _lore_hits.append(f"{_fp.name}:{_term}")
check("Repository is 100% free of banned lore/trademark terms", len(_lore_hits) == 0)


_cli_help = subprocess.run([sys.executable, str(FORGE / "swarm_node.py"), "--help"], capture_output=True, text=True).stdout
check("swarm_node.py CLI exposes --base-url and --model", "--base-url" in _cli_help and "--model" in _cli_help)


check("extract_json strips think & code fences", _sn.extract_json("<think>plan</think>```json\n[{\"a\": 1}]\n```") == [{"a": 1}])


# 18. ZeroForge v6.4.0: SHA-256 evo_core, SwarmBridge dual namespaces, CusumDetector reset & base-class AST filter.
import hashlib as _hl
_sha_evo = _hl.sha256((FORGE / "vector_core.py").read_bytes()).hexdigest().upper()
check("vector_core.py SHA-256 == v4.1.0", _sha_evo == "0D806010001A96DC294D2DBB17D3E83F3365D6662EC6DA698636158DDAF2FBDC")
check("No AXIOMS.py in ZeroForge root", not (FORGE / "AXIOMS.py").exists())

for _pure_mod in ("vector_core.py", "swarm_engine.py"):
    _rb = (FORGE / _pure_mod).read_bytes()
    _ok_p = not _rb.startswith(b"\xef\xbb\xbf")
    for _nd in _ast.walk(_ast.parse(_rb.decode("utf-8"))):
        if isinstance(_nd, _ast.Import) and any(_a.name.split(".")[0] in _forbidden for _a in _nd.names):
            _ok_p = False
        elif isinstance(_nd, _ast.ImportFrom) and _nd.module and _nd.module.split(".")[0] in _forbidden:
            _ok_p = False
    check(f"{_pure_mod} PURE_AST == True and no BOM", _ok_p)

_c_tmp = Path(tempfile.mkdtemp(prefix="forge_v64_cusum_"))
_d_orch = _sn.DualSwarmOrchestrator(5.0, _Cal(_ep_exp, "qwen-27b", state_path=_c_tmp / "cal.json"))
for _ in range(4):
    with _d_orch.lease_step(False, "") as _st:
        _st["won"] = True
        _st["raw_score"] = 9.0
for _ in range(8):
    with _d_orch.lease_step(False, "") as _st:
        _st["won"] = False
        _st["raw_score"] = 0.0
_cusum_triggered = (_d_orch.cusum_resets >= 1) and ("vec_core=" in _d_orch.export_trace_slice())

(_c_tmp / "cls_mod.py").write_text(
    "class RootCls:\n    def base_op(self):\n        return 10\n\nclass LeafCls(RootCls):\n    def work(self):\n        return self.base_op()\n",
    encoding="utf-8",
)
_ok_inherit = apply_atomic_patch(
    _c_tmp,
    [{"file": "cls_mod.py", "target_symbol": "LeafCls.work", "new_code": "def work(self):\n    return self.base_op() + 5\n"}],
)
_bad_phantom = apply_atomic_patch(
    _c_tmp,
    [{"file": "cls_mod.py", "target_symbol": "LeafCls.work", "new_code": "def work(self):\n    return self.ghost_method()\n"}],
)
shutil.rmtree(_c_tmp, ignore_errors=True)
check("DualSwarmOrchestrator lease_step & CusumDetector soft_reset_branch", _cusum_triggered and isinstance(_d_orch.substrate, _CS))
check("AST filter resolves base-class self.<method>() & blocks phantom calls", _ok_inherit and not _bad_phantom)
# 19. Vector-Byte ClusterSubstrate, BinaryExperienceVault, DualSlotRouter & RAM MicroOpVM synthesis:
from cluster_substrate import ClusterSubstrate
from ram_preflight import ram_preflight_tournament, ram_evolve_micro_op_bytecode
from slot_router import DualSlotRouter
from universal_translator import BinaryExperienceVault
with tempfile.TemporaryDirectory() as _td6:
    _vp6 = Path(_td6) / 'hp.vc05'
    _v6 = BinaryExperienceVault(vault_path=_vp6, zero_trace=False)
    _s6 = ClusterSubstrate(max_nodes=4)
    _n6 = _s6.spawn_node(0x5A4601, dims=4)
    _s6.begin_tick()
    _a6, _vec6 = _s6.ask_vec(_n6)
    _s6.tell_vec(_n6, _a6, _vec6, [10.0, 10.0, 10.0, 10.0], (0.92, 0.9), 0.92)
    _cap_ok = _v6.capture_pulses(_s6, expected_dims=4) >= 1 and _vp6.is_file()
    _s6b = ClusterSubstrate()
    _warm_ok2 = _v6.warmup_node(_s6b, 0x5A4601, dims=4) is not None
    _pj6 = Path(_td6) / 'proj'
    _pj6.mkdir()
    (_pj6 / 'mod.py').write_text('class Box:\n    def run(self, x):\n        y = x + 1\n        return y\n', encoding='utf-8')
    _ok_c, _rej_c = ram_preflight_tournament(_pj6, [
        {'rationale': 'bad', 'edits': [{'file': 'mod.py', 'target_symbol': 'Box.run', 'new_code': 'def run(self, x):\n    return self.ghost(x)\n'}]},
        {'rationale': 'good', 'edits': [{'file': 'mod.py', 'target_symbol': 'Box.run', 'new_code': 'def run(self, x):\n    return x + 1\n'}]},
    ])
    (_pj6 / 'AXIOMS.py').write_text('def eval_bytecode(bc, _=None):\n    return 14.8 if len(bc) == 16 else 0.0\n', encoding='utf-8')
    _vm_cand = ram_evolve_micro_op_bytecode(_pj6, {'dims': 4}, ticks=200)
    _rt6 = DualSlotRouter()
    _r_ok = (_rt6.route(0.20, 2048).slot.port == 8081) and (_rt6.route(0.90, 2048).slot.port == 8080)
check('Vector-Byte ClusterSubstrate, BinaryExperienceVault, DualSlotRouter & RAM preflight',
      _cap_ok and _warm_ok2 and len(_ok_c) == 1 and any('Phantom' in r for r in _rej_c) and _vm_cand is not None and _r_ok)

failed = [n for n, ok in PASS if not ok]
print('\n%d/%d проверок пройдено' % (len(PASS) - len(failed), len(PASS)))
shutil.rmtree(tmp.parent, ignore_errors=True)
sys.exit(1 if failed else 0)
