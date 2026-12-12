"""vc05_codec.py - Binary Protocol VC05 v1.1.0 (PURE_AST == True, Zero-I/O, Optional HMAC)."""

import hashlib
import hmac
import math
import struct
from typing import Optional, Sequence, Tuple

__version__ = "1.1.1"
MAGIC = b"VC05"
MAX_DIMS = 16
FLAG_STATE = 0x01
FLAG_ACHIEVEMENT = 0x02
FLAG_BYTECODE = 0x04
VALID_FLAGS = (FLAG_STATE, FLAG_ACHIEVEMENT, FLAG_BYTECODE)

HEADER_FMT = ">4sBIIHf"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
CRC_SIZE = 4
HMAC_SIZE = 8

class Vc05ProtocolError(ValueError):
    """Raised on any invalid header, flag, species_id, bounds, CRC, or HMAC mismatch."""

def _compute_tag(payload: bytes, auth_key: Optional[bytes]) -> bytes:
    if auth_key is None:
        return hashlib.sha256(payload).digest()[:CRC_SIZE]
    if not isinstance(auth_key, (bytes, bytearray)) or not auth_key:
        raise Vc05ProtocolError("auth_key must be non-empty bytes when provided")
    return hmac.new(bytes(auth_key), payload, hashlib.sha256).digest()[:HMAC_SIZE]

def _validate_dims(dims: int) -> None:
    if type(dims) is not int or dims < 1 or dims > MAX_DIMS:
        raise Vc05ProtocolError(f"dims must be int in 1..{MAX_DIMS}, got {dims!r}")

def encode_vector_frame(
    flags: int,
    species_id: int,
    dims: int,
    generation: int,
    score: float,
    vector: Sequence[float],
    auth_key: Optional[bytes] = None,
) -> bytes:
    if flags not in (FLAG_STATE, FLAG_ACHIEVEMENT):
        raise Vc05ProtocolError(f"Invalid vector frame flags: {flags}")
    _validate_dims(dims)
    if len(vector) != dims:
        raise Vc05ProtocolError(f"Dimension mismatch: dims={dims}, len={len(vector)}")
    if not math.isfinite(float(score)):
        raise Vc05ProtocolError("Non-finite score")
    vals = []
    for v in vector:
        fv = float(v)
        if not math.isfinite(fv) or fv < 0.0 or fv > 1.0:
            raise Vc05ProtocolError(f"Vector element out of [0.0, 1.0]: {fv}")
        vals.append(fv)
    hdr = struct.pack(HEADER_FMT, MAGIC, int(flags), int(species_id) & 0xFFFFFFFF, int(generation) & 0xFFFFFFFF, dims, float(score))
    raw = hdr + struct.pack(f">{dims}f", *vals)
    return raw + _compute_tag(raw, auth_key)

def encode_bytecode_frame(
    species_id: int,
    dims: int,
    generation: int,
    score: float,
    bytecode: bytes,
    auth_key: Optional[bytes] = None,
) -> bytes:
    _validate_dims(dims)
    if not isinstance(bytecode, (bytes, bytearray)) or not bytecode or len(bytecode) > 128:
        raise Vc05ProtocolError("Invalid bytecode payload length (must be 1..128 bytes)")
    if not math.isfinite(float(score)):
        raise Vc05ProtocolError("Non-finite score")
    hdr = struct.pack(HEADER_FMT, MAGIC, FLAG_BYTECODE, int(species_id) & 0xFFFFFFFF, int(generation) & 0xFFFFFFFF, dims, float(score))
    raw = hdr + bytes(bytecode)
    return raw + _compute_tag(raw, auth_key)

def decode_frame(
    raw: bytes,
    expected_species_id: int,
    expected_dims: int,
    auth_key: Optional[bytes] = None,
) -> Tuple[int, int, int, float, Tuple[float, ...], bytes]:
    _validate_dims(expected_dims)
    tag_len = CRC_SIZE if auth_key is None else HMAC_SIZE
    if not isinstance(raw, (bytes, bytearray)) or len(raw) <= HEADER_SIZE + tag_len:
        raise Vc05ProtocolError("Frame too short or invalid buffer type")
    payload, tag = bytes(raw[:-tag_len]), bytes(raw[-tag_len:])
    if not hmac.compare_digest(_compute_tag(payload, auth_key), tag):
        raise Vc05ProtocolError("Integrity tag (SHA-256 CRC / HMAC) mismatch")
    magic, flags, sp_id, gen, dims, score = struct.unpack(HEADER_FMT, payload[:HEADER_SIZE])
    if magic != MAGIC or flags not in VALID_FLAGS:
        raise Vc05ProtocolError("Invalid magic or unsupported flags")
    if sp_id != (int(expected_species_id) & 0xFFFFFFFF) or dims != expected_dims:
        raise Vc05ProtocolError("Species or dims mismatch")
    if not math.isfinite(score):
        raise Vc05ProtocolError("Non-finite decoded score")
    body = payload[HEADER_SIZE:]
    if flags in (FLAG_STATE, FLAG_ACHIEVEMENT):
        if len(body) != dims * 4:
            raise Vc05ProtocolError(f"Body byte length {len(body)} != {dims * 4}")
        vec = tuple(float(x) for x in struct.unpack(f">{dims}f", body))
        if any((not math.isfinite(x)) or x < 0.0 or x > 1.0 for x in vec):
            raise Vc05ProtocolError("Decoded vector element out of [0.0, 1.0]")
        return flags, gen, dims, float(score), vec, b""
    if len(body) < 1 or len(body) > 128:
        raise Vc05ProtocolError("Bytecode payload exceeds 128 bytes")
    return flags, gen, dims, float(score), (), body
