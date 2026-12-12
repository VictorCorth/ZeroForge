"""vector_translator.py - Full-Precision Flat Numeric Projector & BinaryExperienceVault (v5.1.0)."""

import math
from pathlib import Path
from typing import Dict, Optional, Sequence, Tuple, Union
from vc05_codec import MAX_DIMS
from vector_core import VectorCore

class VectorTranslator:
    """Zero-dict hot-path linear projector over flat D-dimensional tuples (1 <= D <= 16)."""

    def __init__(
        self,
        offsets: Tuple[float, ...],
        scales: Tuple[float, ...],
        steps: Tuple[float, ...],
        int_mask: Tuple[int, ...],
    ) -> None:
        dims = len(offsets)
        if dims < 1 or dims > MAX_DIMS or len(scales) != dims or len(steps) != dims or len(int_mask) != dims:
            raise ValueError(f"All projection tables must share dimension D in 1..{MAX_DIMS}")
        if any(float(s) <= 0.0 for s in scales):
            raise ValueError("All scales must be strictly > 0.0")
        if any(float(st) < 0.0 for st in steps):
            raise ValueError("All steps must be >= 0.0")
        self.dims: int = dims
        self.offsets: Tuple[float, ...] = tuple(float(x) for x in offsets)
        self.scales: Tuple[float, ...] = tuple(float(x) for x in scales)
        self.steps: Tuple[float, ...] = tuple(float(x) for x in steps)
        self.int_mask: Tuple[int, ...] = tuple(1 if int(x) else 0 for x in int_mask)
        self._names: Optional[Tuple[str, ...]] = None

    @classmethod
    def from_axes(cls, axes: Sequence[Tuple[float, float, float, int]]) -> "VectorTranslator":
        if not axes or len(axes) > MAX_DIMS:
            raise ValueError(f"axes count must be in 1..{MAX_DIMS}")
        offsets = tuple(float(a[0]) for a in axes)
        scales = tuple(float(a[1]) - float(a[0]) for a in axes)
        steps = tuple(float(a[2]) for a in axes)
        int_mask = tuple(int(a[3]) for a in axes)
        return cls(offsets=offsets, scales=scales, steps=steps, int_mask=int_mask)

    def encode_vec(self, raw_vec: Sequence[float]) -> Tuple[float, ...]:
        if len(raw_vec) != self.dims:
            raise ValueError(f"Expected raw_vec of dims={self.dims}, got {len(raw_vec)}")
        out = []
        for i in range(self.dims):
            raw_v = float(raw_vec[i])
            if not math.isfinite(raw_v):
                raise ValueError(f"Non-finite input on axis {i}: {raw_v}")
            u = (raw_v - self.offsets[i]) / self.scales[i]
            u = 0.0 if u < 0.0 else (1.0 if u > 1.0 else u)
            st = self.steps[i]
            if st > 0.0:
                snapped = round((u * self.scales[i]) / st) * st
                u = snapped / self.scales[i]
                u = 0.0 if u < 0.0 else (1.0 if u > 1.0 else u)
            out.append(u)
        return tuple(out)

    def decode_vec(self, norm_vec: Sequence[float]) -> Tuple[Union[int, float], ...]:
        if len(norm_vec) != self.dims:
            raise ValueError(f"Expected norm_vec of dims={self.dims}, got {len(norm_vec)}")
        out: list[Union[int, float]] = []
        for i in range(self.dims):
            u = float(norm_vec[i])
            if not math.isfinite(u):
                raise ValueError(f"Non-finite normalized value on axis {i}: {u}")
            u = 0.0 if u < 0.0 else (1.0 if u > 1.0 else u)
            val = self.offsets[i] + u * self.scales[i]
            st = self.steps[i]
            if st > 0.0:
                val = self.offsets[i] + round((val - self.offsets[i]) / st) * st
                hi = self.offsets[i] + self.scales[i]
                val = self.offsets[i] if val < self.offsets[i] else (hi if val > hi else val)
            if self.int_mask[i]:
                out.append(int(round(val)))
            else:
                out.append(val)
        return tuple(out)

    def bind_names(self, names: Sequence[str]) -> None:
        if len(names) != self.dims:
            raise ValueError("names length must match dims")
        self._names = tuple(str(n) for n in names)

    def pack_named(self, named_params: Dict[str, float]) -> Tuple[float, ...]:
        if self._names is None:
            raise RuntimeError("bind_names() must be called before pack_named()")
        return self.encode_vec(tuple(float(named_params[n]) for n in self._names))

    def unpack_named(self, norm_vec: Sequence[float]) -> Dict[str, Union[int, float]]:
        if self._names is None:
            raise RuntimeError("bind_names() must be called before unpack_named()")
        dec = self.decode_vec(norm_vec)
        return {self._names[i]: dec[i] for i in range(self.dims)}

class BinaryExperienceVault:
    """Stores and loads compact 39B/43B VC05 binary frames with optional HMAC auth_key."""

    def __init__(self, vault_path: Optional[Path] = None, zero_trace: bool = False) -> None:
        self.vault_path = Path(vault_path) if vault_path is not None else None
        self.zero_trace = bool(zero_trace)
        self._ram_frame: Optional[bytes] = None

    def save_raw_pulse(self, raw_pulse: bytes) -> bytes:
        frame = bytes(raw_pulse)
        self._ram_frame = frame
        if not self.zero_trace and self.vault_path is not None:
            self.vault_path.parent.mkdir(parents=True, exist_ok=True)
            self.vault_path.write_bytes(frame)
        return frame

    def load_into_core(self, core: VectorCore, expected_species_id: int, auth_key: Optional[bytes] = None) -> bool:
        frame = self._ram_frame
        if frame is None and not self.zero_trace and self.vault_path is not None and self.vault_path.is_file():
            frame = self.vault_path.read_bytes()
        if frame is None:
            return False
        return core.ingest_pulse(frame, expected_species_id=expected_species_id, auth_key=auth_key)
