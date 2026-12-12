"""swarm_bridge.py - Vector-Byte SwarmBridge Facade for ZeroForge v6.6.0."""

from typing import Any, Dict, List, Optional, Sequence, Tuple
from cluster_substrate import ClusterSubstrate
from vector_translator import VectorTranslator

class SwarmBridge:
    """Thin facade over resident VectorCore ClusterSubstrate & flat VectorTranslator."""

    def __init__(self, max_clusters: int = 8, drift_bud_threshold: float = 3.5) -> None:
        self.substrate = ClusterSubstrate(max_nodes=max_clusters, drift_bud_threshold=drift_bud_threshold)
        self._translators: Dict[str, VectorTranslator] = {}
        self._species_ids: Dict[str, int] = {}
        self._signals: List[Dict[str, Any]] = []

    def register_codec(self, species: str, specs: Sequence[Any]) -> None:
        axes = []
        names = []
        for s in specs:
            lo = float(getattr(s, "min_val", 0.0))
            hi = float(getattr(s, "max_val", 1.0))
            is_int = 1 if bool(getattr(s, "integer", False)) else 0
            axes.append((lo, hi, 1.0 if is_int else 0.0, is_int))
            names.append(str(getattr(s, "name", f"x{len(names)}")))
        tr = VectorTranslator.from_axes(axes)
        tr.bind_names(names)
        self._translators[species] = tr
        self._species_ids[species] = abs(hash(species)) & 0x7FFFFFFF

    def lease(self, species: str, base_params: Dict[str, float], owner: str = "", cluster_id: Optional[str] = None) -> int:
        tr = self._translators[species]
        sp_id = self._species_ids[species]
        init_vec = tr.pack_named(base_params)
        return self.substrate.spawn_node(sp_id, tr.dims, initial_anchor=init_vec)

    def emit_signal(self, name: str, payload: Dict[str, Any], source: str = "") -> None:
        self._signals.append({"name": name, "payload": dict(payload), "source": source})

    def drain_signals(self) -> List[Dict[str, Any]]:
        out = list(self._signals)
        self._signals.clear()
        return out

    def close(self) -> None:
        self.substrate.melt_expired(force_one=False)
