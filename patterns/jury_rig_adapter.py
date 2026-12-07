# -*- coding: utf-8 -*-
"""jury_rig_adapter.py — кварианский адаптер-переходник для форматов потоков."""


class JuryRigAdapter:
    """Стыкует несовместимые форматы потоков (legacy <-> новый), не трогая legacy-код."""

    def __init__(self, legacy_source, legacy_sink):
        self.legacy_source = legacy_source
        self.legacy_sink = legacy_sink

    def _decode(self, raw):
        if isinstance(raw, bytes):
            return raw.decode("utf-8", "replace")
        return raw

    def _encode(self, frame):
        if isinstance(frame, str):
            return frame.encode("utf-8")
        return frame

    def read(self):
        for raw in self.legacy_source:
            yield self._decode(raw)

    def write(self, frame):
        self.legacy_sink(self._encode(frame))

    def pump(self, target_write):
        for frame in self.read():
            target_write(frame)