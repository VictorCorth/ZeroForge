from calibrator import Calibrator
from evo_core import EvoCore, SwarmConfig
# -*- coding: utf-8 -*-
"""
swarm_node.py v6.3 — Гетская оптимизированная кузница.
- Чистая универсальность (0 хардкода файлов проекта)
- Живые исходники затронутых узлов сразу в Шаге А
- Двусторонний почтовый ящик (.forge/directive.txt с TTL=3 + .forge/need_human.json)
- Однократный прогон победителя + фиксация свежих сбоев
"""

import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import argparse
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from openai import OpenAI
from ast_surgeon import build_project_skeleton, extract_symbol, apply_atomic_patch
from canonical_ast import compute_canonical_ast_hash, measure_complexity_penalty
from forge_db import ForgeDB

TTL = 1800
AXIOM_TIMEOUT = 110
API_BASE = os.getenv("FORGE_BASE_URL", "http://127.0.0.1:1235/v1")
ACTIVE_MODEL = os.getenv("FORGE_MODEL", "auto")
MAX_TOKENS = 8192
CREATE_NEW_PROCESS_GROUP = 0x20000000
EMPTY_OVERRIDE = 3
MAX_CYCLES = 25
DIRECTIVE_TTL = 3
PATTERNS_DIR = Path(__file__).resolve().parent / "patterns"


# ----------------------------------------------------------------- Git & Защита

def git(target, *args):
    r = subprocess.run(
        ["git", "-C", str(target)] + list(args),
        capture_output=True, encoding="utf-8", errors="replace", timeout=120.0
    )
    return r.returncode == 0, r.stdout or "", r.stderr or ""


def ensure_clean_worktree(target):
    ok, out, _ = git(target, "rev-parse", "--is-inside-work-tree")
    if not ok or out.strip() != "true":
        return
    _, status_out, _ = git(target, "status", "--porcelain")
    dirty = []
    for line in status_out.splitlines():
        if len(line) < 4:
            continue
        rel = line[3:].strip().strip('"').replace("\\", "/")
        if rel.startswith(".forge/") or rel == ".forge" or rel.startswith("swarm_logs/") or rel == "swarm_logs" or "__pycache__" in rel:
            continue
        dirty.append(line.strip())
    if dirty:
        sample = ", ".join(dirty[:5])
        raise RuntimeError(
            f"[SAFEGUARD] В целевом проекте обнаружены незакоммиченные или untracked-файлы ({sample}). "
            "Сделайте git commit или бэкап перед запуском Кузницы, чтобы избежать потери данных при git clean -fd."
        )


def init_git(target):
    ok, out, _ = git(target, "rev-parse", "--is-inside-work-tree")
    if not ok or out.strip() != "true":
        git(target, "init")
        git(target, "add", "-A", "--", ".", ":!.forge")
        git(target, "commit", "-m", "init: baseline")
    gi = Path(target) / ".gitignore"
    lines = gi.read_text(encoding="utf-8", errors="replace") if gi.exists() else ""
    needed = ["swarm_logs/", "archives/", "swarm.lock", "__pycache__/", ".forge/"]
    add = [n for n in needed if n not in lines.splitlines()]
    if add:
        gi.write_text(
            lines.rstrip("\n") + ("\n" if lines else "") + "\n".join(add) + "\n",
            encoding="utf-8"
        )


def sterilize(target):
    git(target, "checkout", "--", ".", ":!.forge")
    git(target, "clean", "-fd", "-e", ".forge/", "-e", "swarm_logs/")


def sha256_file(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def axioms_intact(target, baseline):
    p = Path(target) / "AXIOMS.py"
    return p.exists() and sha256_file(p) == baseline


# ------------------------------------------------------- Почтовый ящик с TTL


class PredictiveStigmergicQueue:
    def __init__(self, target: Path, db: ForgeDB):
        self.forge_dir = target / ".forge"
        self.forge_dir.mkdir(exist_ok=True)
        self.inbox_dir, self.done_dir, self.failed_dir = self.forge_dir / "inbox", self.forge_dir / "done", self.forge_dir / "failed"
        for d in (self.inbox_dir, self.done_dir, self.failed_dir): d.mkdir(exist_ok=True)
        self.dir_file, self.state_file = self.forge_dir / "directive.txt", self.forge_dir / "directive_state.json"
        self.qstate_file, self.help_file = self.forge_dir / "queue_state.json", self.forge_dir / "need_human.json"
        self.db, self._active_card, self._active_file = db, None, None

    def _unfreeze(self, text: str, syms: list[str], skel: dict) -> None:
        if not self.db: return
        for s in syms:
            if s: self.db.reset_streak(s)
        for meta in ((skel or {}).get("files") or {}).values():
            for c in (meta.get("classes") or []):
                cn = c.get("name", "")
                if cn and (cn in text or cn in syms): self.db.reset_streak(cn)
                for m in (c.get("methods") or []):
                    mn = m.get("name", "")
                    if mn and (mn in text or f"{cn}.{mn}" in syms or mn in syms): self.db.reset_streak(f"{cn}.{mn}")
            for fn in (meta.get("functions") or []):
                fnm = fn.get("name", "")
                if fnm and (fnm in text or fnm in syms): self.db.reset_streak(fnm)

    def _done_ids(self) -> set[str]:
        ids = {f.stem for f in self.done_dir.glob("*.txt")}
        for f in self.done_dir.glob("*.json"):
            try: ids.add(str(json.loads(f.read_text(encoding="utf-8")).get("id", f.stem)))
            except Exception: ids.add(f.stem)
        return ids

    def _load_card(self, f: Path) -> dict:
        if f.suffix.lower() == ".json":
            d = json.loads(f.read_text(encoding="utf-8-sig"))
            return {"id": str(d.get("id") or f.stem), "goal": str(d.get("goal") or "").strip(), "focus_symbols": list(d.get("focus_symbols") or []), "traps": list(d.get("traps") or []), "ttl": int(d.get("ttl") or 4)}
        return {"id": f.stem, "goal": f.read_text(encoding="utf-8-sig", errors="replace").strip(), "focus_symbols": [], "traps": [], "ttl": 4}

    def poll_directive(self, skeleton: dict) -> tuple[str, bool]:
        nl = chr(10)
        if self.dir_file.exists():
            raw = self.dir_file.read_text(encoding="utf-8", errors="replace").strip()
            if raw:
                self._active_card = self._active_file = None
                h = hashlib.sha256(raw.encode("utf-8")).hexdigest()
                st = json.loads(self.state_file.read_text(encoding="utf-8")) if self.state_file.exists() else {}
                is_new = st.get("hash") != h
                ttl_left = DIRECTIVE_TTL if is_new else int(st.get("ttl", 0)) - 1
                if ttl_left <= 0:
                    self.dir_file.unlink(missing_ok=True); self.state_file.unlink(missing_ok=True)
                else:
                    self.state_file.write_text(json.dumps({"hash": h, "ttl": ttl_left}), encoding="utf-8")
                    if is_new: self._unfreeze(raw, [], skeleton)
                    return f"[URGENT DIRECTIVE | TTL={ttl_left}/{DIRECTIVE_TTL}]:{nl}{raw}", is_new
        done = self._done_ids()
        qst = json.loads(self.qstate_file.read_text(encoding="utf-8")) if self.qstate_file.exists() else {}
        for f in sorted([p for p in self.inbox_dir.iterdir() if p.is_file() and p.suffix.lower() in {".json", ".txt"}], key=lambda p: p.name):
            try: card = self._load_card(f)
            except Exception: f.replace(self.failed_dir / f.name); continue
            if card["id"] in done: f.unlink(missing_ok=True); continue
            is_new = qst.get("active_file") != f.name
            ack_tries = 0 if is_new else int(qst.get("ack_tries", 0))
            has_acked = (bool(qst.get("acked")) or ack_tries >= 2) and not is_new
            ttl_left = card["ttl"] if (is_new or not has_acked) else int(qst.get("ttl_left", 0)) - 1
            if ttl_left <= 0:
                card["status"], card["fail_reason"] = "FAILED_TTL", str(qst.get("last_error", "TTL exhausted"))[:500]
                (self.failed_dir / f"{f.stem}.json").write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
                f.unlink(missing_ok=True); self.qstate_file.unlink(missing_ok=True)
                print(f"[QUEUE] Card {card['id']} -> failed/ (TTL={card['ttl']})."); qst = {}; continue
            self._active_card, self._active_file = card, f
            self.qstate_file.write_text(json.dumps({"active_file": f.name, "id": card["id"], "ttl_left": ttl_left, "acked": has_acked, "ack_tries": ack_tries + 1, "last_error": qst.get("last_error", "")}), encoding="utf-8")
            if is_new: self._unfreeze(card["goal"], card["focus_symbols"], skeleton)
            fstr = f"{nl}FOCUS_SYMBOLS: {', '.join(card['focus_symbols'])}" if card["focus_symbols"] else ""
            ack_req = f"{nl}ОБЯЗАТЕЛЬНЫЙ ОТЧЁТ (первой строкой ответа): ACK: {card['id']} | TARGET: {', '.join(card['focus_symbols']) or 'auto'} | RULE: <1 главное ограничение>"
            return f"[TASK QUEUE | Card: {card['id']} | Try {card['ttl'] - ttl_left + 1}/{card['ttl']}]:{nl}{card['goal']}{fstr}{ack_req}", is_new
        self._active_card = self._active_file = None
        return "", False


    def verify_ack(self, reply_text: str) -> tuple[bool, str]:
        if not self._active_card:
            return True, ""
        cid = self._active_card.get("id", "")
        syms = [s for s in (self._active_card.get("focus_symbols") or []) if s]
        low = (reply_text or "").lower()
        has_ack = ("ack" in low) and (cid.lower() in low)
        has_sym = (not syms) or any(s.lower() in low for s in syms)
        not_placeholder = ("<1 " not in low)
        if has_ack and has_sym and not_placeholder:
            if self.qstate_file.exists():
                try:
                    qst = json.loads(self.qstate_file.read_text(encoding="utf-8"))
                    qst["acked"] = True
                    self.qstate_file.write_text(json.dumps(qst), encoding="utf-8")
                except Exception:
                    pass
            first_line = next((ln.strip() for ln in (reply_text or "").splitlines() if "ack" in ln.lower()), cid)
            return True, first_line[:140]
        return False, f"Отклонено до генерации (TTL сохранён): отчитайся первой строкой ACK: {cid} | TARGET: {', '.join(syms)}"

    def inject_trap_antidote(self, error_text: str) -> str:
        nl = chr(10)
        if not error_text: return ""
        if self.qstate_file.exists() and self._active_card:
            try:
                qst = json.loads(self.qstate_file.read_text(encoding="utf-8"))
                qst["last_error"] = error_text[:500]
                self.qstate_file.write_text(json.dumps(qst), encoding="utf-8")
            except Exception: pass
        if not self._active_card: return ""
        hints = []
        for tr in self._active_card.get("traps") or []:
            rx = str(tr.get("error_regex") or "").strip()
            if not rx: continue
            try: matched = bool(re.search(rx, error_text, re.IGNORECASE))
            except re.error: matched = rx.lower() in error_text.lower()
            if matched:
                ah, tc = str(tr.get("antidote_hint") or "").strip(), str(tr.get("template_code") or "").strip()
                hints.append(f"- ANTIDOTE: {ah}" + (f"{nl}  TEMPLATE: {tc}" if tc else ""))
        return (f"{nl}[PREDICTIVE TRAP ANTIDOTE]:{nl}" + nl.join(hints)) if hints else ""

    def clear_directive(self):
        if self.dir_file.exists():
            self.dir_file.unlink(missing_ok=True); self.state_file.unlink(missing_ok=True)
        elif self._active_file and self._active_file.exists() and self._active_card:
            card = dict(self._active_card); card["status"] = "DONE"
            (self.done_dir / f"{self._active_file.stem}.json").write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
            self._active_file.unlink(missing_ok=True); self.qstate_file.unlink(missing_ok=True)
            print(f"[QUEUE] Card {card['id']} -> done/ [WIN]!")
            self._active_card = self._active_file = None
        self.help_file.unlink(missing_ok=True)

    def escalate_to_human(self, cycle: int, best_score: float, last_fail: str):
        self.help_file.write_text(json.dumps({"cycle": cycle, "best_score": best_score, "status": "STAGNATION", "hint": "Put JSON card into .forge/inbox/", "last_summary": (last_fail or "")[:1000]}, ensure_ascii=False, indent=2), encoding="utf-8")

StigmergicMailbox = PredictiveStigmergicQueue


# ------------------------------------------------------------------ LLM & JSON


def map_forge_params(gen_params: dict, guard_params: dict, cal_profile, override_mode: bool = False) -> dict:
    t_u = max(0.0, min(1.0, float(gen_params.get("temp_norm", 0.25))))
    c_u = max(0.0, min(1.0, float(gen_params.get("ctx_norm", 0.65))))
    s_u = max(0.0, min(1.0, float(gen_params.get("strict_norm", 0.50))))
    ttl_u = max(0.0, min(1.0, float(guard_params.get("ttl_norm", 0.25))))
    bud_u = max(0.0, min(1.0, float(guard_params.get("budget_norm", 1.0))))

    base_t = float(getattr(cal_profile, "temperature", 0.25))
    temperature = round(max(0.10, min(0.75, base_t + (t_u - 0.25) * 0.60)), 3)
    if override_mode and temperature < 0.55:
        temperature = 0.55

    base_ctx = int(getattr(cal_profile, "ctx_limit", 7500))
    ctx_limit = max(3500, min(12000, base_ctx + int(round((c_u - 0.50) * 3000.0))))
    filter_mode = ("compact", "balanced", "full")[min(2, int(s_u * 3.0))]
    session_ttl = 2 + int(round(ttl_u * 4.0))
    candidate_budget = 1 + int(round(bud_u * 2.0))
    return {
        "temperature": temperature,
        "ctx_limit": ctx_limit,
        "filter_mode": filter_mode,
        "session_ttl": session_ttl,
        "candidate_budget": candidate_budget,
    }


class DualSwarmOrchestrator:
    def __init__(self, base_score: float, calibrator: Calibrator | None = None):
        self.base_score = max(0.1, float(base_score))
        self.calibrator = calibrator if calibrator is not None else Calibrator(API_BASE, ACTIVE_MODEL)
        self.guardian = EvoCore(
            base_params={"ttl_norm": 0.25, "budget_norm": 1.0},
            config=SwarmConfig(max_pool_size=8, expand_fail_threshold=2, collapse_win_threshold=3),
            initial_entropy=os.urandom(32),
        )
        self.generator = EvoCore(
            base_params={"temp_norm": 0.25, "ctx_norm": 0.65, "strict_norm": 0.50},
            config=SwarmConfig(max_pool_size=16, expand_fail_threshold=2, collapse_win_threshold=4),
            initial_entropy=os.urandom(32),
        )
        self.active_gen_ticket: int | None = None
        self.active_guard_ticket: int | None = None
        self.active_mapped: dict = map_forge_params(
            self.generator.champion.params,
            self.guardian.champion.params,
            self.calibrator.profile,
        )

    @property
    def core(self) -> EvoCore:
        return self.generator

    def active_count(self) -> int:
        return len(self.generator.pool)

    def prepare_step(self, override_mode: bool, directive_block: str) -> tuple[int, dict, str]:
        g_tid, g_raw = self.guardian.ask()
        gen_tid, gen_raw = self.generator.ask()
        mapped = map_forge_params(gen_raw, g_raw, self.calibrator.profile, override_mode=override_mode)
        self.active_guard_ticket = g_tid
        self.active_gen_ticket = gen_tid
        self.active_mapped = mapped
        if self.active_count() <= 1:
            return gen_tid, mapped, directive_block
        tag = (
            f"[SWARM gen={self.generator.state}({self.active_count()}/{self.generator.config.max_pool_size}) "
            f"guard={self.guardian.state} | temp={mapped['temperature']} | ctx={mapped['ctx_limit']} "
            f"| budget={mapped['candidate_budget']} | ttl={mapped['session_ttl']}]"
        )
        return gen_tid, mapped, f"{directive_block}\n{tag}" if directive_block else tag

    def record_outcome(self, won: bool, raw_score: float, elapsed_ms: float, finish_reason: str = "stop") -> bool:
        self.calibrator.observe(elapsed_ms, finish_reason=finish_reason, raw_score=raw_score)
        scale = max(1.0, float(self.calibrator.score_scale))
        norm_score = max(0.0, min(1.0, float(raw_score) / scale)) if won else 0.0
        dt = max(1.0, float(elapsed_ms))
        ok_gen = False
        if self.active_gen_ticket is not None:
            self.generator.feed_entropy(os.urandom(16))
            ok_gen = self.generator.tell(self.active_gen_ticket, round(norm_score, 6), dt, won)
            self.active_gen_ticket = None
        if self.active_guard_ticket is not None:
            self.guardian.feed_entropy(os.urandom(16))
            self.guardian.tell(self.active_guard_ticket, round(norm_score, 6), dt, won)
            self.active_guard_ticket = None
        return ok_gen

    def session_reset(self) -> None:
        self.generator.soft_reset_branch(os.urandom(16))


SwarmBreathingEngine = DualSwarmOrchestrator


def resolve_model_id(client, requested_model: str) -> str:
    req = (requested_model or "").strip()
    if req and req.lower() != "auto":
        return req
    try:
        models = getattr(client.models.list(), "data", None) or []
        if models and getattr(models[0], "id", None):
            return str(models[0].id)
    except Exception:
        pass
    return "local-model"


def preflight(client):
    for params in (
        {"max_tokens": MAX_TOKENS, "reasoning_effort": "low"},
        {"max_tokens": MAX_TOKENS, "reasoning_effort": "low"},
        {"max_tokens": MAX_TOKENS},
    ):
        try:
            client.chat.completions.create(
                model=ACTIVE_MODEL,
                messages=[{"role": "user", "content": "ping"}],
                temperature=0.0,
                **params
            )
            return params
        except Exception as exc:
            if "400" in str(exc) or "Bad Request" in str(exc):
                continue
            return params
    return {"max_tokens": MAX_TOKENS}


def extract_json(text: str):
    if not text:
        return None
    s = str(text)
    if "</think>" in s:
        s = s.split("</think>")[-1]
    s = s.strip()
    if s.startswith("```"):
        lines = [ln for ln in s.splitlines() if not ln.strip().startswith("```")]
        s = "\n".join(lines).strip()
    try:
        return json.loads(s)
    except Exception:
        pass
    dec = json.JSONDecoder()
    for idx, ch in enumerate(s):
        if ch in "[{":
            try:
                obj, _ = dec.raw_decode(s[idx:])
                return obj
            except Exception:
                continue
    return None


LAST_FINISH_REASON = 'stop'


def llm(client, params, messages, temperature, json_schema=None):
    global LAST_FINISH_REASON
    kwargs = dict(params)
    kwargs["temperature"] = temperature
    if json_schema:
        kwargs["response_format"] = {"type": "json_schema", "json_schema": json_schema}
    try:
        resp = client.chat.completions.create(model=ACTIVE_MODEL, messages=messages, **kwargs)
        LAST_FINISH_REASON = getattr(resp.choices[0], "finish_reason", None) or "stop"
        return resp.choices[0].message.content or ""
    except Exception as exc:
        if json_schema and ("400" in str(exc) or "Bad Request" in str(exc)):
            kwargs.pop("response_format", None)
            resp = client.chat.completions.create(model=ACTIVE_MODEL, messages=messages, **kwargs)
            return resp.choices[0].message.content or ""
        raise


# --------------------------------------------------------------- Валидатор

def run_axioms(target, changed_symbols=None):
    env = dict(os.environ)
    if changed_symbols:
        env["FORGE_CHANGED_SYMBOLS"] = ",".join(changed_symbols)
    p = None
    try:
        p = subprocess.Popen(
            [sys.executable, "AXIOMS.py"],
            cwd=str(target), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            encoding="utf-8", errors="replace"
        )
        out, _ = p.communicate(timeout=AXIOM_TIMEOUT)
    except subprocess.TimeoutExpired:
        if p is not None and os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                           capture_output=True, encoding="utf-8", errors="replace")
        elif p is not None:
            p.kill()
        return {"passed": False, "score": 0.0, "invariants_ok": False,
                "summary": "AXIOMS timeout (quarantine kill)"}

    for line in reversed((out or "").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            cand = json.loads(line)
            if isinstance(cand, dict) and "score" in cand:
                cand.setdefault("passed", False)
                cand.setdefault("invariants_ok", False)
                cand.setdefault("summary", "")
                return cand
        except json.JSONDecodeError:
            continue
    return {"passed": False, "score": 0.0, "invariants_ok": False,
            "summary": f"no JSON from AXIOMS:\n{(out or '')[-1200:]}"}


def pick_pattern_block(summary):
    try:
        index = json.loads((PATTERNS_DIR / "index.json").read_text(encoding="utf-8"))
    except Exception:
        return ""
    for pat in index.get("patterns", []):
        try:
            if re.search(pat["error_signature"], summary or "", re.IGNORECASE):
                src = (PATTERNS_DIR / pat["module"]).read_text(encoding="utf-8", errors="replace")
                return f"Эталонный паттерн {pat['id']} ({pat['summary']}):\n{src[:1500]}\n"
        except Exception:
            continue
    return ""


# --------------------------------------------- Сбор контекста и Split-Phase

def gather_context_bundle(target: Path, skeleton: dict, trigger_text: str, has_active_card: bool = False) -> str:
    parts, bg_parts = [], []
    for fname, limit in (("CONCEPT.md", 2500), ("ARCHITECTURE.md", 2000), ("\u041a\u043e\u043d\u0446\u0435\u043f\u0446\u0438\u044f.txt", 1800)):
        cpath = target / fname
        if cpath.exists():
            raw_doc = cpath.read_text(encoding="utf-8", errors="replace")
            if has_active_card:
                bg_parts.append(f"=== {fname} [ФОНОМ / НЕ ТРОГАТЬ ДРУГИЕ ФАЙЛЫ] ===\n" + raw_doc[:400])
            else:
                parts.append(f"=== {fname} ===\n" + raw_doc[:limit])

    chunks, seen = [], set()
    for rel_path, meta in ((skeleton or {}).get("files") or {}).items():
        fpath = target / rel_path
        if not fpath.exists():
            continue
        file_hit = Path(rel_path).name in trigger_text
        for cls_i in (meta.get("classes") or []):
            cname = cls_i.get("name", "")
            for m_i in (cls_i.get("methods") or []):
                mname = m_i.get("name", "")
                if (mname and mname in trigger_text) or (file_hit and mname == "__init__"):
                    sym = f"{cname}.{mname}"
                    if (rel_path, sym) not in seen:
                        seen.add((rel_path, sym))
                        src = extract_symbol(str(fpath), sym)
                        if src:
                            chunks.append(f"### {rel_path} :: {sym}\n{src}")
        for fn_i in (meta.get("functions") or []):
            fname = fn_i.get("name", "")
            if fname and fname in trigger_text and (rel_path, fname) not in seen:
                seen.add((rel_path, fname))
                src = extract_symbol(str(fpath), fname)
                if src:
                    chunks.append(f"### {rel_path} :: {fname}\n{src}")
    return "\n".join(parts + bg_parts + chunks)


CANDIDATE_SCHEMA = {
    "name": "forge_candidates",
    "strict": True,
    "schema": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "rationale": {"type": "string"},
                "unfreeze_symbols": {"type": "array", "items": {"type": "string"}},
                "edits": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 3,
                    "items": {
                        "type": "object",
                        "properties": {
                            "file": {"type": "string"},
                            "target_symbol": {"type": "string"},
                            "new_code": {"type": "string"},
                        },
                        "required": ["file", "target_symbol", "new_code"],
                    },
                },
            },
            "required": ["rationale", "edits"],
        },
    },
}


def step_a(client, params, db, skeleton, last_fail, directive_block, bundle, override_mode):
    frozen = db.frozen_symbols() if db else []
    prompt = ""
    if directive_block:
        prompt += directive_block + "\n\n"
    prompt += (
        f"AST-скелет (Soft-Freeze: {frozen or 'нет'}):\n"
        f"{json.dumps(skeleton, ensure_ascii=False)[:7000]}\n\n"
        f"Отчёт последнего прогона AXIOMS.py:\n{last_fail or '<первый запуск>'}\n\n"
        f"{bundle}\n"
    )
    if override_mode:
        failed = db.failed_approaches() if db else []
        prompt += "\n[ОМНИ-ИНСТРУМЕНТ] ЗАПРЕЩЕНО повторять тупики:\n" + "\n".join(failed) + "\n"
        prompt += pick_pattern_block(last_fail)

    messages = [
        {
            "role": "system",
            "content": (
                "Ты системный архитектор-диагност. Опираясь на живой код и отчёт "
                "валидатора, в 15–20 строках сформулируй точную причину сбоя и "
                "конкретный план атомарных правок. Только текст, без JSON."
            ),
        },
        {"role": "user", "content": prompt},
    ]
    return llm(client, params, messages, 0.5)


def step_b(client, params, a_text, bundle, skeleton, temperature, ctx_limit=7000, filter_mode='balanced'):
    messages = [
        {
            "role": "system",
            "content": (
                "Упакуй диагноз в JSON-массив из РОВНО 3 альтернативных кандидатов: "
                '[{"rationale": str, "unfreeze_symbols": [str], "edits": '
                '[{"file": str, "target_symbol": str, "new_code": str}] (1-3 правки)}]. '
                "Сохраняй сигнатуры и имена атрибутов из исходного кода. В одном списке edits запрещено указывать один и тот же target_symbol дважды (объединяй изменения одного метода в одну правку). Только JSON."
            ),
        },
        {
            "role": "user",
            "content": f"Диагноз:\n{a_text}\n\nРежим фильтрации: {filter_mode}\nКонтекст кода:\n{bundle[:ctx_limit]}\n\nСкелет:\n{json.dumps(skeleton, ensure_ascii=False)[:max(3000, ctx_limit - 1500)]}",
        },
    ]
    try:
        raw = llm(client, params, messages, temperature, json_schema=CANDIDATE_SCHEMA)
    except Exception:
        fb_params = {**params, "max_tokens": max(8192, int(params.get("max_tokens", 4096)))}
        raw = llm(client, fb_params, messages, temperature)
    data = extract_json(raw)
    if isinstance(data, dict):
        data = [data] if "edits" in data else (data.get("candidates") or [])
    return data if isinstance(data, list) else []


# --------------------------------------------------------------- Турнир

def changed_symbols_of(edits):
    return [
        f"{e.get('file', '?')}:{e.get('target_symbol') or e.get('symbol') or e.get('target') or '?'}"
        for e in edits if isinstance(e, dict)
    ]


def tournament(client, params, target, candidates, baseline, db, temperature, best_score=0.0, candidate_budget=3):
    results, seen_hashes = [], set()
    best_fail_summary = ""

    for cand in candidates[:max(1, min(3, int(candidate_budget)))]:
        if not isinstance(cand, dict):
            continue
        edits = [e for e in (cand.get("edits") or []) if isinstance(e, dict)]
        if not edits or len(edits) > 3:
            continue
        if any(os.path.basename(e.get("file", "")) == "AXIOMS.py" for e in edits):
            continue

        combined = "\n".join(e.get("new_code", "") for e in edits)
        try:
            ahash = compute_canonical_ast_hash(combined)
        except SyntaxError:
            continue
        if (db and db.is_duplicate(ahash)) or ahash in seen_hashes:
            continue
        seen_hashes.add(ahash)

        if db:
            unfreeze = set(cand.get("unfreeze_symbols") or [])
            if any(
                db.get_symbol_state(e.get("target_symbol", ""))["is_frozen"]
                and e.get("target_symbol", "") not in unfreeze
                for e in edits
            ):
                continue

        patch_errs = []
        if not apply_atomic_patch(target, edits, errors_out=patch_errs):
            if patch_errs and not best_fail_summary:
                best_fail_summary = "; ".join(patch_errs[:2])
            if db:
                for e in edits:
                    db.reset_streak(e.get("target_symbol", ""))
            continue

        res = run_axioms(target, changed_symbols_of(edits))
        _, diff, _ = git(target, "diff")
        penalty, metrics = measure_complexity_penalty(combined)
        final_score = round(res["score"] - penalty, 3)

        results.append({
            "cand": cand, "res": res, "diff": diff,
            "score": final_score, "raw_score": res["score"],
            "metrics": metrics, "edits": edits
        })

        if db:
            for e in edits:
                sym = e.get("target_symbol", "")
                if res["invariants_ok"] and final_score > best_score:
                    db.bump_clean_streak(sym)
                else:
                    db.reset_streak(sym)
            db.record_mutation(
                ahash, cand.get("rationale", ""), diff,
                final_score, res["invariants_ok"], res["passed"], res["summary"]
            )

        sterilize(target)
        if not axioms_intact(target, baseline):
            sterilize(target)
            return None, "AXIOMS integrity violation"

    if results:
        best_fail_summary = max(results, key=lambda r: r["score"])["res"]["summary"]

    valid = [r for r in results if r["res"]["invariants_ok"] and r["score"] > 0]
    if not valid:
        return None, best_fail_summary

    best = max(valid, key=lambda r: r["score"])

    # Скрещивание двух лучших кандидатов
    if candidate_budget > 1 and len(valid) >= 2:
        valid_sorted = sorted(valid, key=lambda r: -r["score"])
        a, b = valid_sorted[0], valid_sorted[1]
        raw = llm(
            client, params,
            [{
                "role": "user",
                "content": (
                    "Объедини сильные стороны двух рабочих диффов в один массив из 1–3 "
                    "атомарных правок (только JSON-массив):\n"
                    f"DIFF A:\n{a['diff'][:2500]}\nDIFF B:\n{b['diff'][:2500]}"
                ),
            }],
            temperature
        )
        hybrid = extract_json(raw)
        if isinstance(hybrid, dict) and isinstance(hybrid.get("edits"), list):
            hybrid = hybrid["edits"]
        if isinstance(hybrid, list) and hybrid:
            hybrid = [e for e in hybrid if isinstance(e, dict)]
            if hybrid and apply_atomic_patch(target, hybrid):
                hres = run_axioms(target, changed_symbols_of(hybrid))
                pen, _ = measure_complexity_penalty("\n".join(e.get("new_code", "") for e in hybrid))
                hscore = round(hres["score"] - pen, 3)
                if hres["invariants_ok"] and hscore > best["score"]:
                    _, hdiff, _ = git(target, "diff")
                    best = {
                        "cand": {"edits": hybrid}, "res": hres,
                        "score": hscore, "raw_score": hres["score"],
                        "diff": hdiff, "edits": hybrid
                    }
                sterilize(target)

    return best, best["res"]["summary"]


# --------------------------------------------------------------- Главный цикл

def load_task_file_into_inbox(task_file_str: str, inbox_dir: Path) -> int:
    if not task_file_str:
        return 0
    tf = Path(task_file_str).resolve()
    if not tf.is_file():
        raise FileNotFoundError(f"Task file not found: {tf}")
    inbox_dir.mkdir(parents=True, exist_ok=True)
    raw = tf.read_text(encoding="utf-8-sig").strip()
    loaded = 0
    if tf.suffix.lower() == ".json":
        data = json.loads(raw)
        cards = data.get("cards") if isinstance(data, dict) and isinstance(data.get("cards"), list) else [data]
        for idx, card in enumerate(cards, 1):
            if not isinstance(card, dict):
                continue
            cid = str(card.get("id") or f"task_{idx:03d}")
            card.setdefault("ttl", 10)
            (inbox_dir / f"{cid}.json").write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
            loaded += 1
    else:
        cid = tf.stem
        card = {"id": cid, "goal": raw, "focus_symbols": [], "traps": [], "ttl": 12}
        (inbox_dir / f"{cid}.json").write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
        loaded = 1
    return loaded


def write_final_report(client, params, target: Path, log_dir: Path, status: str, cycles_used: int, final_res: dict) -> Path:
    _, log_out, _ = git(target, "log", "--oneline", "-n", "10")
    _, diff_stat, _ = git(target, "diff", "--stat", "HEAD~3..HEAD")
    prompt = (
        f"Прогон Кузницы zero_forge завершён со статусом: {status} (циклов: {cycles_used}).\n"
        f"Итоговый ответ AXIOMS.py: {json.dumps(final_res, ensure_ascii=False)}\n"
        f"Последние коммиты:\n{log_out}\n"
        f"Изменённые файлы:\n{diff_stat}\n\n"
        "Составь краткий, структурированный инженерный отчёт на русском языке в Markdown:\n"
        "1. Что было реализовано и изменено в файлах;\n"
        "2. Какие проверки AXIOMS.py пройдены (score, passed, invariants_ok);\n"
        "3. Что не удалось или требует ручного внимания инженера."
    )
    try:
        report_md = llm(client, params, [{"role": "user", "content": prompt}], 0.2).strip()
    except Exception as exc:
        report_md = f"# Итоговый отчёт Кузницы ({status})\n\nНе удалось получить комментарий LLM: {exc}\n\n## AXIOMS\n```json\n{json.dumps(final_res, ensure_ascii=False, indent=2)}\n```\n\n## Git Log\n```\n{log_out}\n```"
    out_path = log_dir / "final_report.md"
    out_path.write_text(report_md + "\n", encoding="utf-8")
    print(f"[REPORT] Итоговый отчёт сохранён: {out_path}")
    return out_path


def main():
    global API_BASE, ACTIVE_MODEL
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True)
    ap.add_argument("--task-file", default="")
    ap.add_argument("--base-url", default=API_BASE)
    ap.add_argument("--model", default=ACTIVE_MODEL)
    args = ap.parse_args()
    target = Path(args.target).resolve()
    assert (target / "AXIOMS.py").exists(), "AXIOMS.py не найден в --target"

    init_git(target)
    baseline = sha256_file(target / "AXIOMS.py")
    db = ForgeDB(target)
    db.ensure_gitignore(target)
    mailbox = StigmergicMailbox(target, db)
    had_task_queue = bool(args.task_file)
    if args.task_file:
        cnt = load_task_file_into_inbox(args.task_file, mailbox.inbox_dir)
        print(f"[TASK-FILE] Загружено карточек из {args.task_file}: {cnt}")

    API_BASE = args.base_url
    client = OpenAI(base_url=API_BASE, api_key="local", timeout=1800.0)
    ACTIVE_MODEL = resolve_model_id(client, args.model)
    calibrator = Calibrator(API_BASE, ACTIVE_MODEL, state_path=target / ".forge" / "calibration.json", client=client)
    params = {"max_tokens": calibrator.profile.max_tokens, **calibrator.profile.extra_params}

    temperature = 0.2
    empty_cycles = 0
    override_mode = False
    log_dir = target / "swarm_logs"
    log_dir.mkdir(exist_ok=True)
    lf = log_dir / "last_fail.txt"

    base_res = run_axioms(target)
    best_score = base_res["score"]
    breather = DualSwarmOrchestrator(best_score, calibrator)
    lf.write_text(base_res["summary"], encoding="utf-8")
    if base_res["passed"]:
        print("Проект уже проходит все аксиомы.")
        db.close()
        return

    for cycle in range(1, MAX_CYCLES + 1):
        if not axioms_intact(target, baseline):
            sterilize(target)
            if not (target / "AXIOMS.py").exists():
                print("AXIOMS.py удалён — аварийный останов.")
                db.close()
                return

        start = time.time()
        skeleton = build_project_skeleton(target, db.frozen_symbols())
        directive_block, is_new_dir = mailbox.poll_directive(skeleton)
        if had_task_queue and not directive_block:
            print('[QUEUE] Task queue empty - Zero-Idle exit.')
            write_final_report(client, params, target, log_dir, 'QUEUE_EMPTY', cycle - 1, run_axioms(target))
            db.close()
            return
        if is_new_dir:
            empty_cycles = 0
            override_mode = False
            temperature = 0.2
            lf.unlink(missing_ok=True)
            print("[QUEUE] Active task card loaded.")

        last_fail = lf.read_text(encoding="utf-8", errors="replace").strip() if lf.exists() else ""
        last_fail = last_fail + mailbox.inject_trap_antidote(last_fail)
        has_card_now = bool(getattr(mailbox, "_active_card", None))
        bundle = gather_context_bundle(target, skeleton, f"{directive_block}\n{last_fail}", has_active_card=has_card_now)

        try:
            a_text = step_a(client, params, db, skeleton, last_fail, directive_block, bundle, override_mode)
            ack_ok, ack_info = mailbox.verify_ack(a_text)
            if not ack_ok:
                print(f"[QUEUE] {ack_info}")
                lf.write_text(ack_info, encoding="utf-8")
                continue
            if ack_info:
                print(f"[QUEUE] {ack_info}")
                if "Отклонено до генерации" in last_fail:
                    last_fail = ""
                    lf.unlink(missing_ok=True)
            tid, mapped, _ = breather.prepare_step(override_mode, directive_block); temperature = mapped["temperature"]
            print(f"[SWARM] state={breather.core.state} | pool={breather.active_count()}/{breather.core.config.max_pool_size} | ticket=#{tid} | temp={temperature} | ctx={mapped['ctx_limit']} | filter={mapped['filter_mode']} | fit={breather.core.champion.fitness:.3f} | taboo={len(breather.core.taboo)}")
            params["max_tokens"] = calibrator.profile.max_tokens
            candidates = step_b(client, params, a_text, bundle, skeleton, temperature, mapped["ctx_limit"], mapped["filter_mode"])
        except Exception as exc:
            print("LLM call error (retrying):", exc)
            time.sleep(5)
            continue

        if not candidates:
            breather.record_outcome(False, 0.0, (time.time() - start) * 1000.0, LAST_FINISH_REASON)
            empty_cycles += 1
            sterilize(target)
            if empty_cycles >= mapped['session_ttl']:
                db.unfreeze_all()
                breather.session_reset()
                override_mode = True
                empty_cycles = 0
                temperature = 0.6
                mailbox.escalate_to_human(cycle, best_score, last_fail)
            continue

        best, tourney_summary = tournament(client, params, target, candidates, baseline, db, temperature, best_score, mapped["candidate_budget"])
        if best is None:
            breather.record_outcome(False, 0.0, (time.time() - start) * 1000.0, LAST_FINISH_REASON)
            empty_cycles += 1
            sterilize(target)
            lf.write_text((tourney_summary or base_res["summary"]), encoding="utf-8")
            if empty_cycles >= mapped['session_ttl']:
                db.unfreeze_all()
                breather.session_reset()
                override_mode = True
                empty_cycles = 0
                temperature = 0.6
                mailbox.escalate_to_human(cycle, best_score, tourney_summary or last_fail)
            continue

        override_mode = False
        temperature = 0.2
        res = best["res"]

        # Применяем уже проверенного победителя без повторного прогона AXIOMS
        has_card = bool(getattr(mailbox, "_active_card", None) or (getattr(mailbox, "dir_file", None) and mailbox.dir_file.exists()))
        improved = res["score"] > best_score
        if res["invariants_ok"] and improved and apply_atomic_patch(target, best["edits"]):
            best_score = res["score"]
            git(target, "add", "-A", "--", ".", ":!.forge")
            git(target, "commit", "-m", f"evolve: {res['summary'][:60]} (score={res['score']:.3f})")
            empty_cycles = 0
            breather.record_outcome(True, best_score, (time.time() - start) * 1000.0, LAST_FINISH_REASON)
            print(f"[SWARM] collapse_to_leader -> active={breather.active_count()}")
            mailbox.clear_directive()
            lf.write_text(res["summary"], encoding="utf-8")
            print(f"[WIN] Цикл #{cycle}: score={best_score:.3f} | passed={res['passed']}")

            inbox_has_cards = any(
                p.is_file() and p.suffix.lower() in {".json", ".txt"}
                for p in mailbox.inbox_dir.iterdir()
            )
            compress_now = bool(res["passed"] and best_score >= calibrator.score_scale and not inbox_has_cards)
            if compress_now:
                raw = llm(
                    client, params,
                    [{
                        "role": "user",
                        "content": (
                            "Скелет:\n" + json.dumps(build_project_skeleton(target), ensure_ascii=False)[:8000]
                            + "\nСделай 1–3 атомарные правки для удаления лишнего кода "
                            "(рефакторинг без потери поведения). Только JSON-массив."
                        ),
                    }],
                    0.15
                )
                rf = extract_json(raw)
                if isinstance(rf, list) and rf and apply_atomic_patch(target, rf):
                    rres = run_axioms(target)
                    if rres["invariants_ok"] and rres["score"] >= res["score"]:
                        git(target, "add", "-A", "--", ".", ":!.forge")
                        git(target, "commit", "-m", "ratchet: genome compression")
                    else:
                        sterilize(target)
                print("PASSED. Движок завершает работу.")
                db.close()
                return
        else:
            breather.record_outcome(False, 0.0, (time.time() - start) * 1000.0, LAST_FINISH_REASON)
            empty_cycles += 1
            lf.write_text((tourney_summary or base_res["summary"]), encoding="utf-8")
            sterilize(target)

        if time.time() - start > TTL:
            print("TTL exceeded on iteration; continuing next cycle.")

    print(f"MAX_CYCLES ({MAX_CYCLES}) reached — предохранитель остановил эволюцию.")
    db.close()


if __name__ == "__main__":
    main()
