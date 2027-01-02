"""Synthetic PFCP messages in the shape Open5GS sends. No capture, no Docker."""
import socket
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lab" / "net"))
import n4  # noqa: E402

PHONE, SMF, UPF = "10.45.0.2", "10.100.3.4", "10.100.3.7"


def element(kind, value):
    return struct.pack("!HH", kind, len(value)) + value


def message(kind, header, seq, body):
    rest = header.to_bytes(8, "big") + seq.to_bytes(3, "big") + b"\0" + body
    return (struct.pack("!BBH", 0x21, kind, len(rest)) + rest).hex()


def request(seq, session=7, ue=PHONE, restore=False):
    pdi = element(2, element(n4.UE_IP, b"\x02" + socket.inet_aton(ue)))
    body = element(n4.F_SEID, b"\x02" + session.to_bytes(8, "big") + socket.inet_aton(SMF)) + element(1, pdi)
    if restore:
        body += element(n4.FLAGS, b"\x01")
    return message(50, 0, seq, body)


def reply(seq, session=7, cause=1):
    return message(51, session, seq, element(n4.CAUSE, bytes([cause])))


def row(mono, src, data):
    return {"event": "pfcp", "mono": mono, "src": src, "dst": UPF if src == SMF else SMF, "data": data}


SETUP = [row(1.0, SMF, request(1)), row(1.1, UPF, reply(1))]
RESTORE = [row(14.0, SMF, request(2, restore=True)), row(14.2, UPF, reply(2))]


class Matching(unittest.TestCase):
    def seen(self, records, action=10.0):
        found = n4.match(records, PHONE, action)
        return found["setup"], found["restore_requested"], found["restore_accepted"]

    def test_restore_is_matched_and_timed(self):
        found = n4.match(SETUP + RESTORE, PHONE, 10.0)
        self.assertEqual((found["setup"], found["restore_accepted"], found["accepted_after_action_s"]), (True, True, 4.2))

    def test_no_restart_has_no_restore(self):
        self.assertEqual(self.seen(SETUP), (True, False, False))

    def test_unmatched_replies_are_not_accepted(self):
        for name, data, src in (("refused", reply(2, cause=64), UPF), ("other sequence", reply(3), UPF),
                                ("other session", reply(2, session=8), UPF), ("wrong sender", reply(2), SMF)):
            with self.subTest(name):
                self.assertEqual(self.seen(SETUP + [RESTORE[0], row(14.2, src, data)]), (True, True, False))

    def test_restore_for_another_session_does_not_count(self):
        for other in (request(2, session=8, restore=True), request(2, ue="10.45.0.3", restore=True)):
            self.assertEqual(self.seen(SETUP + [row(14.0, SMF, other), RESTORE[1]]), (True, False, False))

    def test_restore_without_a_seen_setup_does_not_count(self):
        self.assertEqual(self.seen(RESTORE), (False, False, False))

    def test_damage_and_drops_are_counted(self):
        damaged = row(2.0, SMF, request(5)[:-2])
        found = n4.match(SETUP + [damaged, {"event": "health", "drops": 3}], PHONE)
        self.assertEqual((found["unreadable"], found["drops"]), (1, 3))


if __name__ == "__main__":
    unittest.main()
