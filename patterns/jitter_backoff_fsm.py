# -*- coding: utf-8 -*-
"""jitter_backoff_fsm.py — FSM переподключения с экспоненциальной задержкой."""

import random


class JitterBackoffFSM:
    """Состояния: CLOSED -> CONNECTING -> OPEN -> (сбой) -> BACKOFF."""

    CLOSED, CONNECTING, OPEN, BACKOFF = "CLOSED", "CONNECTING", "OPEN", "BACKOFF"

    def __init__(self, base_delay=0.5, max_delay=30.0, factor=2.0):
        self.state = self.CLOSED
        self.base = base_delay
        self.max = max_delay
        self.factor = factor
        self.attempt = 0

    def on_connect_start(self):
        self.state = self.CONNECTING

    def on_connect_ok(self):
        self.state = self.OPEN
        self.attempt = 0

    def on_failure(self):
        self.state = self.BACKOFF
        self.attempt += 1
        return self.current_delay()

    def current_delay(self):
        exp = min(self.base * (self.factor ** self.attempt), self.max)
        return random.uniform(exp * 0.5, exp)

    def on_backoff_expired(self):
        self.state = self.CLOSED

    def is_open(self):
        return self.state == self.OPEN