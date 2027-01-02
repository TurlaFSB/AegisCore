"""Record the SMF-UPF (N4, PFCP) messages of one run and say whether the session
restore and its reply can be matched to the phone. A diagnostic: it changes no
verdict and no admission rule. Standard library only.

    python3 n4.py record ADDRESS   inside the SMF network namespace
    python3 n4.py report RUN_DIR   read RUN_DIR/n4.ndjson and meta.json
"""
import json
import socket
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probe import ETH_P_ALL, PACKET_STATISTICS, SOL_PACKET, address_of, emit, udp_packet

PFCP_PORT = 8805
REQUEST, RESPONSE = 50, 51  # session establishment
CAUSE, F_SEID, UE_IP, FLAGS = 19, 57, 93, 186
GROUPS = (1, 2)  # Create PDR and PDI, which hold the UE address
ACCEPTED, RESTORATION = 1, 1
REPLY_LIMIT = 10  # seconds


def record(address):
    ifname = None
    for _, name in socket.if_nameindex():
        try:
            if address_of(name) == address:
                ifname = name
        except OSError:
            continue
    if ifname is None:
        sys.exit(f"no interface has address {address}")
    s = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(ETH_P_ALL))
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    s.bind((ifname, ETH_P_ALL))
    s.settimeout(0.2)
    emit("ready", ifname=ifname)
    reported = time.monotonic()
    while True:
        if time.monotonic() - reported >= 1:
            _, drops = struct.unpack("II", s.getsockopt(SOL_PACKET, PACKET_STATISTICS, 8))
            emit("health", drops=drops)
            reported = time.monotonic()
        try:
            packet, meta = s.recvfrom(65535)
        except socket.timeout:
            continue
        if meta[1] != 0x0800:
            continue
        outer = udp_packet(packet)
        if outer and PFCP_PORT in (outer["sport"], outer["dport"]):
            emit("pfcp", src=outer["src"], dst=outer["dst"], data=outer["payload"].hex())


def elements(data):
    """Yield (type, value) for each information element, entering the two groups."""
    at = 0
    while at < len(data):
        if at + 4 > len(data):
            raise ValueError("cut element header")
        kind, size = struct.unpack("!HH", data[at:at + 4])
        value = data[at + 4:at + 4 + size]
        if len(value) != size:
            raise ValueError("cut element")
        if kind in GROUPS:
            yield from elements(value)
        else:
            yield kind, value
        at += 4 + size


def parse(data):
    """Return the fields of a session establishment message, None for any other."""
    if len(data) < 8 or data[0] >> 5 != 1 or struct.unpack("!H", data[2:4])[0] != len(data) - 4:
        raise ValueError("not one whole PFCP message")
    if data[1] not in (REQUEST, RESPONSE):
        return None
    if not data[0] & 1 or len(data) < 16:
        raise ValueError("session message without an identifier")
    message = {"type": data[1], "header": int.from_bytes(data[4:12], "big"),
               "seq": int.from_bytes(data[12:15], "big"), "cause": None, "session": None,
               "restore": False, "ue": set()}
    for kind, value in elements(data[16:]):
        if kind == CAUSE and value:
            message["cause"] = value[0]
        elif kind == F_SEID and len(value) >= 9:
            message["session"] = int.from_bytes(value[1:9], "big")
        elif kind == FLAGS and value:
            message["restore"] = bool(value[0] & RESTORATION)
        elif kind == UE_IP and len(value) >= 5 and value[0] & 2:
            message["ue"].add(socket.inet_ntoa(value[1:5]))
    return message


def accepted_reply(request, replies):
    """The time of the first accepting reply to this request, else None."""
    for when, src, reply in replies:
        if (src == request[2] and reply["seq"] == request[3]["seq"]
                and reply["header"] == request[3]["session"] and reply["cause"] == ACCEPTED
                and 0 <= when - request[0] <= REPLY_LIMIT):
            return when
    return None


def match(records, ue_ip, action_before=None):
    """records: the recorder's lines. Returns what was seen for the phone's session."""
    requests, replies, drops, unreadable, messages = [], [], 0, 0, 0
    for row in records:
        if row["event"] == "health":
            drops += row["drops"]
        if row["event"] != "pfcp":
            continue
        messages += 1
        try:
            message = parse(bytes.fromhex(row["data"]))
        except ValueError:
            unreadable += 1
            continue
        if message is None:
            continue
        if message["type"] == REQUEST:
            requests.append((row["mono"], row["src"], row["dst"], message))
        else:
            replies.append((row["mono"], row["src"], message))
    phone = [r for r in requests if ue_ip in r[3]["ue"] and r[3]["session"] is not None]
    setup = next((r for r in phone if not r[3]["restore"] and accepted_reply(r, replies) is not None), None)
    asked = answered = None
    if setup:
        # The restore must carry the SMF session identifier the setup used.
        for request in phone:
            if request[3]["restore"] and request[0] > setup[0] and request[3]["session"] == setup[3]["session"]:
                asked = asked or request[0]
                answered = accepted_reply(request, replies)
                if answered is not None:
                    break
    after = None if answered is None or action_before is None else round(answered - action_before, 3)
    return {"establishment_requests": len(requests), "for_phone_address": len(phone), "messages": messages, "unreadable": unreadable, "drops": drops,
            "setup": setup is not None, "restore_requested": asked is not None,
            "restore_accepted": answered is not None, "accepted_after_action_s": after}


def report(run):
    run = Path(run)
    meta = json.loads((run / "meta.json").read_bytes())
    records, broken = [], 0
    for line in (run / "n4.ndjson").read_text(errors="replace").splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            broken += 1
    found = match(records, meta["ue_ip"], meta.get("restart", {}).get("before"))
    found["broken_lines"] = broken
    for key, value in found.items():
        print(f"n4 {key}: {value}")


if __name__ == "__main__":
    {"record": record, "report": report}[sys.argv[1]](sys.argv[2])
