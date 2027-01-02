"""Phone-path probes: endpoint, fixed-rate sender and N3 capture. Standard library only."""
import fcntl
import json
import math
import select
import socket
import struct
import sys
import time

PORT = 9000
PREFIX = b"aegis "
# The detector's probes are echoed but left out of the endpoint log and the N3
# capture, so the records that score a run stay as they were without it.
DETECT = b"detect "
DETECT_OFFSET = 0.05    # seconds between the phone's grid and the detector's
INTERVAL = 0.1
DRAIN = 1.5
ETH_P_ALL, SOL_PACKET, PACKET_STATISTICS, OUTGOING = 3, 263, 6, 4


def emit(event, **fields):
    fields.setdefault("mono", time.monotonic())
    print(json.dumps({"event": event, "wall": time.time(), **fields}), flush=True)


def endpoint():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", PORT))
    emit("ready")
    while True:
        data, peer = s.recvfrom(2048)
        if data.startswith(PREFIX):
            emit("received", token=data.decode(errors="replace"), src=peer[0], sport=peer[1])
            s.sendto(data, peer)
        elif data.startswith(DETECT):
            s.sendto(data, peer)


def address_of(ifname):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    request = struct.pack("256s", ifname.encode())
    return socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, request)[20:24])


def aligned(soonest, phone_start):
    """The first time at or after soonest that lies on the offset grid of a phone
    sender whose start record has the monotonic time phone_start."""
    first = phone_start + 0.2 + DETECT_OFFSET
    return first + math.ceil((soonest - first) / INTERVAL) * INTERVAL


def send(dest, run, stream, ifname, slots, phone_start=None):
    """Send one probe per 100 ms slot, whatever happens to earlier probes."""
    slots = int(slots)
    source = address_of(ifname)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, ifname.encode() + b"\0")
    s.bind((source, 0))
    s.setblocking(False)

    # stall: the longest time between two looks at the socket. A reply read late
    # because this process was paused must not read as a slow or lost path.
    stall, looked, echoes, errors = 0.0, time.monotonic(), 0, 0

    def receive_until(when):
        nonlocal stall, looked, echoes, errors
        while True:
            ready = select.select([s], [], [], max(0.0, min(when - time.monotonic(), INTERVAL)))[0]
            now = time.monotonic()
            stall, looked = max(stall, now - looked), now
            if ready:
                try:
                    data, peer = s.recvfrom(2048)
                except BlockingIOError:
                    continue
                except OSError:
                    errors += 1  # a reply may be gone: it must not read as path loss
                    continue
                emit("rx", token=data.decode(errors="replace"), peer=peer[0], peer_port=peer[1])
                echoes += 1
            elif now >= when:
                return

    start = time.monotonic() + 0.2
    if phone_start is not None:
        start = aligned(start, float(phone_start))
    tag = (DETECT if stream == "detector" else PREFIX).decode()
    emit("start", stream=stream, src=source, sport=s.getsockname()[1], slots=slots,
         ifindex=socket.if_nametoindex(ifname))
    for seq in range(slots):
        planned = start + seq * INTERVAL
        receive_until(planned)
        token = f"{tag}{run} {stream} {seq}"
        # Both clocks are read together: a slow send must not look like a clock jump.
        now, wall = time.monotonic(), time.time()
        status, error = "sent", None
        if now - planned >= INTERVAL:
            status = "skipped"  # never send catch-up bursts
        else:
            try:
                s.sendto(token.encode(), (dest, PORT))
            except OSError as exc:
                status, error = "error", str(exc)
        # A send can stall after the clocks were read; its end bounds the real send time.
        done = time.monotonic()
        emit("tx", token=token, seq=seq, planned=planned, mono=now, done=done, wall=wall, status=status, error=error)
    receive_until(start + slots * INTERVAL + DRAIN)
    # echoes lets a reader notice a reply line missing from the saved output.
    emit("end", stall=stall, echoes=echoes, errors=errors)


def udp_packet(packet):
    """Return addresses, ports and payload of a complete IPv4/UDP packet, else None."""
    if len(packet) < 28 or packet[0] >> 4 != 4 or packet[9] != 17:
        return None
    start = (packet[0] & 15) * 4
    total = struct.unpack("!H", packet[2:4])[0]
    if start < 20 or total > len(packet) or total < start + 8:
        return None
    sport, dport, length = struct.unpack("!HHH", packet[start:start + 6])
    if length < 8 or start + length > total:
        return None
    return {"src": socket.inet_ntoa(packet[12:16]), "dst": socket.inet_ntoa(packet[16:20]),
            "sport": sport, "dport": dport, "payload": packet[start + 8:start + length]}


def gtpu_payload(data):
    """Strip a GTP-U G-PDU header, including optional and extension fields."""
    if len(data) < 8 or data[0] >> 5 != 1 or data[1] != 255:
        return None
    end = 8 + struct.unpack("!H", data[2:4])[0]
    if end > len(data):
        return None
    offset = 8
    if data[0] & 7:
        offset = 12
        if end < offset:
            return None
        following = data[11] if data[0] & 4 else 0
        while following:
            if offset >= end or data[offset] == 0 or offset + data[offset] * 4 > end:
                return None
            length = data[offset] * 4
            following = data[offset + length - 1]
            offset += length
    return data[offset:end]


def capture(address):
    """Record probes inside G-PDUs, both directions, on the interface holding address."""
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
    unparsed, reported = 0, time.monotonic()
    while True:
        if time.monotonic() - reported >= 1:
            _, drops = struct.unpack("II", s.getsockopt(SOL_PACKET, PACKET_STATISTICS, 8))
            emit("health", drops=drops, unparsed=unparsed)
            unparsed, reported = 0, time.monotonic()
        try:
            packet, meta = s.recvfrom(65535)
        except socket.timeout:
            continue
        if meta[0] != ifname or meta[1] != 0x0800:
            continue
        outer = udp_packet(packet)
        if outer is None or outer["dport"] != 2152 or outer["payload"][1:2] != b"\xff":
            continue
        body = gtpu_payload(outer["payload"])
        if body and (body[0] >> 4 == 6 or (body[0] >> 4 == 4 and len(body) >= 20 and body[9] != 17)):
            continue  # other tunnel traffic (IPv6, ICMP, TCP) is readable and is not a probe
        inner = udp_packet(body) if body is not None else None
        if inner is None:
            unparsed += 1
            continue
        if inner["payload"].startswith(PREFIX):
            # Who handed the frame over: needed to explain a copy coming back.
            emit("gtpu", pkttype=meta[2], src_mac=meta[4].hex(), ttl=packet[8], token=inner["payload"].decode(errors="replace"),
                 outgoing=meta[2] == OUTGOING, teid=outer["payload"][4:8].hex(),
                 outer_src=outer["src"], outer_dst=outer["dst"],
                 inner_src=inner["src"], inner_sport=inner["sport"],
                 inner_dst=inner["dst"], inner_dport=inner["dport"])


if __name__ == "__main__":
    {"endpoint": endpoint, "send": send, "capture": capture}[sys.argv[1]](*sys.argv[2:])
