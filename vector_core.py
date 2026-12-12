"""vector_core.py - Flat Vector & Unified VC05 Binary Kernel (EvoCore v5.1.0-Vector)."""

import hashlib
import math
import struct
from typing import List, Optional, Tuple
from vc05_codec import FLAG_ACHIEVEMENT, FLAG_STATE, MAX_DIMS, Vc05ProtocolError, decode_frame, encode_vector_frame

__version__ = "5.1.1-vector"

class VectorCore:
    def __init__(self, dims: int, num_arms: int = 8, num_objectives: int = 2, taboo_cap: int = 64, trace_cap: int = 128, seed: int = 0x5EED51) -> None:
        if type(dims) is not int or dims < 1 or dims > MAX_DIMS:
            raise ValueError(f"dims must be int in 1..{MAX_DIMS}")
        if num_arms < 1 or num_objectives < 1:
            raise ValueError("num_arms and num_objectives must be >= 1")
        self.dims = dims
        self.num_arms = int(num_arms)
        self.num_objectives = int(num_objectives)
        self.taboo_cap = max(4, int(taboo_cap))
        self.trace_cap = max(8, int(trace_cap))
        self._state = (int(seed) & 0xFFFFFFFF) or 0xA5A5A5A5

        self.anchor: List[float] = [0.5] * self.dims
        self.pareto_vecs: List[Tuple[float, ...]] = []
        self.pareto_objs: List[Tuple[float, ...]] = []
        self.ucb_counts: List[int] = [0] * self.num_arms
        self.ucb_rewards: List[float] = [0.0] * self.num_arms
        self.taboo_ring: List[int] = []
        self.trace_ring: List[Tuple[int, int, int, float]] = []
        self.generation: int = 0
        self.best_score: float = -1e9
        self._seq: int = 0

    def _next_u32(self) -> int:
        x = self._state
        x ^= (x << 13) & 0xFFFFFFFF
        x ^= (x >> 17) & 0xFFFFFFFF
        x ^= (x << 5) & 0xFFFFFFFF
        self._state = x or 0x12345678
        return self._state

    def _rand_unit(self) -> float:
        return (self._next_u32() & 0xFFFFFF) / 16777216.0

    def _digest64(self, vec: Tuple[float, ...]) -> int:
        packed = struct.pack(f">{self.dims}H", *(int(round(max(0.0, min(1.0, v)) * 65535.0)) for v in vec))
        return int.from_bytes(hashlib.sha256(packed).digest()[:8], "big")

    def _log_event(self, op_code: int, state_code: int, metric: float) -> None:
        self._seq += 1
        if len(self.trace_ring) >= self.trace_cap:
            del self.trace_ring[0]
        self.trace_ring.append((self._seq, int(op_code), int(state_code), float(metric)))

    def _select_arm(self) -> int:
        for idx in range(self.num_arms):
            if self.ucb_counts[idx] == 0:
                return idx
        log_t = math.log(max(2, sum(self.ucb_counts)))
        best_arm, best_val = 0, -1e18
        for idx in range(self.num_arms):
            ucb = (self.ucb_rewards[idx] / self.ucb_counts[idx]) + math.sqrt(2.0 * log_t / self.ucb_counts[idx])
            if ucb > best_val:
                best_val, best_arm = ucb, idx
        return best_arm

    def ask_vec(self) -> Tuple[int, Tuple[float, ...]]:
        arm_idx = self._select_arm()
        scale = 0.02 + 0.36 * (arm_idx / max(1, self.num_arms - 1))
        base_src = self.pareto_vecs[self._next_u32() % len(self.pareto_vecs)] if (self.pareto_vecs and (arm_idx % 2 == 1)) else tuple(self.anchor)
        candidate = base_src
        for attempt in range(8):
            step_scale = scale * (1.0 + 0.25 * attempt)
            candidate = tuple(max(0.0, min(1.0, base_src[d] + (self._rand_unit() * 2.0 - 1.0) * step_scale)) for d in range(self.dims))
            if self._digest64(candidate) not in self.taboo_ring:
                break
        self._log_event(1, arm_idx, scale)
        return arm_idx, candidate

    def _update_pareto(self, vec: Tuple[float, ...], objs: Tuple[float, ...]) -> bool:
        for ex_o in self.pareto_objs:
            if all(ex_o[i] >= objs[i] for i in range(self.num_objectives)) and any(ex_o[i] > objs[i] for i in range(self.num_objectives)):
                return False
        keep_v, keep_o = [], []
        for idx, ex_o in enumerate(self.pareto_objs):
            if not (all(objs[i] >= ex_o[i] for i in range(self.num_objectives)) and any(objs[i] > ex_o[i] for i in range(self.num_objectives))):
                keep_v.append(self.pareto_vecs[idx])
                keep_o.append(ex_o)
        keep_v.append(vec); keep_o.append(objs)
        self.pareto_vecs, self.pareto_objs = keep_v[-32:], keep_o[-32:]
        return True

    def tell_vec(self, arm_idx: int, vec: Tuple[float, ...], objectives: Tuple[float, ...], scalar_reward: float) -> bool:
        if len(vec) != self.dims or len(objectives) != self.num_objectives:
            raise ValueError("Vector or objectives dimension mismatch")
        if arm_idx < 0 or arm_idx >= self.num_arms:
            raise IndexError("arm_idx out of range")
        self.generation += 1
        rew = float(scalar_reward)
        self.ucb_counts[arm_idx] += 1
        self.ucb_rewards[arm_idx] += max(0.0, min(1.0, rew))
        pareto_added = self._update_pareto(tuple(vec), tuple(objectives))
        improved = rew > self.best_score
        if improved:
            self.best_score = rew
            self.anchor = [max(0.0, min(1.0, float(v))) for v in vec]
            self._log_event(2, 1, rew)
        else:
            if len(self.taboo_ring) >= self.taboo_cap:
                del self.taboo_ring[0]
            self.taboo_ring.append(self._digest64(vec))
            self._log_event(2, 0, rew)
        return improved or pareto_added

    def pack_pulse(self, species_id: int, flags: int = FLAG_ACHIEVEMENT, auth_key: Optional[bytes] = None) -> bytes:
        return encode_vector_frame(flags, species_id, self.dims, self.generation, self.best_score, self.anchor, auth_key=auth_key)

    def ingest_pulse(self, raw: bytes, expected_species_id: int, auth_key: Optional[bytes] = None) -> bool:
        try:
            flags, gen, _, b_score, vec, _ = decode_frame(raw, expected_species_id=expected_species_id, expected_dims=self.dims, auth_key=auth_key)
        except Vc05ProtocolError:
            return False
        if flags not in (FLAG_STATE, FLAG_ACHIEVEMENT):
            return False
        self.anchor = [float(v) for v in vec]
        self.generation = max(self.generation, int(gen))
        if float(b_score) > self.best_score:
            self.best_score = float(b_score)
        self._log_event(3, 1, float(b_score))
        return True

    def export_trace(self) -> List[Tuple[int, int, int, float]]:
        return list(self.trace_ring)

    def zero_trace(self) -> None:
        self.anchor = [0.5] * self.dims
        self.pareto_vecs.clear(); self.pareto_objs.clear()
        self.ucb_counts = [0] * self.num_arms; self.ucb_rewards = [0.0] * self.num_arms
        self.taboo_ring.clear(); self.trace_ring.clear()
        self.generation = 0; self.best_score = -1e9; self._seq = 0
