# -*- coding: utf-8 -*-
"""calibrator.py ? ZeroForgeZeroForgeZeroForge? ZeroForgeZeroForgeZeroForge? LLM-ZeroForgeZeroForgeZeroForge ? ZeroForgeZeroForge ZeroForge zero_forge v6.3."""

from dataclasses import asdict, dataclass, field
import json
import pathlib
import statistics
from typing import Any, Dict, List, Optional


@dataclass
class CalibrationProfile:
    endpoint: str
    model_id: str
    temperature: float = 0.25
    ctx_limit: int = 7500
    max_tokens: int = 4096
    extra_params: Dict[str, Any] = field(default_factory=dict)
    latency_baseline_ms: Optional[float] = None


def normalize_endpoint(endpoint: str) -> str:
    ep = (endpoint or "").strip().rstrip("/").lower()
    return ep.replace("://localhost", "://127.0.0.1")


class Calibrator:
    def __init__(
        self,
        endpoint: str,
        model_id: str,
        state_path: Optional[pathlib.Path] = None,
        client: Any = None,
        warmup_calls: int = 1,
        baseline_window: int = 3,
    ) -> None:
        norm_ep = normalize_endpoint(endpoint)
        norm_mid = (model_id or "").strip().lower()
        self._key = f"{norm_ep}|{norm_mid}"
        self._raw_model_id = (model_id or "").strip() or norm_mid
        self._state_path = pathlib.Path(state_path) if state_path else pathlib.Path(".forge/calibration.json")
        self._warmup_calls = max(0, int(warmup_calls))
        self._baseline_window = max(1, int(baseline_window))
        self._seen_calls = 0
        self._lat_samples: List[float] = []
        self._slow_streak = 0
        self._score_scale = 10.0
        self._all_profiles: Dict[str, Dict[str, Any]] = {}
        self._profile = CalibrationProfile(endpoint=norm_ep, model_id=norm_mid)
        self._load_state()
        if client is not None:
            self.probe_capabilities(client)
        self._save_state()

    def _load_state(self) -> None:
        if not self._state_path.is_file():
            return
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._score_scale = max(1.0, float(data.get("score_scale", 10.0)))
                profs = data.get("profiles")
                if isinstance(profs, dict):
                    self._all_profiles = dict(profs)
                    saved = profs.get(self._key)
                    if isinstance(saved, dict):
                        self._profile = CalibrationProfile(
                            endpoint=self._profile.endpoint,
                            model_id=self._profile.model_id,
                            temperature=float(saved.get("temperature", 0.25)),
                            ctx_limit=int(saved.get("ctx_limit", 7500)),
                            max_tokens=int(saved.get("max_tokens", 4096)),
                            extra_params=dict(saved.get("extra_params") or {}),
                            latency_baseline_ms=saved.get("latency_baseline_ms"),
                        )
        except Exception:
            pass

    def _save_state(self) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        self._all_profiles[self._key] = asdict(self._profile)
        payload = {"score_scale": round(self._score_scale, 4), "profiles": self._all_profiles}
        self._state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    @property
    def profile(self) -> CalibrationProfile:
        return self._profile

    @property
    def score_scale(self) -> float:
        return self._score_scale

    def probe_capabilities(self, client: Any) -> Dict[str, Any]:
        supported: Dict[str, Any] = {}
        for flag in ({"reasoning_effort": "off"}, {"reasoning_effort": "low"}, {"enable_thinking": False}):
            if "reasoning_effort" in supported and "reasoning_effort" in flag:
                continue
            try:
                client.chat.completions.create(
                    model=self._raw_model_id,
                    messages=[{"role": "user", "content": "ping"}],
                    max_tokens=8,
                    temperature=0.0,
                    **flag,
                )
                supported.update(flag)
            except Exception as exc:
                if "400" in str(exc) or "Bad Request" in str(exc):
                    continue
        self._profile.extra_params = supported
        self._save_state()
        return dict(supported)

    def observe(self, latency_ms: float, finish_reason: str = "stop", raw_score: float = 0.0) -> CalibrationProfile:
        before_snap = (asdict(self._profile), round(self._score_scale, 4))
        if float(raw_score) > self._score_scale:
            self._score_scale = float(raw_score)
        self._seen_calls += 1
        dt = max(1.0, float(latency_ms))
        if self._seen_calls > self._warmup_calls:
            if self._profile.latency_baseline_ms is None:
                self._lat_samples.append(dt)
                if len(self._lat_samples) >= self._baseline_window:
                    self._profile.latency_baseline_ms = round(float(statistics.median(self._lat_samples)), 2)
            else:
                if dt > 2.5 * self._profile.latency_baseline_ms:
                    self._slow_streak += 1
                    if self._slow_streak >= 2:
                        self._profile.ctx_limit = max(3500, self._profile.ctx_limit - 1500)
                        self._slow_streak = 0
                else:
                    self._slow_streak = 0
        if (finish_reason or "").strip().lower() == "length":
            if self._profile.max_tokens < 16384:
                self._profile.max_tokens = min(16384, self._profile.max_tokens + 2048)
            else:
                self._profile.ctx_limit = max(3500, self._profile.ctx_limit - 1500)
        if (asdict(self._profile), round(self._score_scale, 4)) != before_snap:
            self._save_state()
        return self._profile
