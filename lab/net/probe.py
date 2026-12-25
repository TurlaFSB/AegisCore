"""Phone-path probes: endpoint, sender and N3 capture. Standard library only."""
import fcntl
import json
import socket
import struct
import sys
import time

PORT = 9000
PREFIX = b"aegis "


def emit(**fields):
    fields.update(wall=time.time(), mono=time.monotonic())
    print(json.dumps(fields), flush=True)


def endpoint():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", PORT))
    emit(event="ready")
    while True:
        data, peer = s.recvfrom(2048)
        if data.startswith(PREFIX):
            emit(event="received", token=data.decode(), src=peer[0])
            s.sendto(data, peer)


def address_of(ifname):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    request = struct.pack("256s", ifname.encode())
    return socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, request)[20:24])


def send(dest, tag, count, ifname):
    source = address_of(ifname)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, ifname.encode() + b"\0")
    s.bind((source, 0))
    s.settimeout(1.0)
    for seq in range(int(count)):
        token = f"aegis {tag} {seq}"
        echoed, error = False, None
        try:
            s.sendto(token.encode(), (dest, PORT))
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and not echoed:
                echoed = s.recv(2048) == token.encode()
        except socket.timeout:
            pass
        except OSError as exc:
            error = str(exc)
        emit(event="sent", token=token, src=source, echoed=echoed, error=error)
        time.sleep(0.2)


def inner_udp(packet):
    """Return (source IP, payload) of an IPv4/UDP packet, else None."""
    if len(packet) < 28 or packet[0] >> 4 != 4 or packet[9] != 17:
        return None
    start = (packet[0] & 15) * 4
    return socket.inet_ntoa(packet[12:16]), packet[start + 8:]


def gtpu_payload(data):
    """Strip a GTP-U G-PDU header, including optional and extension fields."""
    if len(data) < 8 or data[0] >> 5 != 1 or data[1] != 255:
        return None
    offset = 8
    if data[0] & 7:
        offset = 12
        following = data[11] if data[0] & 4 else 0
        while following:
            if offset >= len(data) or data[offset] == 0:
                return None
            length = data[offset] * 4
            following = data[offset + length - 1]
            offset += length
    return data[offset:]


def capture():
    s = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0800))
    emit(event="ready")
    while True:
        packet, meta = s.recvfrom(65535)
        outer = inner_udp(packet)
        if outer is None:
            continue
        start = (packet[0] & 15) * 4
        if struct.unpack("!H", packet[start + 2:start + 4])[0] != 2152:
            continue
        inner = inner_udp(gtpu_payload(outer[1]) or b"")
        if inner and inner[1].startswith(PREFIX):
            emit(event="gtpu", token=inner[1].decode(errors="replace"), inner_src=inner[0],
                 outer_src=outer[0], outer_dst=socket.inet_ntoa(packet[16:20]), ifname=meta[0])


if __name__ == "__main__":
    {"endpoint": endpoint, "send": send, "capture": capture}[sys.argv[1]](*sys.argv[2:])
