# Evaluation protocol · pilot draft

## First baseline

Register one synthetic phone, establish a PDU session and send timestamped probes through its TUN interface to a local endpoint. Check source address and route. Record loss and latency with no management action. Confirm the probe fails when the tunnel path is unavailable. Repeat from a clean restart.

## Pilot questions

- Does the same authorized action change its effect when session dependencies change? Hold the action and target fixed. Establish outcomes in matched unguarded runs before assigning harm labels. Include a harmless case to expose unnecessary blocks.
- Can Sentinel detect a service disruption while the process still appears healthy? Compare with a process-liveness check and use independent phone observations to verify impact.

## Comparison

Replay identical requests under authorization alone, Guard only, Sentinel only and both, retaining authorization checks throughout. Measure missed harm and unnecessary blocks separately from detection delay and false alarms. A blocked action has no observed post-execution outcome. Treat ambiguous matches as unresolved. Record packet loss separately from session teardown.

## Evidence per run

Keep raw traces under runs/<run-id>/ locally. Record Git SHA, working-tree status, versions, configuration, initial state, action, timestamps and clock basis, decisions, probe sequence numbers, session events and reset validation. Flag invalid runs and retain reasons. Freeze thresholds, observation windows, repetitions and analysis before confirmatory trials. Publish sanitized results linked to run IDs.
