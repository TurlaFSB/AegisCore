# Evaluation protocol · pilot draft

## First baseline

Register one synthetic phone, establish a PDU session and send timestamped probes through its TUN interface to a local endpoint. Check source address and route. Record loss and latency with no management action. Confirm the probe fails when the tunnel path is unavailable. Repeat from a clean restart.

## Pilot questions

- Does the same authorized action change its effect when session dependencies change? Hold the action and target fixed. Establish outcomes in matched unguarded runs before assigning harm labels. Include a harmless case to expose unnecessary blocks.
- Can Sentinel detect a service disruption while the process still appears healthy? Compare with a process-liveness check and use independent phone observations to verify impact.

## Decisions fixed for the pilot

- **Main prevention comparison.** Early versus refreshed affected-session count, using the same rule and the same cutoff. Include a stable case, a session that starts after approval and one that ends before dispatch. Record the last observation time and the actual dispatch time separately. Do not describe either as atomic protection.
- **Guard against a count.** With one gateway carrying every session and equal observation quality, Guard and a count of sessions on the affected path should decide identically. Report this as a tie unless a difference requires extra information. If so, name it and give the count the same information.
- **Scope.** A single gateway restart affects every session, so the pilot cannot demonstrate continued service for an unaffected active phone. Report timing and recovery only.
- **Completion decision.** For an executed job, close, hold or unresolved. Define the required success window and timeout before the run. Record action start, process readiness, the first independent successful transfer and stable recovery. Premature closure and delay after real recovery are measured separately.
- **Active probe.** Compare Sentinel with process readiness and with a separate active probe covering the same path. The probe used by a detector must not also define ground truth.
- **Independence.** The phone-side record is produced by a separate process. Decisions and detectors never read it. Join the records by run ID in offline analysis only.
- **Test of Sentinel's value.** If, across a fixed set of trials that include process-ready-but-not-recovered cases, the simple probe closes no earlier than real recovery and misses nothing that Sentinel catches, Sentinel adds no measured value here. Report that result. If the lab never produces such a case, state that, and do not claim a detection benefit.
- **Model proposals.** Use a small set of approved requests and a few ambiguous ones. Record structured outputs and model settings and replay them in matched trials so model timing does not affect network measurements. Evaluate proposal quality separately.

## Comparison

Replay identical requests under authorization alone, Guard only, Sentinel only and both, retaining authorization checks throughout. Measure missed harm and unnecessary blocks separately from detection delay and false alarms. A blocked action has no observed post-execution outcome. Treat ambiguous matches as unresolved. Record packet loss separately from session teardown.

## Evidence per run

Keep raw traces under runs/<run-id>/ locally. Record Git SHA, working-tree status, versions, configuration, initial state, action, timestamps and clock basis, decisions, probe sequence numbers, session events and reset validation. Flag invalid runs and retain reasons. Freeze thresholds, observation windows, repetitions and analysis before confirmatory trials. Publish sanitized results linked to run IDs.
