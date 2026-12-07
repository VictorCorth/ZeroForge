# -*- coding: utf-8 -*-
"""nonblocking_drain_gate.py — барьер готовности и упреждающий сброс."""

import asyncio


class DrainGate:
    """Неблокирующий барьер готовности канала на базе asyncio.Event."""

    def __init__(self):
        self.ready = asyncio.Event()
        self.closed = False

    def mark_ready(self):
        self.ready.set()

    def mark_closed(self):
        self.closed = True
        self.ready.clear()

    async def wait_ready(self, timeout=None):
        try:
            await asyncio.wait_for(self.ready.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        return not self.closed

    def pre_rebind_reset(self):
        self.ready.clear()
        return True

    async def drain(self, queue, deadline=None):
        drained = 0
        while not queue.empty():
            try:
                queue.get_nowait()
                drained += 1
            except asyncio.QueueEmpty:
                break
        return drained