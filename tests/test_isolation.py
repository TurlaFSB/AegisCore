"""lab.sh must stop before any probe when isolation cannot be shown. A fake docker
stands in for the lab, so nothing is started and no packet is sent.

    python3 -m unittest discover -s tests -p test_isolation.py -v
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

NET = Path(__file__).resolve().parent.parent / "lab" / "net"
FAKE = r'''#!/usr/bin/env bash
case_name=${FAKE_CASE:-good}
if [[ "$1 $2" == "image inspect" ]]; then
    case ${!#} in
        *open5gs*) echo sha256:d7b449170581331c930ce517f7206ed5f5038e93ee11c34ba47b20ef9eb67a4d ;;
        *) echo sha256:79f6a9c9598f3cd36a02a232b8eb671071c00d7e6b0536ab409f8d0967950cd4 ;;
    esac
    exit
fi
[[ $1 == compose ]] || exit 0
shift 5
case $1 in
    logs)
        [[ $case_name == no_logs && $* == *--timestamps* ]] && exit 1
        echo 'PFCP associated NG Setup procedure is successful "event": "ready"' ;;
    ps) [[ $case_name == signal_at_save && $* == *-a* ]] && kill -TERM "$(ps -o ppid= -p "$PPID" | tr -d " ")"
        echo c1 ;;
    exec)
        service=$3; shift 3
        case "$*" in
            "ip -4 -o addr show dev uesimtun0") echo "5: uesimtun0 inet 10.45.0.2/32 scope global" ;;
            "ip -4 route show default")
                [[ $case_name == noisy ]] && echo "WARNING: variable not set" >&2
                [[ $case_name == "partial_$service" ]] && echo "Dump was interrupted and may be inconsistent." >&2
                [[ $case_name == "default4_$service" ]] && echo "default via 10.100.5.1" ;;
            "ip -6 route show default") [[ $case_name == "default6_$service" ]] && echo "default via fe80::1" ;;
            "ip -4 route get 192.0.2.1")
                [[ $case_name == "outside_$service" ]] && { echo "192.0.2.1 via 10.100.5.1 dev eth0"; exit 0; }
                [[ $case_name == "broken_$service" ]] && { echo "exec failed: daemon unreachable" >&2; exit 126; }
                [[ $case_name == "other_error_$service" ]] && { echo "unreachable executable" >&2; exit 2; }
                echo "RTNETLINK answers: Network is unreachable" >&2; exit 2 ;;
            "ip -4 route get 10.45.0.2")
                if [[ $service == upf ]]; then
                    if [[ $case_name == wrong_tunnel ]]; then echo "10.45.0.2 dev eth0"
                    elif [[ $case_name == last_field ]]; then echo "10.45.0.2 dev ogstun"
                    else echo "10.45.0.2 dev ogstun src 10.45.0.1"; fi
                else
                    [[ $case_name == misleading ]] && echo "expected 10.45.0.2 via 10.100.5.7 dev eth0" >&2
                    [[ $case_name == wrong_return || $case_name == misleading ]] && echo "10.45.0.2 via 10.100.5.1 dev eth0" || echo "10.45.0.2 via 10.100.5.7 dev eth0"
                fi ;;
            "sh -c "*) [[ $case_name == "list_partial_$service" ]] && echo "Dump was interrupted and may be inconsistent." >&2
                [[ $case_name == "list_default_$service" ]] && echo "default via 10.100.5.1 dev eth0"
                [[ $case_name == inventory_fails ]] && exec bash -c 'ip() { [[ $1 != route ]]; }; eval "$0"' "${!#}" ;;
            *mongosh*) echo "subscribers: 1" ;;
            *probe.py*) echo '{"event": "start"}'; exit 1 ;;
        esac
        exit 0 ;;
esac
'''
STOPS = {
    "default4_upf": "upf still has a default route",
    "default4_witness-route": "witness-route still has a default route",
    "default6_endpoint-route": "endpoint-route still has a default route",
    "list_partial_upf": "cannot trust the routes read for upf",
    "list_default_upf": "upf shows a default route in its route list",
    "partial_upf": "cannot trust the routes read for upf",
    "outside_upf": "upf can route outside the lab",
    "broken_witness-route": "cannot check outside routing in witness-route",
    "other_error_upf": "cannot check outside routing in upf",
    "misleading": "wrong route back to the phone",
    "wrong_return": "wrong route back to the phone",
    "wrong_tunnel": "does not send the phone's traffic into ogstun",
}


class Isolation(unittest.TestCase):
    def run_lab(self, case, *args):
        with tempfile.TemporaryDirectory() as tmp:
            net = Path(tmp) / "lab" / "net"
            shutil.copytree(NET, net, ignore=shutil.ignore_patterns("runs", "__pycache__"))
            subprocess.run(["git", "init", "-q", tmp], check=True)
            subprocess.run(["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@localhost",
                            "commit", "-q", "--allow-empty", "-m", "t"], check=True)
            fake = Path(tmp) / "bin" / "docker"
            fake.parent.mkdir()
            fake.write_text(FAKE)
            fake.chmod(0o755)
            env = dict(os.environ, PATH=f"{fake.parent}:{os.environ['PATH']}", FAKE_CASE=case,
                       AEGIS_ALLOW_DIRTY="1")
            env.pop("KEEP", None)
            result = subprocess.run(["bash", str(net / "lab.sh"), *args], env=env, capture_output=True,
                                    text=True, timeout=120)
            # The temporary folder goes away, so keep what the run left behind.
            self.sealed = [(run / "SHA256SUMS").is_file() for run in Path(tmp).glob("runs/net-*")]
            return result

    def test_unknown_arguments_stop_before_setup(self):
        for args in (["restart"], ["restart", "kill"], ["term"], ["restart", "term", "x"]):
            with self.subTest(args=args):
                result = self.run_lab("good", *args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("usage: lab.sh", result.stderr)
                self.assertNotIn("== core", result.stdout)

    def test_stops_before_probes(self):
        for case, message in STOPS.items():
            with self.subTest(case):
                result = self.run_lab(case)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(message, result.stderr)
                self.assertNotIn("== probes", result.stdout)

    def test_good_routes_reach_the_probes(self):
        for case in ("good", "noisy", "last_field"):
            with self.subTest(case):
                result = self.run_lab(case)
                self.assertIn("== probes", result.stdout, result.stderr)
                # The fake sender fails, so this run never completes.
                self.assertIn("evidence=incomplete", result.stdout)
                # A failed run is sealed too, so it cannot be edited into a good one.
                self.assertEqual(self.sealed, [True])

    def test_a_failed_route_listing_is_not_hidden(self):
        result = self.run_lab("inventory_fails")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("== probes", result.stdout)

    def test_signal_while_saving_evidence_is_noted(self):
        result = self.run_lab("signal_at_save")
        self.assertIn("interrupted while saving evidence", result.stdout, result.stderr)
        self.assertIn("evidence=incomplete", result.stdout)
        self.assertIn("cleanup=ok", result.stdout)

    def test_no_log_line_is_dropped(self):
        source = (NET / "lab.sh").read_text()
        function = source[source.index("events() {"):]
        function = function[:function.index("\n}\n") + 3]
        lines = '{"a": 1}\n  {"a": 1}\n'
        with tempfile.TemporaryDirectory() as tmp:
            script = f'run={tmp}; dc() {{ printf %s \'{lines}\'; }}; die() {{ exit 2; }}\n{function}events capture out'
            subprocess.run(["bash", "-c", script], check=True, timeout=30)
            self.assertEqual((Path(tmp) / "out").read_text(), lines)

    def test_unsaved_logs_are_reported(self):
        result = self.run_lab("no_logs")
        self.assertEqual(result.returncode, 2)
        self.assertIn("evidence=incomplete", result.stdout)


if __name__ == "__main__":
    unittest.main()
