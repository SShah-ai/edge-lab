# Experiment 4: critical tasks and analytics on one CPU

Can the vPLC and the thermal detector meet a latency target while CPU-heavy analytics run on the same
laptop, and what does protecting them cost the analytics? Five conditions: no load, load without control, a
fixed CPU cap, the CPU allocator (`edgelab allocate`), and real-time priority.

Real-time priority won: no missed window and no loss for the analytics. A CPU quota did not protect a 2 ms
target, whether fixed or set by the allocator. In the first round it seemed to. That was an artefact of the
quota period being equal to the scan period.

## Method

- Everything on the edge laptop over loopback, without the lab namespace.
- Critical side: plant, inlet grid, vPLC (scan every 100 ms) and detector (poll every 200 ms). It is never
  capped. The plant and the grid stand for devices that would not share this CPU, and the plant's answer is
  part of every scan.
- Analytics: `stress-ng --cpu 8`, one worker per logical CPU, in a systemd user scope. Its operations per
  second show what each kind of control costs.
- Completion time: end of a scan minus the moment it was due (lateness plus scan time).
- Target: p95 of the completion time at most 2 ms. This is a synthetic value, chosen tight enough for CPU
  contention to matter. The 100 ms deadline was never at risk: no run had an overrun or a skipped slot.
- A 5 s window is missed when its p95 is above 2 ms. Each run has 120 windows (600 s). Percentiles use the
  nearest-rank method on the per-scan timing files, not on the live histogram.

| Run | Control |
| --- | --- |
| idle | no analytics |
| nocontrol | analytics, no effective limit |
| fixedcap | analytics capped at 4 CPUs |
| allocator | `edgelab allocate` sets the cap, 0.5 to 8 CPUs |
| rtprio | plant, grid, vPLC and detector at SCHED_FIFO priority 50, analytics not limited |

The cap is the cgroup's `cpu.max`: CPU time allowed per quota period. systemd creates that file only when a
CPU property is set, so nocontrol and rtprio use a quota of 8 CPUs, which 8 workers cannot exceed.

Round 1 ran all five at commit 04199a9 with the usual 100 ms quota period. Round 2 (2026-12-30, commit
543cfbc) repeated fixedcap and allocator with a 97 ms period and a corrected allocator. Raw data in
`results/m6/`; round 2 files are named `-v2`. One run per condition.

## Results

| Run | quota period | vPLC p95 | missed windows | detector p95 | missed windows | analytics, ops/s | share of nocontrol |
| --- | --- | --- | --- | --- | --- | --- | --- |
| idle | - | 1.244 ms | 0 | 1.402 ms | 0 | - | - |
| nocontrol | 100 ms | 3.571 ms | 106 | 3.479 ms | 63 | 7002 | 100 % |
| fixedcap | 100 ms | 1.418 ms | 0 | 1.543 ms | 0 | 4985 | 71 % |
| fixedcap-v2 | 97 ms | 3.745 ms | 118 | 3.496 ms | 79 | 4997 | 71 % |
| allocator | 100 ms | 1.257 ms | 2 | 1.238 ms | 1 | 846 | 12 % |
| allocator-v2 | 97 ms | 1.879 ms | 50 | 1.862 ms | 34 | 1048 | 15 % |
| rtprio | 100 ms | 0.954 ms | 0 | 1.084 ms | 0 | 7050 | 101 % |

## Why the first fixed cap looked good

A quota does not slow the workers down evenly. They run at full speed on all CPUs until the period's quota is
used up, then all stop until the next period. A scan that falls into the running part competes with them; a
scan in the stopped part does not.

In round 1 both the quota period and the vPLC's scan period were 100 ms. Every scan of the run met the same
part of the quota period, and that part happened to be a quiet one. In round 2, with 97 ms, the scans moved
through the whole period every 3.2 s. The same 4 CPU cap then missed 118 of 120 windows instead of 0, while
the analytics did the same amount of work.

Share of scans above 2 ms in fixedcap-v2, by position in the 97 ms period (ten equal parts, from an
arbitrary starting point):

| | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| vPLC | 0 % | 0 % | 39 % | 76 % | 37 % | 14 % | 14 % | 6 % | 0 % | 0 % |
| detector | 0 % | 0 % | 36 % | 20 % | 13 % | 6 % | 17 % | 3 % | 0 % | 0 % |

Round 1 sampled one position per task for the whole run, so its two capped runs do not show whether a cap
works. It is the same phase locking that docs/interlock.md avoids by randomising the leak sensor.

## The allocator

Every second it reads each critical task's completion time histogram, takes the p95 of the last 5 s, and
moves the cap: halve it above 80 % of the target, otherwise add 0.1 CPU.

Round 1 showed three faults, corrected in commit 543cfbc:

1. It added CPU only below 60 % of the target. An idle laptop is above that, so after the first cuts the cap
   stayed at 0.5 CPU for the rest of the run.
2. It decided every second on 5 s of scans, so the same slow scans caused several cuts: 8, 4, 2, 1 and
   0.5 CPU within four seconds. It now waits for 5 s of new scans after each cut.
3. The histogram buckets were too coarse near the threshold. In fixedcap the live detector p95 was above
   1.6 ms in 255 of 590 steps, the exact one in 42 of 595. Between 1 and 2 ms the buckets are now 0.1 ms wide.

In round 2 the rule worked as intended: it probed upwards 106 times and cut 81 times. But the cap never got
above 0.7 CPU after the first minute and was at its 0.5 CPU floor in 79 % of the steps. With 8 workers, even
0.5 CPU is a burst of about 6 ms on all CPUs in every 97 ms, about 6 % of the time. A p95 target leaves room
for 5 %. So the target sat at the edge of what the floor allows, and 50 of 120 windows were still missed.

## Meaning for the project

- To protect millisecond latencies from CPU load on the same node, use scheduling priority, not a CPU quota.
  Real-time priority was better than an idle laptop (p95 0.954 ms against 1.244 ms) and cost nothing.
- A quota limits how much CPU the analytics use, not when they use it. The allocator may still be useful for
  targets well above the quota period; this experiment did not test that.
- Real-time priority needs extra privileges (`sudo chrt` here), and a real-time task that never sleeps can
  starve other work on its CPU. The tasks here sleep between scans.
- Kubernetes CPU limits are the same `cpu.max` quota, with a 100 ms period by default. A CPU limit on the
  analytics pod should therefore behave like fixedcap. Milestone 8 should test giving the critical pods their
  own CPUs (static CPU manager) instead.

## Not covered yet

- One run per condition.
- Reserving CPUs for the critical tasks (cpuset).
- Analytics with fewer workers than CPUs, or limited by memory bandwidth or disk instead of CPU.
- Real-time priority and a quota at the same time.
