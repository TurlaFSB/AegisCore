#!/usr/bin/env bash
set -euo pipefail

image=python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
echo "Git revision: $(git rev-parse --short HEAD)"
docker compose version
docker info --format 'Engine: {{.ServerVersion}} Kernel: {{.KernelVersion}}'
echo "Checking TUN creation"
docker run --rm -i --network none --cap-add NET_ADMIN --device /dev/net/tun "$image" python - <<'PY'
import fcntl
import struct

TUNSETIFF = 0x400454CA  # Linux x86-64
IFF_TUN = 0x0001
IFF_NO_PI = 0x1000
with open("/dev/net/tun", "r+b", buffering=0) as tun:
    request = struct.pack("16sH22x", b"aegis0", IFF_TUN | IFF_NO_PI)
    fcntl.ioctl(tun, TUNSETIFF, request)
    print("PASS: TUN interface created")
PY

echo "Checking SCTP between containers"
network="aegis-preflight-$$-$RANDOM"
server=""
cleanup() {
    if [[ -n "$server" ]]; then
        docker rm -f "$server" >/dev/null || echo "Cleanup failed for $server" >&2
    fi
    docker network rm "$network" >/dev/null || echo "Cleanup failed for $network" >&2
}
docker network create --internal "$network" >/dev/null
trap cleanup EXIT
server=$(docker run -d --network "$network" --network-alias receiver "$image" python -u -c '
import socket

with socket.socket(socket.AF_INET, socket.SOCK_STREAM, 132) as listener:
    listener.bind(("0.0.0.0", 38412))
    listener.listen(1)
    listener.settimeout(30)
    print("READY")
    connection, _ = listener.accept()
    with connection:
        connection.settimeout(5)
        if connection.recv(1) != b"Q":
            raise RuntimeError("Unexpected request")
        connection.sendall(b"A")
')

for attempt in {1..40}; do
    if docker logs "$server" 2>&1 | grep -qx READY; then
        break
    fi
    if [[ $(docker inspect -f '{{.State.Running}}' "$server") != true || $attempt == 40 ]]; then
        docker logs "$server"
        echo "SCTP listener failed to start" >&2
        exit 1
    fi
    sleep 0.25
done

docker run --rm -i --network "$network" "$image" python - <<'PY'
import socket

with socket.socket(socket.AF_INET, socket.SOCK_STREAM, 132) as client:
    client.settimeout(5)
    client.connect(("receiver", 38412))
    client.sendall(b"Q")
    if client.recv(1) != b"A":
        raise RuntimeError("Unexpected SCTP response")
    print("PASS: SCTP request and response between containers")
PY
