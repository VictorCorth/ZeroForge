"""slot_router.py - Dual-Slot Inference Router (Slot B :8081 Recon / Slot A :8080 Synthesis)."""

from dataclasses import dataclass
from typing import Dict, Optional, Sequence
from swarm_engine import CusumDetector


@dataclass(frozen=True)
class ComputeSlot:
    name: str
    port: int
    base_url: str
    role: str
    model_hint: str
    max_context: int


@dataclass(frozen=True)
class RouteDecision:
    slot: ComputeSlot
    reason: str
    cusum_alarm: bool
    cusum_stat: float
    escalated: bool


SLOT_B_RECON = ComputeSlot(
    name="slot_b_recon",
    port=8081,
    base_url="http://127.0.0.1",
    role="fast_recon",
    model_hint="qwen-7b-14b-rtx3060",
    max_context=8192,
)

SLOT_A_SYNTHESIS = ComputeSlot(
    name="slot_a_synthesis",
    port=8080,
    base_url="http://127.0.0.1",
    role="heavy_synthesis",
    model_hint="qwen4-35b-a3b",
    max_context=32768,
)


class DualSlotRouter:
    """Routes tasks between fast Slot B (:8081) and heavy Slot A (:8080) using complexity & CUSUM."""

    def __init__(
        self,
        slot_a: ComputeSlot = SLOT_A_SYNTHESIS,
        slot_b: ComputeSlot = SLOT_B_RECON,
        complexity_threshold: float = 0.60,
        cusum_threshold: float = 3.5,
    ) -> None:
        self.slot_a = slot_a
        self.slot_b = slot_b
        self.complexity_threshold = float(complexity_threshold)
        self.cusum_threshold = float(cusum_threshold)
        self.cusum = CusumDetector(slack_k=0.5, threshold_h=self.cusum_threshold)
        self._baseline_losses: list[float] = []
        self.route_counts: Dict[str, int] = {self.slot_a.name: 0, self.slot_b.name: 0}

    def observe_quality(self, quality_metric: float) -> tuple[bool, float]:
        val = float(quality_metric)
        if not self.cusum.calibrated:
            self._baseline_losses.append(val)
            if len(self._baseline_losses) >= 5:
                self.cusum.calibrate(self._baseline_losses)
            return False, 0.0
        return self.cusum.update(val)

    def route(
        self,
        complexity_score: float,
        context_tokens: int = 2048,
        force_synthesis: bool = False,
        recent_quality: Optional[float] = None,
    ) -> RouteDecision:
        alarm, stat = self.observe_quality(recent_quality) if recent_quality is not None else (False, 0.0)
        comp = max(0.0, min(1.0, float(complexity_score)))
        tokens = max(1, int(context_tokens))

        if force_synthesis:
            chosen, reason, esc = self.slot_a, "FORCED_SYNTHESIS_SLOT_A", False
        elif alarm and stat >= self.cusum_threshold:
            chosen, reason, esc = self.slot_a, "CUSUM_DRIFT_ESCALATION_TO_SLOT_A", True
        elif tokens > self.slot_b.max_context:
            chosen, reason, esc = self.slot_a, "CONTEXT_EXCEEDS_SLOT_B_LIMIT", True
        elif comp >= self.complexity_threshold:
            chosen, reason, esc = self.slot_a, "HIGH_COMPLEXITY_SYNTHESIS", False
        else:
            chosen, reason, esc = self.slot_b, "FAST_RECON_SLOT_B", False

        self.route_counts[chosen.name] = self.route_counts.get(chosen.name, 0) + 1
        return RouteDecision(
            slot=chosen,
            reason=reason,
            cusum_alarm=alarm,
            cusum_stat=round(stat, 6),
            escalated=esc,
        )

    def warmup_cusum(self, baseline_series: Sequence[float]) -> bool:
        self._baseline_losses = [float(x) for x in baseline_series]
        return self.cusum.calibrate(self._baseline_losses)
