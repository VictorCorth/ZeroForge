# -*- coding: utf-8 -*-
"""ring_replay_buffer.py — кольцевой буфер с порядковыми номерами и replay."""

from collections import deque


class RingReplayBuffer:
    """Хранит последние N сообщений с порядковыми номерами и повторяет неподтверждённые."""

    def __init__(self, capacity=64):
        self.capacity = capacity
        self.buf = deque(maxlen=capacity)
        self.next_seq = 0
        self.acked_seq = -1

    def append(self, payload):
        seq = self.next_seq
        self.next_seq += 1
        self.buf.append((seq, payload))
        return seq

    def ack(self, seq):
        if seq > self.acked_seq:
            self.acked_seq = seq
        while self.buf and self.buf[0][0] <= self.acked_seq:
            self.buf.popleft()

    def pending_replay(self):
        return [(seq, p) for seq, p in self.buf if seq > self.acked_seq]

    def on_reconnect(self, send):
        pending = self.pending_replay()
        for seq, payload in pending:
            send(seq, payload)
        return len(pending)