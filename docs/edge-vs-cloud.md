# Experiment 1: edge versus cloud control

What it costs to run the vPLC and the thermal detector at the cloud site instead of the edge site, with
the WAN delay between them. Four runs: both at the edge, and both at the cloud site behind 0, 20 and
50 ms of delay each way. The experiment ran twice. The first round found two controller bugs; this
document reports the second round and, at the end, what the first round showed.

## Method

- The single-machine lab (`deploy/lab.sh`): the edge site is the laptop itself, the cloud site is a
  network namespace, and a veth pair joins them. `tc netem` on both ends adds the delay.
- The plant and the inlet grid always run at the edge and listen on 198.18.0.1. The vPLC and the detector
  run at the edge, or at the cloud site through `deploy/lab.sh cloud`, and reach the plant and the grid
  across the veth pair.
- The plant starts a leak every 60 s; the sensor turns wet 3 to 4 s later; the leak is repaired after
  20 s and the operator presses reset 25 s after it started (docs/interlock.md). The grid starts a hot
  spot every 120 s (docs/detector.md). Both use seed 0, so every run has the same load profile and the
  leaks and hot spots at the same moments.
- Reaction time and detection latency are measured as in docs/interlock.md and docs/detector.md, on the
  plant's and the grid's own clocks.
- The vPLC and the detector stop 30 s before the plant, so the plant's last leak (31) may not be reset.
  The analysis uses leaks 1 to 30 of each run, and all 15 hot spots.
- Percentiles use the nearest-rank method.

| Run | Where the vPLC and the detector run | WAN delay each way |
| --- | --- | --- |
| edge | edge site | none |
| cloud0 | cloud site | none |
| cloud20 | cloud site | 20 ms +/- 2 ms |
| cloud50 | cloud site | 50 ms +/- 5 ms |

Commands for one run (cloud20; the edge run leaves out `sudo deploy/lab.sh cloud .venv/bin/`, and the
edge and cloud0 runs use `sudo deploy/lab.sh clear` instead of `wan`):

    sudo deploy/lab.sh up
    sudo deploy/lab.sh wan 20 2
    edgelab plant --host 198.18.0.1 --leak-every 60 --duration 1900 \
        --log results/m5/controller-v2/cloud20-plant.csv --events results/m5/controller-v2/cloud20-leaks.csv
    edgelab grid --host 198.18.0.1 --hotspot-every 120 --duration 1900 \
        --events results/m5/controller-v2/cloud20-hotspots.csv
    sudo deploy/lab.sh cloud .venv/bin/edgelab vplc --host 198.18.0.1 --duration 1870 --reconnect 1
    sudo deploy/lab.sh cloud .venv/bin/edgelab detector --host 198.18.0.1 --duration 1870 --reconnect 1

Second round: on the edge laptop on 2026-12-16, at commit 390b7aa. Kernel 7.0.0-48-generic, Python
3.14.4, power profile performance, AC adapter connected, laptop otherwise idle. Raw data:
`results/m5/controller-v2/`, three files per run: the plant state once per second (`RUN-plant.csv`), one
row per leak (`RUN-leaks.csv`) and one row per hot spot (`RUN-hotspots.csv`). Scan and poll timing comes
from the vPLC's and the detector's own summaries at the end of each run.

## Results

Interlock reaction time, leaks 1 to 30:

| Run | min | p50 | p95 | max | mean |
| --- | --- | --- | --- | --- | --- |
| edge | 6.6 | 55.9 | 93.4 | 99.9 | 56.1 |
| cloud0 | 1.3 | 65.9 | 98.0 | 99.9 | 60.7 |
| cloud20 | 39.4 | 99.4 | 132.2 | 137.4 | 95.4 |
| cloud50 | 115.5 | 241.0 | 385.4 | 393.1 | 244.1 |

All times in ms. All 30 leaks in each run tripped the interlock on the leak sensor and stopped the pump.

Control, leaks 1 to 30:

| Run | peak supply, max | peak supply, median |
| --- | --- | --- |
| edge | 38.02 deg C | 36.29 deg C |
| cloud0 | 37.98 deg C | 36.27 deg C |
| cloud20 | 38.02 deg C | 36.32 deg C |
| cloud50 | 37.99 deg C | 36.27 deg C |

Hot spot detection, 15 hot spots per run:

| Run | detected | false alarms | latency min | p50 | max |
| --- | --- | --- | --- | --- | --- |
| edge | 15 | 0 | 7.28 s | 8.62 s | 10.54 s |
| cloud0 | 15 | 0 | 6.84 s | 8.69 s | 10.60 s |
| cloud20 | 15 | 0 | 7.29 s | 8.64 s | 10.55 s |
| cloud50 | 15 | 0 | 7.57 s | 8.81 s | 10.61 s |

Every alarm was in the hot spot's centre cell.

vPLC scans (period 100 ms) and detector polls (period 200 ms):

| Run | vPLC scans | scan time p50 / p99 / max | overruns | skipped slots |
| --- | --- | --- | --- | --- |
| edge | 18700 | 0.765 / 1.023 / 2.905 ms | 0 | 0 |
| cloud0 | 18700 | 0.722 / 1.088 / 7.787 ms | 0 | 0 |
| cloud20 | 18700 | 81.754 / 86.945 / 89.189 ms | 0 | 1 |
| cloud50 | 7106 | 201.711 / 214.864 / 219.628 ms | 7106 | 11595 |

| Run | detector polls | poll time p50 / p99 / max | overruns | skipped slots |
| --- | --- | --- | --- | --- |
| edge | 9350 | 0.788 / 1.037 / 1.426 ms | 0 | 0 |
| cloud0 | 9350 | 0.726 / 0.996 / 1.364 ms | 0 | 0 |
| cloud20 | 9350 | 81.684 / 86.980 / 88.749 ms | 0 | 0 |
| cloud50 | 5735 | 201.769 / 214.625 / 219.190 ms | 3540 | 3615 |

No run lost a connection.

## What the WAN delay costs

- The namespace and the veth pair cost nothing measurable: cloud0 matches edge in every table.
- Each scan is one Modbus read and one write, so it takes two round trips. Behind 20 ms each way a scan
  takes about 82 ms of its 100 ms period. Behind 50 ms it takes about 202 ms, every scan overruns, and
  the vPLC runs every 200 ms instead of every 100 ms.
- Interlock reaction grows with the delay. At the edge it is the wait for the next scan plus about 1 ms,
  never more than one period. At the cloud site the leak sensor state has to cross the WAN to the vPLC and
  the isolation command has to cross back, which sets the minimum (39.4 ms behind 20 ms, 115.5 ms behind
  50 ms), and the slower scan adds up to one scan interval on top. The maximum went from 99.9 ms at the
  edge to 137.4 ms behind 20 ms and 393.1 ms behind 50 ms.
- Control did not change: the peak supply was 37.98 to 38.02 deg C in every run. The coolant loop's time
  constant is about 135 s (docs/tuning.md), so a scan every 200 ms is still fast for it.
- Detection did not change: the hot spot takes seconds to grow, and a new sample arrives once per second.
  Behind 50 ms the detector overran 3540 of its polls, but it still processed every sample (1871, the same
  as the edge run).

On these numbers, the leak interlock belongs at the edge: its reaction time depends directly on the WAN,
and behind 50 ms its task cannot keep its 100 ms period. The PI loop and the thermal detector could run at
a nearby cloud site without measurable loss, as long as the link works. What happens when it does not is
experiment 3 (docs/outage.md).

## The cost of a trip

The peak supply of about 38 deg C is set by the trips and the test schedule, not by the WAN. During a trip
the pump is off for 21.0 to 21.9 s and the rack heat warms the stagnant coolant: 0.0867 K/s on average at
360 kW training load, 1.82 to 1.88 K per trip (leaks 2 to 16 of the edge run). After the reset the PI
opens the facility water valve fully; it was fully open in 92 % of the seconds the loop ran during
training. Fully open at 360 kW the supply falls by about 0.045 K/s, so the 39 s until the next leak are
not quite enough to undo a trip. During training the supply at each trip climbed from 33.65 deg C (leak 2)
and settled near 36.1 deg C, with peaks near 38.0 deg C. That is above the 30-37 deg C band cited in
`coolant.py`. A leak every minute at full load, with no GPU throttling or load shedding in the model, makes
this pessimistic.

## First round: two controller bugs

The first round (2026-12-15, at commit 0e2af3c, raw data in `results/m5/controller-v1/`) ran the same
commands. Reaction and detection matched the second round within the spread expected from 30 random
sensor moments (reaction p50 37.3, 49.1, 83.4 and 212.1 ms; detection p50 8.84, 8.77, 8.71 and 8.93 s).
Control did not:

| Run | peak supply max, first round | second round | valve during training, first round | second round |
| --- | --- | --- | --- | --- |
| edge | 42.36 deg C | 38.02 deg C | 0.588 to 0.605 | 0.571 to 1.000 |
| cloud50 | 48.90 deg C | 37.99 deg C | 0.401 to 0.631 | 0.569 to 1.000 |

The valve figures cover the seconds of training load when the loop was running.

Two bugs caused it:

1. At the operator reset after a trip, the vPLC reset the PI bumplessly to the held valve position and
   the current error. That set the integral so that the output matched the held valve, which removed the
   error built up during the trip. The valve then stayed near its held position (0.588 to 0.605 during
   training in the edge run) instead of opening, and the supply climbed from trip to trip: in the edge run
   the peak rose with every leak during training, to 42.36 deg C. The 42.44 deg C in docs/interlock.md
   came from the same bug.
2. The scan cycle passed the nominal 100 ms period to the PI as dt, even when a scan overran and slots
   were skipped. Behind 50 ms every scan took about 200 ms, so the integral grew at half the real rate,
   and the supply reached 48.90 deg C.

Both were fixed in commit 390b7aa. The PI is no longer reset after a trip or a reconnect: it continues
from its held state, so its first output responds to the error built up during the trip. The scan cycle
passes the real time since the previous scan started as dt. Regression tests cover both: the integral is
unchanged after 10 s tripped, the valve opens by Kp times the error after the reset, the PI continues after
a reconnect, and dt is 0.3 s after a scan that skipped two slots.

## Not covered yet

- No packet loss and no jitter beyond the netem settings above; WAN outages are in docs/outage.md.
- 30 leaks and 15 hot spots per run; the 100-leak and 100-hot-spot runs in docs/interlock.md and
  docs/detector.md give the tighter distributions at the edge.
- The vPLC at the cloud site still runs a 100 ms task. A cloud vPLC would more likely run a longer period
  matched to the WAN, which this experiment did not try.
- The single-machine lab shares one CPU between both sites. Milestone 8 repeats this on two laptops over
  Wi-Fi.
