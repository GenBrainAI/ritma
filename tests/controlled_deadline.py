"""Test-only request clock: expiry follows observed progress, never host speed."""
WATCHDOG = 10


class ControlledDeadline:
    def __init__(self):
        self.value = 0.0
        self.timers = []

    def monotonic(self):
        return self.value

    def timer(self, seconds, callback):
        class Timer:
            def __init__(self):
                self.seconds = seconds
                self.callback = callback
                self.started = False
                self.cancelled = False
            def start(self):
                self.started = True
            def cancel(self):
                self.cancelled = True
        timer = Timer()
        self.timers.append(timer)
        return timer

    def expire(self):
        assert len(self.timers) == 1, 'request must have one absolute timer'
        timer = self.timers[0]
        assert timer.started and not timer.cancelled, 'request timer was not active'
        self.value = timer.seconds
        timer.callback()
