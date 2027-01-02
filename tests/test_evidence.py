"""A sealed run folder is admissible only while it is whole and unchanged. No Docker.

    python3 -m unittest discover -s tests -p test_evidence.py -v
"""
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lab" / "net"))
import evidence  # noqa: E402
import validate  # noqa: E402

RUN = "20270101T000000Z-1"


class Seal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name) / f"net-{RUN}"
        self.run_dir.mkdir()
        for name in evidence.REQUIRED:
            (self.run_dir / name).write_text("x\n")
        self.write("PASS", "0")

    def write(self, verdict, status, cleanup="ok", report=None):
        (self.run_dir / "summary.txt").write_text(
            f"verdict={verdict}\nevidence=ok\ncleanup={cleanup}\nexit={status}\n")
        (self.run_dir / "report.json").write_text(json.dumps({"run": RUN, "verdict": report or verdict}))

    def check(self, run=None):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            status = evidence.main(["verify", str(run or self.run_dir)])
        return status, out.getvalue()

    def test_a_sealed_run_is_admissible_until_touched(self):
        evidence.seal(self.run_dir)
        self.assertEqual(self.check()[0], 0)
        for change, message in (
                (lambda d: (d / "capture.ndjson").write_text("y\n"), "changed since sealing: capture.ndjson"),
                (lambda d: (d / "endpoint.ndjson").unlink(), "missing since sealing: endpoint.ndjson"),
                (lambda d: (d / "extra").write_text("y"), "added since sealing: extra"),
                (lambda d: (d / "SHA256SUMS").unlink(), "cannot verify")):
            copy = self.run_dir.parent / "copy" / self.run_dir.name
            shutil.copytree(self.run_dir, copy)
            change(copy)
            status, out = self.check(copy)
            self.assertEqual(status, 2, out)
            self.assertIn(message, out)
            shutil.rmtree(copy)

    def test_a_folder_under_another_name_is_refused(self):
        evidence.seal(self.run_dir)
        other = self.run_dir.parent / "net-another"
        shutil.copytree(self.run_dir, other)
        self.assertIn("not this folder", self.check(other)[1])

    def test_unusable_results_are_refused_even_when_sealed(self):
        for args in (("INCONCLUSIVE", "2"), ("PASS", "2"), ("none", "2"), ("PASS", "0", "failed"),
                     ("PASS", "0", "ok", "FAIL")):
            with self.subTest(args=args):
                (self.run_dir / "SHA256SUMS").unlink(missing_ok=True)
                self.write(*args)
                evidence.seal(self.run_dir)
                self.assertEqual(self.check()[0], 2)

    def test_the_seal_and_the_report_are_never_replaced(self):
        evidence.seal(self.run_dir)
        with self.assertRaises(FileExistsError):
            evidence.seal(self.run_dir)
        before = (self.run_dir / "report.json").read_bytes()
        with contextlib.redirect_stdout(io.StringIO()):
            validate.save(self.run_dir, validate.Report())
        self.assertEqual((self.run_dir / "report.json").read_bytes(), before)
        self.assertEqual(self.check()[0], 0)


if __name__ == "__main__":
    unittest.main()
