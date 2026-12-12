"""micro_op_vm.py - Linear No-Jump Register Bytecode Micro-VM (PURE_AST == True, Zero-I/O)."""

import math
from typing import Optional, Sequence, Tuple
from vc05_codec import FLAG_BYTECODE, MAX_DIMS, Vc05ProtocolError, decode_frame, encode_bytecode_frame

OP_NOP = 0x00
OP_MOV = 0x01
OP_ADD = 0x02
OP_SUB = 0x03
OP_MUL = 0x04
OP_AVG = 0x05
OP_MIN = 0x06
OP_MAX = 0x07
OP_INV = 0x08
OP_SQR = 0x09
OP_SQRT = 0x0A
OP_MIX25 = 0x0B
OP_MIX50 = 0x0C
OP_CONST = 0x0D
MAX_OPCODE = 0x0D

def _clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)

class MicroOpVM:
    """Deterministic linear no-jump bytecode interpreter (NOP + 13 math opcodes) over [0.0, 1.0]^dims."""

    def __init__(self, dims: int, max_steps: int = 64) -> None:
        if type(dims) is not int or dims < 1 or dims > MAX_DIMS:
            raise ValueError(f"dims must be int in 1..{MAX_DIMS}")
        self.dims = dims
        self.max_steps = max(1, min(64, int(max_steps)))

    def validate_bytecode(self, bytecode: bytes) -> None:
        if not isinstance(bytecode, (bytes, bytearray)) or not bytecode or (len(bytecode) % 2) != 0:
            raise Vc05ProtocolError("Bytecode must be non-empty even-length bytes")
        if (len(bytecode) // 2) > self.max_steps:
            raise Vc05ProtocolError(f"Bytecode exceeds max_steps={self.max_steps}")
        for pc in range(0, len(bytecode), 2):
            op, arg = bytecode[pc], bytecode[pc + 1]
            if op > MAX_OPCODE:
                raise Vc05ProtocolError(f"Unknown opcode 0x{op:02x}")
            dst, src = (arg >> 4) & 0x0F, arg & 0x0F
            if dst >= self.dims:
                raise Vc05ProtocolError(f"Destination register {dst} >= dims={self.dims}")
            if op != OP_CONST and op != OP_NOP and src >= self.dims:
                raise Vc05ProtocolError(f"Source register {src} >= dims={self.dims}")

    def execute(self, bytecode: bytes, registers: Sequence[float]) -> Tuple[float, ...]:
        if len(registers) != self.dims:
            raise ValueError(f"Expected {self.dims} registers, got {len(registers)}")
        self.validate_bytecode(bytecode)
        regs = [_clamp01(float(v)) for v in registers]
        for pc in range(0, len(bytecode), 2):
            op, arg = bytecode[pc], bytecode[pc + 1]
            dst, src = (arg >> 4) & 0x0F, arg & 0x0F
            if op == OP_NOP:
                continue
            elif op == OP_MOV:
                regs[dst] = regs[src]
            elif op == OP_ADD:
                regs[dst] = _clamp01(regs[dst] + regs[src])
            elif op == OP_SUB:
                regs[dst] = _clamp01(regs[dst] - regs[src])
            elif op == OP_MUL:
                regs[dst] = _clamp01(regs[dst] * regs[src])
            elif op == OP_AVG:
                regs[dst] = _clamp01(0.5 * (regs[dst] + regs[src]))
            elif op == OP_MIN:
                regs[dst] = regs[dst] if regs[dst] < regs[src] else regs[src]
            elif op == OP_MAX:
                regs[dst] = regs[dst] if regs[dst] > regs[src] else regs[src]
            elif op == OP_INV:
                regs[dst] = _clamp01(1.0 - regs[src])
            elif op == OP_SQR:
                regs[dst] = _clamp01(regs[src] * regs[src])
            elif op == OP_SQRT:
                regs[dst] = _clamp01(math.sqrt(regs[src]))
            elif op == OP_MIX25:
                regs[dst] = _clamp01(0.75 * regs[dst] + 0.25 * regs[src])
            elif op == OP_MIX50:
                regs[dst] = _clamp01(0.5 * regs[dst] + 0.5 * regs[src])
            elif op == OP_CONST:
                regs[dst] = (arg & 0x0F) / 15.0
        return tuple(regs)

    def pack_program_frame(self, species_id: int, generation: int, score: float, bytecode: bytes, auth_key: Optional[bytes] = None) -> bytes:
        self.validate_bytecode(bytecode)
        return encode_bytecode_frame(species_id, self.dims, generation, score, bytecode, auth_key=auth_key)

    def unpack_program_frame(self, raw: bytes, expected_species_id: int, auth_key: Optional[bytes] = None) -> bytes:
        flags, _, dims, _, _, code = decode_frame(raw, expected_species_id=expected_species_id, expected_dims=self.dims, auth_key=auth_key)
        if flags != FLAG_BYTECODE:
            raise Vc05ProtocolError(f"Expected FLAG_BYTECODE (0x04), got 0x{flags:02x}")
        self.validate_bytecode(code)
        return code
