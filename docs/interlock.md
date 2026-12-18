# Leak interlock

A protection function in the vPLC, separate from the PI loop. It trips when the
leak sensor is wet or the expansion tank level falls below low-low (50 %).
A trip stops the pump, closes the rack-side isolation valve and turns the alarm
beacon on. It latches: it stays tripped until both trip conditions are gone and
the operator presses the reset button. While tripped, the PI is held; after the
reset it continues from its held state. Code: `src/edgelab/vplc/interlock.py`.

The facility water valve is not part of the trip. A leak on the rack side does
not pass through it, and its own fail-safe (fail open when the vPLC heartbeat
stops, docs/modbus.md) stays unchanged. Without a vPLC, the isolation valve and
the pump keep their last command.

## Signals

| Register | Bits | Meaning |
| --- | --- | --- |
| input 6 | | expansion tank level, % x 100 |
| input 7 | 0 leak sensor wet, 1 isolation valve closed, 2 pump running, 3 reset button pressed | status |
| holding 1 | | pump command; 0 stops the pump |
| holding 3 | 0 close isolation valve, 1 alarm beacon | interlock command |

Synthetic values chosen for the simulation (`src/edgelab/plant/coolant.py`,
`src/edgelab/vplc/interlock.py`): 50 L expansion tank at 80 %, leak rate
0.1 kg/s while coolant flows, sensor delay 3 s, low-low level 50 %.

## Method

- `edgelab plant --leak-every 60` runs a simulated operator: a leak starts every
  60 s, is repaired 20 s later (sensor dry, tank refilled), and the operator
  presses reset 25 s after the leak started, for 1 s.
- The leak sensor turns wet 3 s after the leak starts plus a random extra
  delay, uniform in [0, 1 s), seeded. The sensor state is evaluated on the
  plant's wall clock at each Modbus read. Without the random part, the plant's
  and the vPLC's 100 ms grids keep a fixed phase, and every leak measures the
  same reaction time (two test leaks measured 1.4 and 1.5 ms).
- Reaction time: from the moment the sensor turns wet to the moment the
  isolation command arrives at the plant. The plant records both on its own
  clock, so no clock synchronisation is needed.
- The vPLC scans every 100 ms and reads all inputs in one request.

Run: 100 leak cycles, about 101 minutes, on the edge laptop on 2026-12-11/12, at
commit 1c59a80. Same conditions as docs/timing.md: kernel 7.0.0-44-generic,
Python 3.14.4, power profile performance, AC adapter connected, loopback only,
laptop otherwise idle. The default load scenario repeated underneath, so leaks
happened at idle, training and inference load.

    edgelab plant --leak-every 60 --duration 6040 --events results/m3/leaks.csv
    edgelab vplc --duration 6030

Raw data: `results/m3/leaks.csv`, one row per cycle.

## Results

All 100 leaks tripped the interlock on the leak sensor: each leak ran at most
about 4 s before isolation and lost about 0.4 L, far from the low-low level.
All 100 isolation commands also stopped the pump, and all 100 loops reopened
after the reset.

| Reaction time (ms) | min | p50 | p95 | p99 | max | mean |
| --- | --- | --- | --- | --- | --- | --- |
| 100 leaks | 1.911 | 44.068 | 89.064 | 97.360 | 98.840 | 46.93 |

Distribution (number of leaks out of 100):

| ms | 0-10 | 10-20 | 20-30 | 30-40 | 40-50 | 50-60 | 60-70 | 70-80 | 80-90 | 90-100 | 100+ |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| leaks | 5 | 11 | 17 | 10 | 16 | 9 | 8 | 7 | 12 | 5 | 0 |

- Every isolation command arrived 43.4 to 44.0 ms after a whole 100 ms of the
  plant clock: the vPLC's scan grid. The sensor moments were random, so the
  reaction time is the wait until the next scan reads the sensor, plus the
  read, the program and the write.
- That predicts a reaction time spread evenly between about 1 and 101 ms with
  a mean near 51 ms. The measured range (1.9 to 98.8 ms) and the spread across
  the 10 ms bands match that; the mean (46.9 ms) is within the random variation
  expected from 100 samples (standard error about 2.9 ms). No reaction took
  longer than one scan period.
- The vPLC's own timing during the run: 60300 scans, no overruns, no skipped
  slots, scan time p99 1.07 ms, max 3.3 ms; lateness p99 0.28 ms.

## Cost of a trip

Each trip keeps the loop isolated for 21 to 22 s. With no flow, the rack heat
warms the coolant: 0.0867 K/s on average at 360 kW training load, 1.82 to
1.88 K per trip. After the reset the PI opens the facility water valve fully,
and at 360 kW the supply then falls by about 0.045 K/s, so in the 39 s before
the next leak it cannot quite return to 35 deg C. With a leak every 60 s at
training load, the peak supply settled near 38.0 deg C (38.02 deg C at most).
That is above the 30-37 deg C band cited in `coolant.py`. Measured in
experiment 1 with the corrected controller (docs/edge-vs-cloud.md,
`results/m5/controller-v2/edge-plant.csv`).

The 100-leak run above used a controller that reset the PI after each trip.
That reset removed the error built up during the trip, and the peak supply
climbed to 42.44 deg C in cycle 49. It was a bug, fixed in commit 390b7aa and
described in docs/edge-vs-cloud.md. The reaction times above do not depend on
it: the interlock runs before the PI.

The schedule (a leak every minute) and the model (no GPU throttling or load
shedding) make this pessimistic. It shows why a real leak trip needs a
matching action on the IT side.

## Not covered yet

- The tank level low-low trip is tested in unit tests only; this run tripped on
  the sensor every time. `--leak-sensor-fault` disables the sensor; a run that
  trips on level needs a leak that lasts longer than about 150 s, for example
  `--leak-every 300 --leak-repair 200 --leak-reset 210`.
- Valve travel time is not modelled: the isolation valve closes in the plant
  step after the command arrives.
- No load shedding on a trip.
- The vPLC does not compare the isolation and pump feedback bits with its
  commands.

## Meaning for the project

At the edge, the reaction time is set by the scan period: up to one period
plus about 1 ms. Behind an emulated WAN the reaction time grows with the delay
(docs/edge-vs-cloud.md), and during a WAN outage a vPLC at the cloud site does
not isolate a leak at all (docs/outage.md).
