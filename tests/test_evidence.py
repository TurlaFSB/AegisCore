"""A run folder is admissible only while it is whole, unchanged and gives the same result. No Docker.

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
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "lab" / "net")]
import evidence  # noqa: E402
import restart  # noqa: E402
import test_rehearsal as rehearsal  # noqa: E402
import test_restart as pilot  # noqa: E402
import validate  # noqa: E402

COMMIT = "0" * 40


def quiet(function, *args):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        status = function(*args)
    return status, out.getvalue()


def make(parent, mode):
    """A synthetic run folder as the script leaves it, scored but not sealed."""
    run = parent / mode / f"net-{rehearsal.RUN}"
    run.mkdir(parents=True)
    if mode == "rehearsal":
        meta, data = rehearsal.clean()
        logs = {}
    else:
        meta, data, logs = pilot.records(mode, pilot.OUTAGE if mode == "term" else None)
    rehearsal.write(run, meta, data)
    for name, rows in logs.items():
        (run / f"{name}.log").write_text("".join(f"{pilot.stamp(t)} {line}\n" for t, line in rows))
    status, _ = quiet((validate if mode == "rehearsal" else restart).main, [str(run)])
    assert status == 0, mode
    for name in evidence.REQUIRED[mode]:
        if not (run / name).exists():
            (run / name).write_text("fixture\n")
    (run / "revision.txt").write_text(f"{COMMIT}\n\n")
    (run / "verdict.txt").write_text("corruption check: damaged copy rejected (INCONCLUSIVE)\n")
    verdict = "PASS" if mode == "rehearsal" else "MEASURED"
    (run / "summary.txt").write_text(f"verdict={verdict}\nevidence=ok\ncleanup=ok\nexit=0\n")
    return run


class Seal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.made = {mode: make(Path(tmp.name), mode) for mode in evidence.REQUIRED}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def copy(self, mode="term", label="a"):
        source = self.made[mode]
        return Path(shutil.copytree(source, self.tmp / label / source.name))

    def refused(self, run, message):
        status, out = quiet(evidence.main, ["verify", str(run)])
        self.assertEqual(status, 2, out)
        self.assertIn(message, out)

    def test_each_mode_is_admissible_when_untouched(self):
        for mode in evidence.REQUIRED:
            with self.subTest(mode):
                run = self.copy(mode, mode)
                evidence.seal(run)
                status, out = quiet(evidence.main, ["verify", str(run)])
                self.assertEqual(status, 0, out)

    def test_changes_after_sealing_are_refused(self):
        changes = (
            (lambda d: (d / "capture.ndjson").write_text("y\n"), "changed since sealing: capture.ndjson"),
            (lambda d: (d / "endpoint.ndjson").unlink(), "missing since sealing: endpoint.ndjson"),
            (lambda d: (d / "extra").write_text("y"), "added since sealing: extra"),
            (lambda d: (d / "SHA256SUMS").unlink(), "cannot verify"),
            (lambda d: (d / "SHA256SUMS").write_bytes((d / "SHA256SUMS").read_bytes()[:-1]), "seal is damaged"))
        for number, (change, message) in enumerate(changes):
            run = self.copy(label=str(number))
            evidence.seal(run)
            change(run)
            self.refused(run, message)

    def test_faults_present_before_sealing_are_refused(self):
        def edit_report(d):
            report = json.loads((d / "report.json").read_text())
            report["phone"]["lost"] = 0
            (d / "report.json").write_text(json.dumps(report))

        def sham_records(d):
            for name in evidence.SCORED + evidence.LOGS:
                shutil.copyfile(self.made["sham"] / name, d / name)

        changes = (
            (edit_report, "does not match"),
            (sham_records, "sham run holds a restart record"),
            (lambda d: (d / "restart.txt").unlink(), "never recorded: restart.txt"),
            (lambda d: (d / "services.log").unlink(), "never recorded: services.log"),
            (lambda d: (d / "revision.txt").write_text(f"{COMMIT}\n M lab/net/lab.sh\n"), "clean commit"),
            (lambda d: (d / "summary.txt").write_text("cleanup=failed\n" + (d / "summary.txt").read_text()),
             "four expected lines"))
        for number, (change, message) in enumerate(changes):
            with self.subTest(message):
                run = self.copy(label=str(number))
                change(run)
                evidence.seal(run)
                self.refused(run, message)

    def test_unusable_results_are_refused(self):
        for number, (old, new) in enumerate((("cleanup=ok", "cleanup=kept"), ("exit=0", "exit=2"),
                                             ("MEASURED", "INCONCLUSIVE"))):
            run = self.copy(label=str(number))
            (run / "summary.txt").write_text((run / "summary.txt").read_text().replace(old, new))
            evidence.seal(run)
            self.assertEqual(quiet(evidence.main, ["verify", str(run)])[0], 2)

    def test_a_folder_under_another_name_is_refused(self):
        run = self.copy()
        evidence.seal(run)
        other = Path(shutil.copytree(run, self.tmp / "net-another"))
        self.refused(other, "not this folder")

    def test_a_failed_seal_write_leaves_no_seal(self):
        run = self.copy()
        with mock.patch("os.fsync", side_effect=OSError(5, "disk")):
            self.assertEqual(quiet(evidence.main, ["seal", str(run)])[0], 2)
        self.assertFalse((run / "SHA256SUMS").exists())
        self.assertFalse((run / ".SHA256SUMS.partial").exists())

    def test_the_seal_and_the_report_are_never_replaced(self):
        run = self.copy()
        evidence.seal(run)
        with self.assertRaises(FileExistsError):
            evidence.seal(run)
        before = (run / "report.json").read_bytes()
        quiet(validate.save, run, validate.Report())
        self.assertEqual((run / "report.json").read_bytes(), before)
        self.assertEqual(quiet(evidence.main, ["verify", str(run)])[0], 0)


if __name__ == "__main__":
    unittest.main()
