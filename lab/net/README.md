# Phone-path trial

One Open5GS core, one UERANSIM gNB and UE with one synthetic subscriber, and one UDP endpoint. The trial asks a single question: does the phone's traffic really cross the core, so that a later restart experiment measures what we think it measures?

```bash
bash lab/net/lab.sh            # run one trial and tear the lab down
KEEP=1 bash lab/net/lab.sh     # leave it running for inspection
docker compose -f lab/net/compose.yaml down -v   # remove a kept or stuck lab
```

Run it from a clean checkout with both lab images present (see [`../README.md`](../README.md)). It needs `jq`, and `/dev/net/tun` and SCTP in the Docker VM. Set `OPEN5GS_IMAGE` or `UERANSIM_IMAGE` to use other tags; only the two default tags are compared with a recorded image ID.

## Path

```
phone (uesimtun0) -> UE -> gNB ==N3 GTP-U==> UPF (ogstun) -> endpoint
```

| Network | Subnet | Members |
|---|---|---|
| sbi | 10.100.0.0/24 | core functions, MongoDB |
| n2 | 10.100.1.0/24 | gNB, AMF |
| n3 | 10.100.2.0/24 | gNB, UPF |
| n4 | 10.100.3.0/24 | SMF, UPF |
| radio | 10.100.4.0/24 | gNB, UE (simulated radio) |
| n6 | 10.100.5.0/24 | UPF, endpoint, witness |

The phone pool is 10.45.0.0/16. There is no NAT: the endpoint routes that pool through the UPF, so it logs the phone's own address. All networks except n6 are `internal`.

## Pass conditions

| Phase | Action | Required |
|---|---|---|
| baseline | 10 numbered probes from the phone | all echoed, all received from the phone's address, all seen inside GTP-U on N3 |
| cut | UPF tunnel device down, 5 probes | none echoed or received, all 5 still arrive at the UPF on N3, the witness still reaches the endpoint |
| restored | tunnel device up, 10 probes | same as baseline |

Probes are matched by their unique text. Exit status 0 is PASS, 1 is FAIL, 2 is INCONCLUSIVE (a capture is missing while every path check passed) or a lab that did not come up.

## Evidence

`runs/net-<id>/` (gitignored) holds `verdict.txt`, `revision.txt`, `images.txt`, the `sent-*`, `capture` and `endpoint` records, and all service logs.

## Limits

- Taking the tunnel device down is a test of the measurement path. It is not a UPF failure or restart, and nothing here measures recovery.
- The capture runs inside the UPF's network namespace. It is evidence about the path, not the independent phone-side observer the study needs.
- The subscriber keys are the public UERANSIM example values. Never use real subscriber data.
- One PASS shows one run on one host. Run it twice, from a clean start each time, before relying on it.
