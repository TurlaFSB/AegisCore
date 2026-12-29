"""The sender must read both clocks together, however long a send takes. Loopback only.

    python3 -m unittest discover -s tests -p test_probe.py -v
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

PROBE = Path(__file__).resolve().parent.parent / "lab" / "net" / "probe.py"
SLOW_SEND = """
import runpy, socket, sys, time
class Slow(socket.socket):
    def sendto(self, *args):
        sent = super().sendto(*args)
        time.sleep(0.6)
        return sent
socket.socket = Slow
runpy.run_path(sys.argv[1])["send"]("127.0.0.1", "test", "phone", "lo", 2)
"""


class Sender(unittest.TestCase):
    def test_a_slow_send_does_not_move_the_recorded_clock(self):
        out = subprocess.run([sys.executable, "-I", "-c", SLOW_SEND, str(PROBE)],
                             capture_output=True, text=True, timeout=30, check=True).stdout
        offsets = [r["wall"] - r["mono"] for r in map(json.loads, out.splitlines()) if r["event"] == "tx"]
        self.assertEqual(len(offsets), 2)
        start = json.loads(out.splitlines()[0])
        for offset in offsets:
            self.assertLess(abs(offset - (start["wall"] - start["mono"])), 0.1)


if __name__ == "__main__":
    unittest.main()
