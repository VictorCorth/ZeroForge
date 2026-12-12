"""cluster_substrate.py - Vector-Byte Resident RAM Swarm Substrate (SwarmCluster v3.2.0-Vector)."""

from dataclasses import dataclass, field
import math
from typing import Dict, List, Optional, Sequence, Tuple
from micro_op_vm import MicroOpVM
from swarm_engine import CloneEnsemble, CusumDetector, RaimAggregator
from vc05_codec import FLAG_ACHIEVEMENT, decode_frame, encode_vector_frame
from vector_core import VectorCore

@dataclass
class SubclusterNode:
    node_id: int
    species_id: int
    dims: int
    core: VectorCore
    created_tick: int
    last_active_tick: int
    ttl_ticks: int
    burst_cap: int
    burst_used: int = 0
    best_reward: float = -1e9
    pareto_floor: float = 0.0
    streak_wins: int = 0
    probation: bool = False
    parent_id: Optional[int] = None
    agg_bytecode: bytes = b""
    ensemble: CloneEnsemble = field(default_factory=lambda: CloneEnsemble(z_threshold=3.0))
    cusum: CusumDetector = field(default_factory=lambda: CusumDetector(slack_k=0.5, threshold_h=3.5))
    calib_buf: List[float] = field(default_factory=list)

class SynapseTable:
    def __init__(self, decay: float = 0.985, lr: float = 0.12) -> None:
        self.decay, self.lr = float(decay), float(lr)
        self._weights: Dict[Tuple[int, int], float] = {}

    def reinforce(self, src_id: int, dst_id: int, reward: float) -> float:
        if src_id == dst_id:
            return 0.0
        key = (int(src_id), int(dst_id))
        val = max(0.0, min(1.0, self._weights.get(key, 0.0) * self.decay + self.lr * max(-0.5, min(1.0, float(reward)))))
        if val <= 1e-6:
            self._weights.pop(key, None)
            return 0.0
        self._weights[key] = round(val, 6)
        return self._weights[key]

    def weight(self, src_id: int, dst_id: int) -> float:
        return self._weights.get((int(src_id), int(dst_id)), 0.0)

    def neighbors(self, node_id: int) -> List[Tuple[int, float]]:
        nid = int(node_id)
        return sorted([(d, w) for (s, d), w in self._weights.items() if s == nid and w > 0.0], key=lambda x: (-x[1], x[0]))

    def prune(self, node_id: int) -> None:
        nid = int(node_id)
        for k in [k for k in self._weights if nid in k]:
            self._weights.pop(k, None)

def _euclid_dist(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((float(a[i]) - float(b[i])) ** 2 for i in range(min(len(a), len(b)))))

class ClusterSubstrate:
    """Zero-I/O resident RAM vector swarm over VectorCore & MicroOpVM."""

    def __init__(self, max_nodes: int = 16, default_ttl: int = 64, default_burst: int = 16, drift_bud_threshold: float = 3.5, merge_radius: float = 0.08, pareto_delta: float = 0.015) -> None:
        self.max_nodes, self.default_ttl, self.default_burst = max(2, int(max_nodes)), max(2, int(default_ttl)), max(1, int(default_burst))
        self.drift_bud_threshold, self.merge_radius, self.pareto_delta = float(drift_bud_threshold), float(merge_radius), float(pareto_delta)
        self._nodes: Dict[int, SubclusterNode] = {}
        self._taboo_frames: List[bytes] = []
        self._pulse_queue: List[bytes] = []
        self.tick_count: int = 0
        self._next_id: int = 1
        self.synapses = SynapseTable()
        self.raim = RaimAggregator(z_threshold=3.0, min_channels=4)

    def active_ids(self) -> List[int]:
        return list(self._nodes.keys())

    def get_node(self, node_id: int) -> SubclusterNode:
        if int(node_id) not in self._nodes:
            raise KeyError(f"Unknown node_id: {node_id}")
        return self._nodes[int(node_id)]

    def spawn_node(self, species_id: int, dims: int, initial_anchor: Optional[Sequence[float]] = None, ttl_ticks: Optional[int] = None, burst_cap: Optional[int] = None, probation: bool = False, parent_id: Optional[int] = None, agg_bytecode: bytes = b"") -> int:
        if len(self._nodes) >= self.max_nodes:
            self.melt_expired(force_one=True)
        if len(self._nodes) >= self.max_nodes:
            raise RuntimeError("ClusterSubstrate capacity exhausted")
        nid = self._next_id
        self._next_id += 1
        core = VectorCore(dims=int(dims), seed=0x5EED00 + nid)
        if initial_anchor is not None:
            core.anchor = [max(0.0, min(1.0, float(v))) for v in initial_anchor[: int(dims)]]
        node = SubclusterNode(nid, int(species_id), int(dims), core, self.tick_count, self.tick_count, max(1, int(ttl_ticks if ttl_ticks is not None else self.default_ttl)), max(1, int(burst_cap if burst_cap is not None else self.default_burst)), probation=bool(probation), parent_id=parent_id, agg_bytecode=bytes(agg_bytecode))
        self._nodes[nid] = node
        if parent_id is not None and int(parent_id) in self._nodes:
            self.synapses.reinforce(int(parent_id), nid, 0.35)
            self.synapses.reinforce(nid, int(parent_id), 0.25)
        return nid

    def begin_tick(self) -> List[int]:
        self.tick_count += 1
        for n in self._nodes.values():
            n.burst_used = 0
        return self.melt_expired(force_one=False)

    def melt_expired(self, force_one: bool = False) -> List[int]:
        melted = [nid for nid, n in list(self._nodes.items()) if (self.tick_count - n.last_active_tick) >= n.ttl_ticks]
        for nid in melted:
            self._dissolve(nid)
        if force_one and not melted and self._nodes:
            victim = min(self._nodes.values(), key=lambda x: (not x.probation, x.best_reward, x.last_active_tick))
            self._dissolve(victim.node_id)
            melted.append(victim.node_id)
        return melted

    def _dissolve(self, node_id: int) -> None:
        node = self._nodes.pop(int(node_id), None)
        if node is not None:
            node.core.zero_trace()
            node.calib_buf.clear()
        self.synapses.prune(int(node_id))

    def ask_vec(self, node_id: int) -> Tuple[int, Tuple[float, ...]]:
        node = self.get_node(node_id)
        if node.burst_used >= node.burst_cap:
            raise RuntimeError(f"burst_cap exceeded for node {node_id}")
        node.burst_used += 1
        node.last_active_tick = self.tick_count
        arm_idx, vec = node.core.ask_vec()
        blended = list(vec)
        for nbr_id, w in self.synapses.neighbors(node.node_id)[:2]:
            nbr = self._nodes.get(nbr_id)
            if nbr is not None and not nbr.probation and nbr.dims == node.dims and nbr.best_reward > node.best_reward:
                alpha = min(0.25, w * 0.25)
                for i in range(node.dims):
                    blended[i] = round((1.0 - alpha) * blended[i] + alpha * nbr.core.anchor[i], 6)
        out_vec = tuple(blended)
        if node.agg_bytecode and node.dims <= 16:
            out_vec = MicroOpVM(dims=node.dims).execute(node.agg_bytecode, out_vec)
        return arm_idx, out_vec

    def tell_vec(self, node_id: int, arm_idx: int, vec: Tuple[float, ...], telemetry_channels: Sequence[float], objectives: Tuple[float, ...], scalar_reward: float, auto_bud: bool = True, auth_key: Optional[bytes] = None) -> Tuple[bool, Optional[int], bool]:
        node = self.get_node(node_id)
        node.last_active_tick = self.tick_count
        ens = node.ensemble.evaluate(telemetry_channels)
        clean_rew = max(0.0, float(scalar_reward)) * (max(0.25, ens.min_clone_trust) if (ens.poisoned_channel is not None and ens.min_clone_trust < 0.75) else 1.0)
        alarm, stat = False, 0.0
        if not node.cusum.calibrated:
            node.calib_buf.append(ens.consensus_value)
            if len(node.calib_buf) >= 5:
                node.cusum.calibrate(node.calib_buf)
        else:
            alarm, stat = node.cusum.update(ens.consensus_value)
        eff_rew = clean_rew if (not alarm or stat < self.drift_bud_threshold) else 0.0
        improved = node.core.tell_vec(arm_idx, vec, objectives, eff_rew)
        if eff_rew > 0.0:
            node.streak_wins += 1
            for nbr_id, _ in self.synapses.neighbors(node.node_id):
                self.synapses.reinforce(node.node_id, nbr_id, eff_rew * 0.2)
        else:
            node.streak_wins = 0
        emitted = False
        gain = eff_rew - node.pareto_floor
        if eff_rew > 0.0 and (gain >= self.pareto_delta or (node.streak_wins >= 3 and eff_rew > node.best_reward)):
            node.pareto_floor = max(node.pareto_floor, eff_rew)
            frame = encode_vector_frame(FLAG_ACHIEVEMENT, node.species_id, node.dims, node.core.generation, eff_rew, node.core.anchor, auth_key=auth_key)
            self._pulse_queue.append(frame)
            if len(self._pulse_queue) > 128:
                del self._pulse_queue[0]
            emitted = True
        if eff_rew > node.best_reward:
            node.best_reward = eff_rew
        bud_id = self.bud_node(node.node_id) if (auto_bud and alarm and stat >= self.drift_bud_threshold and len(self._nodes) < self.max_nodes) else None
        return improved, bud_id, emitted

    def bud_node(self, parent_id: int) -> int:
        p = self.get_node(parent_id)
        cid = self.spawn_node(p.species_id, p.dims, p.core.anchor, max(8, p.ttl_ticks // 2), p.burst_cap, p.probation, p.node_id, p.agg_bytecode)
        self._nodes[cid].pareto_floor = max(0.0, p.best_reward)
        p.cusum.reset()
        return cid

    def merge_converged(self, species_id: int) -> int:
        same = [n for n in self._nodes.values() if n.species_id == int(species_id) and not n.probation]
        merged = 0
        for i in range(len(same)):
            for j in range(i + 1, len(same)):
                a, b = same[i], same[j]
                if a.node_id not in self._nodes or b.node_id not in self._nodes or a.dims != b.dims:
                    continue
                if _euclid_dist(a.core.anchor, b.core.anchor) <= self.merge_radius:
                    win, lose = (a, b) if a.best_reward >= b.best_reward else (b, a)
                    win.core.anchor = [round(0.75 * win.core.anchor[k] + 0.25 * lose.core.anchor[k], 6) for k in range(win.dims)]
                    win.best_reward = max(a.best_reward, b.best_reward)
                    self._dissolve(lose.node_id)
                    merged += 1
        return merged

    def screen_probation_frame(self, raw_frame: bytes, target_node_id: int, auth_key: Optional[bytes] = None) -> Tuple[bool, str]:
        if raw_frame in self._taboo_frames:
            return False, "REJECTED_TABOO_FRAME"
        node = self.get_node(target_node_id)
        _, _, _, score, cand_vec, _ = decode_frame(raw_frame, expected_species_id=node.species_id, expected_dims=node.dims, auth_key=auth_key)
        if score <= 0.0 or score > 100.0:
            self._taboo_frames.append(raw_frame)
            return False, "REJECTED_SCORE_BOUNDS"
        peers = list(node.core.pareto_vecs) + [tuple(node.core.anchor)]
        for d in range(node.dims):
            axis_vals = sorted(float(p[d]) for p in peers)
            if len(axis_vals) >= 3:
                probe = axis_vals + [cand_vec[d]]
                if (len(probe) - 1) in self.raim.evaluate(probe).outlier_indices:
                    self._taboo_frames.append(raw_frame)
                    return False, f"REJECTED_RAIM_OUTLIER_AXIS_{d}"
            med = axis_vals[len(axis_vals) // 2]
            if abs(cand_vec[d] - med) > 0.35:
                self._taboo_frames.append(raw_frame)
                return False, f"REJECTED_RAIM_DEVIATION_AXIS_{d}"
        prob_id = self.spawn_node(node.species_id, node.dims, cand_vec, ttl_ticks=4, burst_cap=1, probation=True)
        self._dissolve(prob_id)
        return True, "ADMITTED_PROBATION_VERIFIED"

    def drain_pulses(self) -> List[bytes]:
        out = list(self._pulse_queue)
        self._pulse_queue.clear()
        return out
