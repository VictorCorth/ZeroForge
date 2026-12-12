"""universal_translator.py - Binary VC05 Boundary, Vault & Immune Peer Gateway (SwarmCluster v3.2.0-Vector)."""

from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple
from cluster_substrate import ClusterSubstrate
from vc05_codec import FLAG_ACHIEVEMENT, Vc05ProtocolError, decode_frame, encode_vector_frame
from vector_translator import VectorTranslator

class BinaryExperienceVault:
    """Stores and restores compact binary VC05 achievement frames with Zero-Trace mode."""

    def __init__(self, vault_path: Optional[Path] = None, zero_trace: bool = False) -> None:
        self.vault_path = Path(vault_path) if vault_path is not None else None
        self.zero_trace = bool(zero_trace)
        self._frames_by_species: Dict[int, bytes] = {}

    def capture_pulses(self, substrate: ClusterSubstrate, expected_dims: int, auth_key: Optional[bytes] = None) -> int:
        pulses = substrate.drain_pulses()
        if not pulses:
            return 0
        for raw in pulses:
            if len(raw) < 10:
                continue
            sp_id = int.from_bytes(raw[5:9], "big")
            try:
                _, _, _, score, _, _ = decode_frame(raw, expected_species_id=sp_id, expected_dims=expected_dims, auth_key=auth_key)
            except Vc05ProtocolError:
                continue
            prev = self._frames_by_species.get(sp_id)
            prev_score = -1e9
            if prev is not None:
                try:
                    _, _, _, prev_score, _, _ = decode_frame(prev, expected_species_id=sp_id, expected_dims=expected_dims, auth_key=auth_key)
                except Vc05ProtocolError:
                    prev_score = -1e9
            if score >= prev_score:
                self._frames_by_species[sp_id] = raw
                if not self.zero_trace and self.vault_path is not None:
                    self.vault_path.parent.mkdir(parents=True, exist_ok=True)
                    self.vault_path.write_bytes(raw)
        return len(pulses)

    def warmup_node(self, substrate: ClusterSubstrate, species_id: int, dims: int, ttl_ticks: int = 64, auth_key: Optional[bytes] = None) -> Optional[int]:
        sp = int(species_id) & 0xFFFFFFFF
        raw = self._frames_by_species.get(sp)
        if raw is None and not self.zero_trace and self.vault_path is not None and self.vault_path.is_file():
            raw = self.vault_path.read_bytes()
        if raw is None:
            return None
        try:
            _, _, _, score, anchor, _ = decode_frame(raw, expected_species_id=sp, expected_dims=dims, auth_key=auth_key)
        except Vc05ProtocolError:
            return None
        nid = substrate.spawn_node(sp, dims, initial_anchor=anchor, ttl_ticks=ttl_ticks)
        node = substrate.get_node(nid)
        node.best_reward = score
        node.pareto_floor = score
        return nid

class SwarmGateway:
    """Single boundary between applied programs, VectorTranslator, RAM ClusterSubstrate, and VC05 peer sharing."""

    def __init__(self, substrate: Optional[ClusterSubstrate] = None, vault: Optional[BinaryExperienceVault] = None, share_experience: bool = False, auth_key: Optional[bytes] = None) -> None:
        self.substrate = substrate if substrate is not None else ClusterSubstrate()
        self.vault = vault if vault is not None else BinaryExperienceVault(zero_trace=True)
        self.share_experience = bool(share_experience)
        self.auth_key: Optional[bytes] = auth_key
        self._translators: Dict[int, VectorTranslator] = {}
        self.last_exchange_status: str = "LOCAL_ONLY"

    def register_translator(self, species_id: int, translator: VectorTranslator) -> None:
        self._translators[int(species_id) & 0xFFFFFFFF] = translator

    def export_node_pulse(self, node_id: int) -> bytes:
        node = self.substrate.get_node(node_id)
        return encode_vector_frame(FLAG_ACHIEVEMENT, node.species_id, node.dims, node.core.generation, max(0.001, node.best_reward), node.core.anchor, auth_key=self.auth_key)

    def ingest_peer_pulse(self, raw_frame: bytes, target_node_id: int) -> Tuple[bool, str]:
        if not self.share_experience:
            self.last_exchange_status = "BLOCKED_SHARE_DISABLED"
            return False, self.last_exchange_status
        try:
            admitted, reason = self.substrate.screen_probation_frame(raw_frame, target_node_id, auth_key=self.auth_key)
        except Vc05ProtocolError as exc:
            self.last_exchange_status = f"REJECTED_VC05_{exc}"
            return False, self.last_exchange_status
        self.last_exchange_status = reason
        if not admitted:
            return False, reason
        node = self.substrate.get_node(target_node_id)
        _, _, _, _, peer_vec, _ = decode_frame(raw_frame, expected_species_id=node.species_id, expected_dims=node.dims, auth_key=self.auth_key)
        node.core.anchor = [round(0.80 * node.core.anchor[i] + 0.20 * peer_vec[i], 6) for i in range(node.dims)]
        return True, reason

    def attach_ui_toggle(self, parent_frame: Any) -> Any:
        import tkinter as tk
        var = tk.BooleanVar(value=self.share_experience)
        status_var = tk.StringVar(value=f"VC05 Share: {'ON' if self.share_experience else 'OFF'} [{self.last_exchange_status}]")
        def _on_toggle() -> None:
            self.share_experience = bool(var.get())
            self.last_exchange_status = "READY_PROBATION" if self.share_experience else "LOCAL_ONLY"
            status_var.set(f"VC05 Share: {'ON' if self.share_experience else 'OFF'} [{self.last_exchange_status}]")
        chk = tk.Checkbutton(parent_frame, text="Бинарный обмен опытом VC05 (RAIM-карантин)", variable=var, command=_on_toggle)
        lbl = tk.Label(parent_frame, textvariable=status_var)
        chk.pack(anchor="w")
        lbl.pack(anchor="w")
        return {"checkbutton": chk, "status_label": lbl, "var": var, "status_var": status_var}
