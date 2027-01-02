"""The detector stream and its report, on synthetic records and on loopback."""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lab" / "net"))
import detector  # noqa: E402
import probe  # noqa: E402


def records(missing=(), start=100.0, slots=100, lag=0.01):
    rows = []
    for i in range(slots):
        t = start + i * 0.1
        rows.append(dict(event="tx", token=f"d {i}", seq=i, planned=t, mono=t, done=t + 0.001, status="sent"))
        if i not in missing:
            rows.append(dict(event="rx", token=f"d {i}", mono=t + lag, peer="10.100.5.10", peer_port=9000))
    rows.append(dict(event="end", mono=start + slots * 0.1 + 2, stall=0.1, errors=0))
    return rows


PHONE = [dict(event="tx", planned=99.95)]


class Report(unittest.TestCase):
    def test_one_and_three_echoes(self):
        # Down from slot 10; slot 30 answers alone, then everything from slot 35.
        missing = set(range(10, 30)) | set(range(31, 35))
        found = detector.summarize(records(missing), PHONE, 100.95, 101.15)
        self.assertEqual((found["one_echo_s"], found["three_echo_s"]), (2.06, 2.76))
        self.assertEqual((found["offset_ms"], found["complete"], found["not_sent"]), (50.0, True, 0))

    def test_probes_sent_before_the_return_do_not_count(self):
        found = detector.summarize(records(), PHONE, 101.0, 105.02)
        self.assertEqual(found["one_echo_s"], 4.11)  # slot 51, sent at 105.1

    def test_late_or_foreign_replies_do_not_count(self):
        rows = records(lag=1.2)
        self.assertIsNone(detector.summarize(rows, PHONE, 100.0, 100.0)["one_echo_s"])
        rows = [dict(r, peer="10.100.5.9") if r["event"] == "rx" else r for r in records()]
        self.assertIsNone(detector.summarize(rows, PHONE, 100.0, 100.0)["one_echo_s"])

    def test_a_cut_stream_says_so(self):
        found = detector.summarize(records()[:-1], PHONE, 100.0, 100.0)
        self.assertEqual((found["complete"], found["socket_errors"]), (False, None))


class Grid(unittest.TestCase):
    def test_start_lies_on_the_offset_grid(self):
        for phone_start, soonest in ((50.0, 50.9), (50.0, 51.25), (7.123456, 9.0)):
            start = probe.aligned(soonest, phone_start)
            self.assertTrue(soonest - 1e-9 <= start < soonest + 0.1)
            steps = (start - (phone_start + 0.25)) / 0.1
            self.assertAlmostEqual(steps, round(steps), places=6)


class Endpoint(unittest.TestCase):
    def test_detector_probes_are_echoed_but_not_logged(self):
        class Done(Exception):
            pass

        sock = mock.Mock()
        peer = ("10.45.0.2", 41000)
        sock.recvfrom.side_effect = [(b"detect r detector 0", peer), (b"aegis r phone 0", peer),
                                     (b"other", peer), Done]
        out = io.StringIO()
        with mock.patch.object(probe.socket, "socket", return_value=sock), contextlib.redirect_stdout(out):
            with self.assertRaises(Done):
                probe.endpoint()
        self.assertEqual([c.args[0] for c in sock.sendto.call_args_list], [b"detect r detector 0", b"aegis r phone 0"])
        self.assertNotIn("detect", out.getvalue())


if __name__ == "__main__":
    unittest.main()
