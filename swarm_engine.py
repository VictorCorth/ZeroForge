"""swarm_engine.py - Pure Sans-I/O autonomous swarm and federation engine."""

from dataclasses import dataclass, field
import math
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple



from vector_core import VectorCore

@dataclass
class SwarmConfig:
    max_pool_size: int = 16

@dataclass
class _ChampionView:
    params: Dict[str, float]
    fitness: float = 0.0

class _VectorCoreAdapter:
    def __init__(self, base_params: Dict[str, float], config: Optional[SwarmConfig] = None, initial_entropy: bytes = b"") -> None:
        self.keys = tuple(sorted(base_params.keys())) or ("default",)
        seed = int.from_bytes((initial_entropy or b"\x5e\xed\x32\x10")[:4].ljust(4, b"\x00"), "big")
        self.vcore = VectorCore(dims=len(self.keys), seed=seed)
        self.vcore.anchor = [max(0.0, min(1.0, float(base_params.get(k, 0.5)))) for k in self.keys]
        self.config = config if config is not None else SwarmConfig()
        self.champion = _ChampionView(params={k: self.vcore.anchor[i] for i, k in enumerate(self.keys)}, fitness=0.0)
        self._pending: Dict[int, Tuple[int, Tuple[float, ...]]] = {}
        self._tid = 0

    def ask(self) -> Tuple[int, Dict[str, float]]:
        self._tid += 1
        arm, vec = self.vcore.ask_vec()
        self._pending[self._tid] = (arm, vec)
        return self._tid, {self.keys[i]: vec[i] for i in range(len(self.keys))}

    def tell(self, ticket_id: int, score: float, latency_ms: float, ok: bool) -> bool:
        arm, vec = self._pending.pop(ticket_id, (0, tuple(self.vcore.anchor)))
        rew = max(0.0, float(score)) if ok else 0.0
        imp = self.vcore.tell_vec(arm, vec, (rew, 1.0 / max(1.0, float(latency_ms))), rew)
        if imp or rew > self.champion.fitness:
            self.champion.fitness = max(self.champion.fitness, rew)
            self.champion.params = {self.keys[i]: self.vcore.anchor[i] for i in range(len(self.keys))}
        return imp

    def export_consensus_pulse(self) -> Dict[str, object]:
        return {"schema": "evo_pulse_v3", "fitness": self.champion.fitness, "params": dict(self.champion.params)}

    def ingest_consensus_pulse(self, pulse: Dict[str, object]) -> bool:
        p = pulse.get("params")
        if not isinstance(p, dict):
            return False
        for i, k in enumerate(self.keys):
            if k in p:
                self.vcore.anchor[i] = max(0.0, min(1.0, float(p[k])))
        self.champion.params = {self.keys[i]: self.vcore.anchor[i] for i in range(len(self.keys))}
        return True

    def reset_zero_trace(self, keep_champion: bool = False) -> None:
        self.vcore.zero_trace()
        self._pending.clear()
        if not keep_champion:
            self.champion.fitness = 0.0

class ClusterState:
    SPAWNED = "SPAWNED"
    ACTIVE = "ACTIVE"
    CONVERGED = "CONVERGED"
    RELEASED = "RELEASED"


@dataclass(frozen=True)
class RaimResult:
    consensus_value: float
    mad_sigma: float
    outlier_indices: Tuple[int, ...]
    degraded: bool
    status: str


class RaimAggregator:
    """Ensemble RAIM aggregator using subspace masking and Median/MAD."""

    MAD_SCALE = 1.4826

    def __init__(self, z_threshold: float = 3.5, min_channels: int = 4) -> None:
        if z_threshold <= 0.0:
            raise ValueError("z_threshold must be positive")
        if min_channels < 3:
            raise ValueError("min_channels must be >= 3")
        self.z_threshold = float(z_threshold)
        self.min_channels = int(min_channels)

    @staticmethod
    def _median(values: Sequence[float]) -> float:
        ordered = sorted(values)
        n = len(ordered)
        mid = n // 2
        if n % 2 == 1:
            return float(ordered[mid])
        return 0.5 * (float(ordered[mid - 1]) + float(ordered[mid]))

    def evaluate(self, channels: Sequence[float]) -> RaimResult:
        clean = [float(x) for x in channels if math.isfinite(float(x))]
        n = len(clean)
        if n == 0:
            return RaimResult(0.0, 0.0, (), True, "NO_DATA")
        if n < self.min_channels:
            med = self._median(clean)
            return RaimResult(round(med, 6), 0.0, (), True, "DEGRADED_LOW_N")

        clone_medians: List[float] = []
        for skip_idx in range(n):
            subset = [clean[i] for i in range(n) if i != skip_idx]
            clone_medians.append(self._median(subset))

        consensus = self._median(clone_medians)
        abs_devs = [abs(x - consensus) for x in clean]
        mad_sigma = self.MAD_SCALE * self._median(abs_devs)

        outliers: List[int] = []
        if mad_sigma > 1e-9:
            for idx, val in enumerate(clean):
                z_score = abs(val - consensus) / mad_sigma
                if z_score > self.z_threshold:
                    outliers.append(idx)

        status = "OUTLIER_ISOLATED" if outliers else "NOMINAL"
        return RaimResult(
            consensus_value=round(consensus, 6),
            mad_sigma=round(mad_sigma, 6),
            outlier_indices=tuple(outliers),
            degraded=bool(outliers),
            status=status,
        )


class CusumDetector:
    """Two-sided CUSUM drift detector with baseline window calibration."""

    def __init__(self, slack_k: float = 0.5, threshold_h: float = 5.0) -> None:
        if slack_k < 0.0 or threshold_h <= 0.0:
            raise ValueError("Invalid CUSUM parameters")
        self.slack_k = float(slack_k)
        self.threshold_h = float(threshold_h)
        self.baseline_mean: float = 0.0
        self.baseline_std: float = 1.0
        self.calibrated: bool = False
        self.s_pos: float = 0.0
        self.s_neg: float = 0.0

    def calibrate(self, clean_window: Sequence[float]) -> bool:
        vals = [float(x) for x in clean_window if math.isfinite(float(x))]
        if len(vals) < 4:
            return False
        mean = sum(vals) / len(vals)
        var = sum((x - mean) ** 2 for x in vals) / max(1, len(vals) - 1)
        self.baseline_mean = mean
        self.baseline_std = math.sqrt(max(var, 1e-9))
        self.calibrated = True
        self.reset()
        return True

    def reset(self) -> None:
        self.s_pos = 0.0
        self.s_neg = 0.0

    def update(self, value: float) -> Tuple[bool, float]:
        z = (float(value) - self.baseline_mean) / self.baseline_std
        self.s_pos = max(0.0, self.s_pos + z - self.slack_k)
        self.s_neg = max(0.0, self.s_neg - z - self.slack_k)
        alarm = (self.s_pos > self.threshold_h) or (self.s_neg > self.threshold_h)
        return alarm, round(max(self.s_pos, self.s_neg), 6)


@dataclass(frozen=True)
class GatewaySummary:
    cluster_id: str
    species: str
    state: str
    best_fitness: float
    consensus_signal: float
    drift_score: float
    degraded: bool


class GenePool:
    """Bounded horizontal gene exchange strictly isolated by species."""

    def __init__(self, max_per_species: int = 8) -> None:
        self.max_per_species = max(1, int(max_per_species))
        self._pools: Dict[str, List[Tuple[float, Dict[str, object]]]] = {}

    def publish(self, species: str, pulse: Dict[str, object]) -> None:
        if pulse.get("schema") != "evo_pulse_v3":
            return
        fitness = float(pulse.get("fitness", 0.0))
        if fitness <= 0.0:
            return
        bucket = self._pools.setdefault(species, [])
        bucket.append((fitness, dict(pulse)))
        bucket.sort(key=lambda item: item[0], reverse=True)
        if len(bucket) > self.max_per_species:
            del bucket[self.max_per_species :]

    def fetch(self, species: str, limit: int = 2) -> List[Dict[str, object]]:
        bucket = self._pools.get(species, [])
        return [dict(item[1]) for item in bucket[: max(0, int(limit))]]

    def clear(self) -> None:
        self._pools.clear()


class SubCluster:
    """Isolated evolutionary subcluster governed by an explicit FSM."""

    def __init__(
        self,
        cluster_id: str,
        species: str,
        base_params: Dict[str, float],
        config: Optional[SwarmConfig] = None,
        initial_entropy: bytes = b"\x17\x42\x89\x3c\x5a\x71\x9e\x2b",
    ) -> None:
        self.cluster_id = str(cluster_id)
        self.species = str(species)
        self.base_params = {str(k): float(v) for k, v in base_params.items()}
        self.state = ClusterState.SPAWNED
        self.core = _VectorCoreAdapter(self.base_params, config=config, initial_entropy=initial_entropy)
        self.raim = RaimAggregator()
        self.cusum = CusumDetector()
        self.idle_steps: int = 0
        self.best_fitness: float = 0.0
        self.last_consensus: float = 0.0
        self.last_drift: float = 0.0
        self.last_degraded: bool = False

    def activate(self) -> None:
        if self.state == ClusterState.SPAWNED:
            self.state = ClusterState.ACTIVE

    def step(
        self,
        channels: Sequence[float],
        eval_fn: Callable[[Dict[str, float], float], Tuple[float, float, bool]],
        gene_pool: GenePool,
    ) -> GatewaySummary:
        if self.state == ClusterState.RELEASED:
            raise RuntimeError("Cannot step a RELEASED subcluster")
        if self.state == ClusterState.SPAWNED:
            self.state = ClusterState.ACTIVE

        raim_res = self.raim.evaluate(channels)
        self.last_consensus = raim_res.consensus_value
        self.last_degraded = raim_res.degraded

        if not self.cusum.calibrated:
            if not raim_res.degraded:
                self._cal_buffer = getattr(self, "_cal_buffer", [])
                self._cal_buffer.append(raim_res.consensus_value)
                if len(self._cal_buffer) >= 4:
                    self.cusum.calibrate(self._cal_buffer)
            self.last_drift = 0.0
            alarm, drift = False, 0.0
        else:
            alarm, drift = self.cusum.update(raim_res.consensus_value)
            self.last_drift = drift

        for pulse in gene_pool.fetch(self.species, limit=2):
            self.core.ingest_consensus_pulse(pulse)

        ticket_id, params = self.core.ask()
        score, latency_ms, ok = eval_fn(params, raim_res.consensus_value)
        self.core.tell(ticket_id, score, latency_ms, ok)

        top_fit = float(self.core.champion.fitness)
        if top_fit > self.best_fitness + 1e-6:
            self.best_fitness = top_fit
            self.idle_steps = 0
            gene_pool.publish(self.species, self.core.export_consensus_pulse())
        else:
            self.idle_steps += 1

        if not alarm and self.idle_steps >= 15 and self.best_fitness > 0.0:
            self.state = ClusterState.CONVERGED
        elif alarm and self.state == ClusterState.CONVERGED:
            self.state = ClusterState.ACTIVE
            self.idle_steps = 0

        return GatewaySummary(
            cluster_id=self.cluster_id,
            species=self.species,
            state=self.state,
            best_fitness=round(self.best_fitness, 6),
            consensus_signal=self.last_consensus,
            drift_score=self.last_drift,
            degraded=self.last_degraded,
        )

    def release(self) -> None:
        self.core.reset_zero_trace(keep_champion=False)
        self.cusum.reset()
        self.best_fitness = 0.0
        self.last_consensus = 0.0
        self.last_drift = 0.0
        self.state = ClusterState.RELEASED


class AutonomousSwarm:
    """Autonomous multi-cluster orchestrator with auto-budding, cloning, and Zero-Trace release."""

    def __init__(self, max_clusters: int = 16, drift_bud_threshold: float = 4.5) -> None:
        if max_clusters < 1:
            raise ValueError("max_clusters must be >= 1")
        self.max_clusters = int(max_clusters)
        self.drift_bud_threshold = float(drift_bud_threshold)
        self.gene_pool = GenePool(max_per_species=8)
        self._clusters: Dict[str, SubCluster] = {}
        self._spawn_seq: int = 0
        self._summaries: Dict[str, GatewaySummary] = {}

    def spawn_subcluster(
        self,
        species: str,
        base_params: Dict[str, float],
        cluster_id: Optional[str] = None,
        config: Optional[SwarmConfig] = None,
        initial_entropy: bytes = b"\x17\x42\x89\x3c\x5a\x71\x9e\x2b",
    ) -> str:
        if len(self._clusters) >= self.max_clusters:
            self.prune_converged()
        if len(self._clusters) >= self.max_clusters:
            raise RuntimeError("AutonomousSwarm max_clusters limit reached")
        self._spawn_seq += 1
        cid = cluster_id if cluster_id else f"{species}_{self._spawn_seq}"
        if cid in self._clusters:
            raise ValueError(f"Duplicate cluster_id: {cid}")
        self._clusters[cid] = SubCluster(
            cluster_id=cid,
            species=species,
            base_params=base_params,
            config=config,
            initial_entropy=initial_entropy,
        )
        return cid

    def clone_subcluster(self, source_id: str, new_cluster_id: Optional[str] = None) -> str:
        src = self._clusters.get(source_id)
        if src is None or src.state == ClusterState.RELEASED:
            raise KeyError(f"Active subcluster not found: {source_id}")
        salt = bytes([(self._spawn_seq + i * 31) & 0xFF for i in range(8)])
        cid = self.spawn_subcluster(
            species=src.species,
            base_params=src.core.champion.params,
            cluster_id=new_cluster_id,
            config=src.core.config,
            initial_entropy=salt,
        )
        for pulse in self.gene_pool.fetch(src.species, limit=2):
            self._clusters[cid].core.ingest_consensus_pulse(pulse)
        return cid

    def step_cluster(
        self,
        cluster_id: str,
        channels: Sequence[float],
        eval_fn: Callable[[Dict[str, float], float], Tuple[float, float, bool]],
        auto_bud: bool = True,
    ) -> GatewaySummary:
        sc = self._clusters.get(cluster_id)
        if sc is None:
            raise KeyError(f"Unknown cluster_id: {cluster_id}")
        summary = sc.step(channels, eval_fn, self.gene_pool)
        self._summaries[cluster_id] = summary
        if auto_bud and summary.drift_score >= self.drift_bud_threshold:
            same_species = [c for c in self._clusters.values() if c.species == sc.species]
            if len(same_species) < 3 and len(self._clusters) < self.max_clusters:
                self.clone_subcluster(cluster_id)
        return summary

    def release_subcluster(self, cluster_id: str) -> bool:
        sc = self._clusters.pop(cluster_id, None)
        self._summaries.pop(cluster_id, None)
        if sc is None:
            return False
        sc.release()
        return True

    def prune_converged(self) -> List[str]:
        to_release = [
            cid for cid, sc in self._clusters.items() if sc.state == ClusterState.CONVERGED
        ]
        for cid in to_release:
            self.release_subcluster(cid)
        return to_release

    def gateway_summaries(self) -> List[GatewaySummary]:
        """Return compact cross-cluster summaries without leaking internal EvoCore objects."""
        return list(self._summaries.values())

    def active_cluster_ids(self) -> List[str]:
        return list(self._clusters.keys())

    def shutdown_zero_trace(self) -> None:
        for cid in list(self._clusters.keys()):
            self.release_subcluster(cid)
        self.gene_pool.clear()
        self._summaries.clear()


@dataclass(frozen=True)
class MaskPlan:
    mode: str
    masks: Tuple[Tuple[int, ...], ...]
    degraded: bool


class SubspaceMaskPlanner:
    """Deterministic subspace mask planner (low-N, leave-one-out, and LCG 70% bagging)."""

    def __init__(self, max_clones: int = 16, bag_ratio: float = 0.70, seed: int = 0x5EED21) -> None:
        if max_clones < 4:
            raise ValueError("max_clones must be >= 4")
        if not (0.5 <= bag_ratio < 1.0):
            raise ValueError("bag_ratio must be in [0.5, 1.0)")
        self.max_clones = int(max_clones)
        self.bag_ratio = float(bag_ratio)
        self.seed = int(seed) & 0xFFFFFFFF

    def plan(self, n_channels: int) -> MaskPlan:
        n = int(n_channels)
        if n <= 0:
            return MaskPlan(mode="NO_DATA", masks=(), degraded=True)
        if n < 4:
            return MaskPlan(mode="DEGRADED_LOW_N", masks=(tuple(range(n)),), degraded=True)
        if n <= 12:
            masks = tuple(tuple(i for i in range(n) if i != skip) for skip in range(n))
            return MaskPlan(mode="LEAVE_ONE_OUT", masks=masks, degraded=False)

        subset_size = max(4, min(n - 1, int(round(n * self.bag_ratio))))
        state = (self.seed ^ (n * 2654435761)) & 0xFFFFFFFF
        masks_list: List[Tuple[int, ...]] = []
        seen = set()
        attempts = 0
        while len(masks_list) < self.max_clones and attempts < self.max_clones * 8:
            attempts += 1
            pool = list(range(n))
            for idx in range(n - 1, 0, -1):
                state = (1664525 * state + 1013904223) & 0xFFFFFFFF
                j = state % (idx + 1)
                pool[idx], pool[j] = pool[j], pool[idx]
            chosen = tuple(sorted(pool[:subset_size]))
            if chosen not in seen:
                seen.add(chosen)
                masks_list.append(chosen)
        return MaskPlan(mode="BAGGING_70", masks=tuple(masks_list), degraded=False)


@dataclass(frozen=True)
class EnsembleResult:
    consensus_value: float
    mad_sigma: float
    mode: str
    poisoned_channel: Optional[int]
    degraded: bool
    status: str
    clone_count: int
    min_clone_trust: float


class CloneEnsemble:
    """Subspace observer clone ensemble with Median/MAD aggregation and trust tracking."""

    MAD_SCALE = 1.4826

    def __init__(self, z_threshold: float = 3.0, max_clones: int = 16, bag_ratio: float = 0.70) -> None:
        if z_threshold <= 0.0:
            raise ValueError("z_threshold must be positive")
        self.z_threshold = float(z_threshold)
        self.planner = SubspaceMaskPlanner(max_clones=max_clones, bag_ratio=bag_ratio)
        self.trust: Dict[int, float] = {}

    @staticmethod
    def _median(values: Sequence[float]) -> float:
        ordered = sorted(values)
        n = len(ordered)
        mid = n // 2
        if n % 2 == 1:
            return float(ordered[mid])
        return 0.5 * (float(ordered[mid - 1]) + float(ordered[mid]))

    def evaluate(self, channels: Sequence[float]) -> EnsembleResult:
        clean = [float(x) for x in channels if math.isfinite(float(x))]
        n = len(clean)
        plan = self.planner.plan(n)
        if plan.mode == "NO_DATA":
            return EnsembleResult(0.0, 0.0, "NO_DATA", None, True, "NO_DATA", 0, 0.0)
        if plan.mode == "DEGRADED_LOW_N":
            med = self._median(clean)
            return EnsembleResult(round(med, 6), 0.0, plan.mode, None, True, "DEGRADED_LOW_N", 1, 1.0)

        clone_estimates: List[float] = []
        for mask in plan.masks:
            subset = [clean[i] for i in mask]
            clone_estimates.append(sum(subset) / len(subset))

        raw_median = self._median(clean)
        raw_mad = self.MAD_SCALE * self._median([abs(x - raw_median) for x in clean])
        ensemble_med = self._median(clone_estimates)
        mad_sigma = self.MAD_SCALE * self._median([abs(est - ensemble_med) for est in clone_estimates])

        residuals = [abs(est - raw_median) for est in clone_estimates]
        clean_clones: List[int] = []
        outlier_clones: List[int] = []
        thresh = max(self.z_threshold * max(raw_mad, mad_sigma) / math.sqrt(len(plan.masks[0])), 1e-6)
        for idx, res in enumerate(residuals):
            cur_trust = self.trust.get(idx, 1.0)
            if res > thresh:
                outlier_clones.append(idx)
                self.trust[idx] = round(max(0.1, cur_trust * 0.7), 6)
            else:
                clean_clones.append(idx)
                self.trust[idx] = round(min(1.0, cur_trust + 0.05), 6)

        poisoned: Optional[int] = None
        if outlier_clones and clean_clones:
            min_res = min(residuals[i] for i in clean_clones)
            best_clones = [i for i in clean_clones if residuals[i] <= min_res + 1e-6]
            omission_scores: Dict[int, int] = {ch: 0 for ch in range(n)}
            for c_idx in best_clones:
                present = set(plan.masks[c_idx])
                for ch in range(n):
                    if ch not in present:
                        omission_scores[ch] += 10
            for c_idx in outlier_clones:
                for ch in plan.masks[c_idx]:
                    omission_scores[ch] += 1
            best_ch = max(omission_scores.keys(), key=lambda ch: omission_scores[ch])
            if omission_scores[best_ch] > 0:
                poisoned = best_ch

        consensus = (
            self._median([clone_estimates[i] for i in clean_clones])
            if clean_clones
            else ensemble_med
        )
        status = "POISON_ISOLATED" if poisoned is not None else "NOMINAL"
        min_trust = min((self.trust.get(i, 1.0) for i in range(len(plan.masks))), default=1.0)
        return EnsembleResult(
            consensus_value=round(consensus, 6),
            mad_sigma=round(mad_sigma, 6),
            mode=plan.mode,
            poisoned_channel=poisoned,
            degraded=(poisoned is not None),
            status=status,
            clone_count=len(plan.masks),
            min_clone_trust=min_trust,
        )
