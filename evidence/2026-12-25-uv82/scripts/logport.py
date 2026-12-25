"""A serial port wrapper that logs every byte and when unread bytes arrive."""
import time
SLOW = False      # True: watch the input for 0.3 s before each write, except inside the identification magic
LOG = None
T0 = time.monotonic()
MAGIC_LEN = 7

def note(text):
    line = f"{time.monotonic() - T0:10.4f} {text}"
    LOG.write(line + "\n"); LOG.flush()

class LoggedPort:
    def __init__(self, inner):
        object.__setattr__(self, "_p", inner); object.__setattr__(self, "_n", 0)
        note(f"OPEN slow={SLOW}")
    def __getattr__(self, k): return getattr(self._p, k)
    def __setattr__(self, k, v): setattr(self._p, k, v)
    def watch(self, seconds, why):
        """Poll in_waiting without reading; log each change with its time."""
        start = time.monotonic(); last = self._p.in_waiting
        note(f"  WATCH {why}: in_waiting={last}")
        while time.monotonic() - start < seconds:
            now = self._p.in_waiting
            if now != last:
                note(f"  ARRIVED in_waiting {last}->{now} ({(time.monotonic() - start) * 1000:.0f} ms into the watch)"); last = now
            time.sleep(0.002)
        note(f"  WATCH END in_waiting={last}")
        return last
    def write(self, data):
        magic = self._n < MAGIC_LEN
        object.__setattr__(self, "_n", self._n + len(data))
        if SLOW and not magic: self.watch(0.3, "before write")
        else: note(f"  in_waiting={self._p.in_waiting}")
        r = self._p.write(data); note(f"TX {bytes(data).hex(' ')}"); return r
    def read(self, n=1):
        s = time.monotonic(); d = self._p.read(n)
        note(f"RX {bytes(d).hex(' ') or '(nothing)'}  [asked {n}, took {(time.monotonic() - s) * 1000:.0f} ms]"); return d
    def close(self):
        self.watch(0.3, "before close") if SLOW else note(f"  in_waiting={self._p.in_waiting}")
        self._p.close(); note("CLOSE")
