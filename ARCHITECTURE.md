# Planned architecture

The lab targets [Open5GS v2.8.0](https://github.com/open5gs/open5gs/tree/v2.8.0) and [UERANSIM v3.3.0](https://github.com/aligungr/UERANSIM/tree/v3.3.0). Record resolved source revisions and image digests when building.

## Network path

The simulated base station connects to the AMF over SCTP for signalling. A synthetic phone establishes a PDU session. Its TUN interface carries probe traffic via the simulated base station and UPF to a local endpoint. Verify the route and source address so ordinary Docker connectivity cannot produce a false pass.

## Management path

1. A replay file or model proposes an operation and target. The executor accepts only typed, explicitly supported actions. The model has no shell access.
2. A state adapter timestamps session dependencies and service observations. Guard checks authorization, freshness and dependencies. Block or defer on missing evidence and record the reason.
3. The executor records the action start, completion and outcome. Sentinel compares post-action state across components and timestamps discrepancies.
4. An independent observer records phone-side probe outcomes and session state. Join these records with decisions by run ID during analysis. Keep evaluation labels out of the decision path.
5. A maintenance record per job shows the request, the last observation age, the decision and reason, actual dispatch, process readiness, probe results, completion by deadline and any unresolved uncertainty. Operator-visible fields and evaluation-only fields are kept separate.

The preflight script exercises TUN and SCTP only. The deployment, observers and policy components remain to be implemented.
