"""
evo_core.py — Изолированное эволюционное ядро с контрактом ask/tell.
Архитектура: Sans-I/O, явный конечный автомат (FSM), ограниченные буферы.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


class SwarmState:
    IDLE_ANCHOR = "IDLE_ANCHOR"
    EXPANDING = "EXPANDING"
    CONVERGING = "CONVERGING"
    QUARANTINE = "QUARANTINE"


class Archetype:
    ANCHOR = "ANCHOR"
    CONSERVATIVE = "CONSERVATIVE"
    EXPLORER = "EXPLORER"
    SKEPTIC = "SKEPTIC"


@dataclass(frozen=True)
class SwarmConfig:
    max_pool_size: int = 16
    taboo_capacity: int = 64
    active_tickets_limit: int = 64
    max_entropy_bytes: int = 65536
    min_trials_for_promotion: int = 3
    promotion_margin: float = 1.08
    min_promotion_fitness: float = 0.05
    degradation_latency_mult: float = 2.2
    penalty_slow: float = 0.90
    penalty_fail: float = 0.60
    expand_fail_threshold: int = 2
    quarantine_fail_threshold: int = 6
    collapse_win_threshold: int = 4
    ema_alpha: float = 0.25
    param_min: float = 0.0
    param_max: float = 1.0


@dataclass
class Candidate:
    candidate_id: int
    params: Dict[str, float]
    archetype: str
    fitness: float = 0.0
    ema_latency_ms: float = 0.0
    trials: int = 0
    failures: int = 0
    best_branch_params: Dict[str, float] = field(default_factory=dict)
    best_branch_fitness: float = 0.0


@dataclass(frozen=True)
class TicketRecord:
    ticket_id: int
    candidate_id: int
    params_hash: int


class RingBuffer:
    def __init__(self, capacity: int) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self.capacity = capacity
        self._items: List[int] = []
        self._lookup: set = set()

    def add(self, value: int) -> None:
        if value in self._lookup:
            return
        if len(self._items) >= self.capacity:
            evicted = self._items.pop(0)
            self._lookup.discard(evicted)
        self._items.append(value)
        self._lookup.add(value)

    def __contains__(self, value: int) -> bool:
        return value in self._lookup

    def __len__(self) -> int:
        return len(self._items)

    def clear(self) -> None:
        self._items.clear()
        self._lookup.clear()


def _djb2_hash(params: Dict[str, float]) -> int:
    acc = 5381
    for key in sorted(params.keys()):
        for ch in key:
            acc = ((acc << 5) + acc + ord(ch)) & 0xFFFFFFFF
        quantized = int(round(params[key] * 10000))
        acc = ((acc << 5) + acc + quantized) & 0xFFFFFFFF
    return acc


def _clamp(value: float, low: float, high: float) -> float:
    if value < low:
        return low
    if value > high:
        return high
    return value


class EvoCore:
    def __init__(
        self,
        base_params: Dict[str, float],
        config: Optional[SwarmConfig] = None,
        initial_entropy: bytes = b"\x17\x42\x89\x3c\x5a\x71\x9e\x2b",
    ) -> None:
        if not base_params:
            raise ValueError("base_params must not be empty")

        self.config = config if config is not None else SwarmConfig()
        self._param_keys: Tuple[str, ...] = tuple(sorted(base_params.keys()))
        self._entropy: bytearray = bytearray()
        self._entropy_cursor: int = 0
        self._prng_state: int = 0x9E3779B9
        self._synth_counter: int = 0
        self.feed_entropy(initial_entropy)

        self.state: str = SwarmState.IDLE_ANCHOR
        self._next_candidate_id: int = 1
        self._next_ticket_id: int = 1
        self._rr_cursor: int = 0
        self._consecutive_failures: int = 0
        self._consecutive_wins: int = 0
        self._quarantine_cooldown: int = 0

        self.taboo = RingBuffer(self.config.taboo_capacity)
        self.evaluated_hashes = RingBuffer(self.config.taboo_capacity)
        self._tickets: Dict[int, TicketRecord] = {}

        clean_base = self._normalize_params(base_params)
        champion = Candidate(
            candidate_id=self._alloc_candidate_id(),
            params=clean_base,
            archetype=Archetype.ANCHOR,
            best_branch_params=dict(clean_base),
        )
        self.champion: Candidate = champion
        self.pool: List[Candidate] = [champion]

    def _alloc_candidate_id(self) -> int:
        cid = self._next_candidate_id
        self._next_candidate_id += 1
        return cid

    def _alloc_ticket_id(self) -> int:
        tid = self._next_ticket_id
        self._next_ticket_id += 1
        return tid

    def _normalize_params(self, raw: Dict[str, float]) -> Dict[str, float]:
        normalized: Dict[str, float] = {}
        for key in self._param_keys:
            val = float(raw.get(key, self.config.param_min))
            normalized[key] = round(
                _clamp(val, self.config.param_min, self.config.param_max), 6
            )
        return normalized

    def feed_entropy(self, chunk: bytes) -> None:
        if not chunk:
            return
        limit = self.config.max_entropy_bytes
        if len(chunk) >= limit:
            self._entropy = bytearray(chunk[-limit:])
            self._entropy_cursor = 0
            return
        overflow = (len(self._entropy) + len(chunk)) - limit
        if overflow > 0:
            del self._entropy[:overflow]
            self._entropy_cursor = max(0, self._entropy_cursor - overflow)
        self._entropy.extend(chunk)

    def _next_byte(self) -> int:
        if not self._entropy:
            self._entropy.extend(b"\x3b\x7f\x19\xc4")
        idx = self._entropy_cursor % len(self._entropy)
        ent = self._entropy[idx]
        self._entropy_cursor = (self._entropy_cursor + 1) % len(self._entropy)
        self._prng_state = ((self._prng_state * 1664525) + 1013904223 + ent) & 0xFFFFFFFF
        return (self._prng_state >> 24) & 0xFF

    def _step_for_archetype(self, archetype: str) -> float:
        if archetype == Archetype.CONSERVATIVE:
            return 0.02
        if archetype == Archetype.EXPLORER:
            return 0.07
        return 0.01

    def _select_parent_tournament(self) -> Candidate:
        tested = [c for c in self.pool if c.trials > 0]
        if not tested:
            return self.champion
        if len(tested) == 1:
            return tested[0]

        idx_a = self._next_byte() % len(tested)
        idx_b = self._next_byte() % len(tested)
        if idx_a == idx_b:
            idx_b = (idx_a + 1) % len(tested)

        cand_a = tested[idx_a]
        cand_b = tested[idx_b]
        if cand_a.fitness >= cand_b.fitness:
            return cand_a
        return cand_b

    def _crossover_and_mutate(
        self,
        parent_a: Dict[str, float],
        parent_b: Dict[str, float],
        archetype: str,
    ) -> Dict[str, float]:
        child: Dict[str, float] = {}
        step = self._step_for_archetype(archetype)

        for key in self._param_keys:
            selector = self._next_byte()
            gene = parent_a[key] if (selector & 1) == 0 else parent_b[key]
            if (selector & 2) != 0:
                magnitude = ((self._next_byte() / 255.0) * 2.0) - 1.0
                gene = gene + (magnitude * step)
            child[key] = round(
                _clamp(gene, self.config.param_min, self.config.param_max), 6
            )
        return child

    def _synthesize_unique_params(
        self,
        primary_source: Dict[str, float],
        secondary_source: Dict[str, float],
        archetype: str,
    ) -> Dict[str, float]:
        self._synth_counter += 1
        candidate_params = dict(primary_source)
        for attempt in range(12):
            trial = self._crossover_and_mutate(
                primary_source, secondary_source, archetype
            )
            p_hash = _djb2_hash(trial)
            if p_hash not in self.taboo and p_hash not in self.evaluated_hashes:
                return trial
            candidate_params = trial
            if attempt >= 6:
                archetype = Archetype.EXPLORER
        span = max(1e-6, self.config.param_max - self.config.param_min)
        last_shifted: Dict[str, float] = dict(candidate_params)
        for step in range(1, 65):
            shifted: Dict[str, float] = {}
            for idx, key in enumerate(self._param_keys):
                delta = (((self._synth_counter + step + idx) * 2654435761) & 0xFFFF) / 65535.0
                raw_val = candidate_params[key] + (delta * span * 0.37)
                wrapped = self.config.param_min + ((raw_val - self.config.param_min) % span)
                shifted[key] = round(_clamp(wrapped, self.config.param_min, self.config.param_max), 6)
            last_shifted = shifted
            if _djb2_hash(shifted) not in self.taboo:
                return shifted
        return last_shifted

    def ask(self) -> Tuple[int, Dict[str, float]]:
        if self.state == SwarmState.IDLE_ANCHOR or len(self.pool) == 1:
            target = self.champion
        else:
            target = self.pool[self._rr_cursor % len(self.pool)]
            self._rr_cursor = (self._rr_cursor + 1) % len(self.pool)

        if len(self._tickets) >= self.config.active_tickets_limit:
            oldest_ticket = next(iter(self._tickets))
            del self._tickets[oldest_ticket]

        tid = self._alloc_ticket_id()
        p_hash = _djb2_hash(target.params)
        self._tickets[tid] = TicketRecord(
            ticket_id=tid,
            candidate_id=target.candidate_id,
            params_hash=p_hash,
        )
        return tid, dict(target.params)

    def tell(
        self,
        ticket_id: int,
        score: float,
        latency_ms: float,
        ok: bool,
    ) -> bool:
        record = self._tickets.pop(ticket_id, None)
        if record is None:
            return False

        candidate = self._find_candidate(record.candidate_id)
        if candidate is None:
            return False

        self.evaluated_hashes.add(record.params_hash)
        safe_latency = max(0.001, float(latency_ms))
        safe_score = float(score)

        if candidate.trials == 0:
            candidate.ema_latency_ms = safe_latency
        else:
            alpha = self.config.ema_alpha
            candidate.ema_latency_ms = (
                alpha * safe_latency + (1.0 - alpha) * candidate.ema_latency_ms
            )

        degraded = (
            self.champion.trials > 0
            and self.champion.ema_latency_ms > 0.0
            and safe_latency
            > (self.champion.ema_latency_ms * self.config.degradation_latency_mult)
        )
        effective_ok = bool(ok) and not degraded

        if effective_ok:
            latency_factor = 1.0 / (1.0 + (safe_latency / 1000.0))
            reward = max(0.0, safe_score) * latency_factor
            if candidate.trials == 0:
                candidate.fitness = reward
            else:
                alpha = self.config.ema_alpha
                candidate.fitness = (
                    alpha * reward + (1.0 - alpha) * candidate.fitness
                )
            candidate.trials += 1
            candidate.failures = 0
            if candidate.fitness >= candidate.best_branch_fitness:
                candidate.best_branch_fitness = candidate.fitness
                candidate.best_branch_params = dict(candidate.params)
            self._consecutive_failures = 0
            self._consecutive_wins += 1
        else:
            penalty = (
                self.config.penalty_slow if ok and degraded else self.config.penalty_fail
            )
            candidate.fitness = candidate.fitness * penalty
            candidate.trials += 1
            candidate.failures += 1
            self._consecutive_wins = 0
            self._consecutive_failures += 1

            if candidate.failures >= 2 and candidate.candidate_id != self.champion.candidate_id:
                self.taboo.add(record.params_hash)
                self._hot_rebirth(candidate)

        self._maybe_promote_champion(candidate)
        self._update_fsm()
        return True
    def _find_candidate(self, candidate_id: int) -> Optional[Candidate]:
        for cand in self.pool:
            if cand.candidate_id == candidate_id:
                return cand
        return None

    def _hot_rebirth(self, weak_candidate: Candidate) -> None:
        branch_anchor = (
            weak_candidate.best_branch_params
            if weak_candidate.best_branch_fitness > 0.0
            else weak_candidate.params
        )
        partner = self._select_parent_tournament()
        new_params = self._synthesize_unique_params(
            primary_source=branch_anchor,
            secondary_source=partner.params,
            archetype=weak_candidate.archetype,
        )
        weak_candidate.candidate_id = self._alloc_candidate_id()
        weak_candidate.params = new_params
        weak_candidate.fitness = 0.0
        weak_candidate.ema_latency_ms = 0.0
        weak_candidate.trials = 0
        weak_candidate.failures = 0

    def _maybe_promote_champion(self, candidate: Candidate) -> None:
        if candidate.candidate_id == self.champion.candidate_id:
            return
        if candidate.trials < self.config.min_trials_for_promotion:
            return
        threshold = max(
            self.champion.fitness * self.config.promotion_margin,
            self.config.min_promotion_fitness,
        )
        if candidate.fitness >= threshold:
            self.champion.archetype = Archetype.CONSERVATIVE
            candidate.archetype = Archetype.ANCHOR
            self.champion = candidate
            self.state = SwarmState.CONVERGING

    def _expand_pool(self) -> None:
        if len(self.pool) >= self.config.max_pool_size:
            return
        archetypes = (
            Archetype.CONSERVATIVE,
            Archetype.EXPLORER,
            Archetype.SKEPTIC,
        )
        slots_to_add = min(3, self.config.max_pool_size - len(self.pool))
        for idx in range(slots_to_add):
            arch = archetypes[idx % len(archetypes)]
            parent_a = self._select_parent_tournament()
            child_params = self._synthesize_unique_params(
                primary_source=parent_a.params,
                secondary_source=self.champion.params,
                archetype=arch,
            )
            clone = Candidate(
                candidate_id=self._alloc_candidate_id(),
                params=child_params,
                archetype=arch,
                best_branch_params=dict(child_params),
            )
            self.pool.append(clone)

    def _collapse_pool_to_anchor(self) -> None:
        self.champion.archetype = Archetype.ANCHOR
        self.pool = [self.champion]
        self._rr_cursor = 0
        champ_id = self.champion.candidate_id
        stale = [
            tid for tid, rec in self._tickets.items() if rec.candidate_id != champ_id
        ]
        for tid in stale:
            del self._tickets[tid]

    def _update_fsm(self) -> None:
        if self.state == SwarmState.QUARANTINE:
            if self._quarantine_cooldown > 0:
                self._quarantine_cooldown -= 1
            if self._quarantine_cooldown == 0 and self._consecutive_wins >= 1:
                self.state = SwarmState.IDLE_ANCHOR
            return

        if self._consecutive_failures >= self.config.quarantine_fail_threshold:
            self.state = SwarmState.QUARANTINE
            self._quarantine_cooldown = 3
            self._collapse_pool_to_anchor()
            return

        if self._consecutive_failures >= self.config.expand_fail_threshold:
            self.state = SwarmState.EXPANDING
            self._expand_pool()
            return

        if (
            self.state in (SwarmState.EXPANDING, SwarmState.CONVERGING)
            and self._consecutive_wins >= self.config.collapse_win_threshold
        ):
            self.state = SwarmState.IDLE_ANCHOR
            self._collapse_pool_to_anchor()

    def export_consensus_pulse(self) -> Dict[str, object]:
        return {
            "schema": "evo_pulse_v3",
            "state": self.state,
            "fitness": round(self.champion.fitness, 6),
            "ema_latency_ms": round(self.champion.ema_latency_ms, 3),
            "trials": self.champion.trials,
            "params": dict(self.champion.params),
            "params_hash": _djb2_hash(self.champion.params),
        }

    def ingest_consensus_pulse(self, pulse: Dict[str, object]) -> bool:
        if not isinstance(pulse, dict) or pulse.get("schema") != "evo_pulse_v3":
            return False
        raw_params = pulse.get("params")
        if not isinstance(raw_params, dict) or set(raw_params.keys()) != set(self._param_keys):
            return False
        try:
            trials = int(pulse.get("trials", 0))
            remote_fitness = float(pulse.get("fitness", 0.0))
        except (TypeError, ValueError):
            return False
        if trials < self.config.min_trials_for_promotion or remote_fitness <= 0.0:
            return False

        clean_params = self._normalize_params(raw_params)
        p_hash = _djb2_hash(clean_params)
        if p_hash in self.taboo or any(_djb2_hash(c.params) == p_hash for c in self.pool):
            return False

        immigrant = Candidate(
            candidate_id=self._alloc_candidate_id(),
            params=clean_params,
            archetype=Archetype.SKEPTIC,
            best_branch_params=dict(clean_params),
        )
        if len(self.pool) < self.config.max_pool_size:
            self.pool.append(immigrant)
        else:
            non_champs = [c for c in self.pool if c.candidate_id != self.champion.candidate_id]
            if not non_champs:
                return False
            weakest = min(non_champs, key=lambda c: c.fitness)
            self.pool[self.pool.index(weakest)] = immigrant

        if self.state == SwarmState.IDLE_ANCHOR:
            self.state = SwarmState.EXPANDING
        return True

    def soft_reset_branch(self, new_entropy: bytes = b"") -> None:
        if new_entropy:
            self.feed_entropy(new_entropy)
        self.pool = [self.champion]
        self._rr_cursor = 0
        self._consecutive_failures = 0
        self._consecutive_wins = 0
        self._quarantine_cooldown = 0
        self._tickets.clear()
        self.state = SwarmState.IDLE_ANCHOR

    def reset_zero_trace(self, keep_champion: bool = True) -> None:
        self._tickets.clear()
        self.taboo.clear()
        self.evaluated_hashes.clear()
        if keep_champion:
            self._collapse_pool_to_anchor()
        self.state = SwarmState.IDLE_ANCHOR
        self._consecutive_failures = 0
        self._consecutive_wins = 0