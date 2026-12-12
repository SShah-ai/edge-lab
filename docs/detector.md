# Thermal anomaly detector

Finds local hot spots in the rack inlet air temperature grid: 4 racks x 8
sensors on the front doors, one sample per second. Code:
`src/edgelab/detector/thermal.py` (algorithm), `src/edgelab/detector/runner.py`
(`edgelab detector`), `src/edgelab/plant/inlet_grid.py` (grid model) and
`src/edgelab/plant/grid_server.py` (`edgelab grid`).

## Grid model

Each reading is room supply air plus room drift, a height gradient, a fixed
sensor offset, the hot spot's excess where there is one, and fresh noise.
Synthetic values chosen for the simulation (`InletGridParams`):

| Item | Value |
| --- | --- |
| room supply air | 22.0 deg C (inside the 18-27 deg C recommended range of the ASHRAE TC 9.9 thermal guidelines) |
| height gradient | +0.3 K per sensor position upwards |
| sensor offset | fixed per cell, uniform in +/-0.3 K |
| noise | Gaussian, sigma 0.15 K, every sample |
| room drift | whole room, +/-1.0 K sine, 20 min period |
| hot spot | random cell; 0 to 4 K linear rise over 30 s, then held; direct neighbours get half |

## Algorithm

1. Warm-up: the mean of each cell over the first 60 samples is its baseline.
2. Residual: reading minus baseline. This removes the gradient and the sensor
   offsets.
3. Subtract the median residual of all 32 cells. This removes changes that
   move the whole room, such as the drift.
4. Score: the result divided by 1.4826 x the median absolute deviation (MAD),
   with a 0.1 K floor. For normally distributed noise 1.4826 x MAD estimates
   the standard deviation, and a few hot cells cannot inflate it.
5. Alarm when a cell's score stays above 4 for 3 consecutive samples, or at
   once when a reading is above 27 deg C (backstop). Only warm deviations count.

The 4, the 3 and the 60 are tuning values chosen for the simulation
(`DetectorParams`). Single noisy samples do exceed a score of 4; the three
sample confirmation is what keeps them from raising alarms.

## Method

- `edgelab grid --hotspot-every 120` starts a hot spot in a random cell once
  every 120 s, at a random moment inside a 10 s window, and clears it 60 s
  later. Each period has 60 s without a hot spot, where any alarm is false.
- `edgelab detector` reads all 33 registers (32 cells and a sample counter) in
  one request every 200 ms, runs the algorithm once per new sample, and writes
  the alarm cell back to the grid.
- Detection latency: from the moment the hot spot started to the moment the
  detector's alarm for a cell in the hot spot arrived at the grid. The grid
  records both on its own clock.
- A false alarm: an alarm in a cell outside the current hot spot, or while no
  hot spot is active.

Run: 100 hot spots, about 3 h 22 min, on the edge laptop on 2026-12-12, at
commit 119e480. Same conditions as docs/timing.md: kernel 7.0.0-44-generic,
Python 3.14.4, power profile performance, AC adapter connected, loopback only,
laptop otherwise idle. Seed 0.

    edgelab grid --hotspot-every 120 --duration 12090 --events results/m3/hotspots.csv
    edgelab detector --duration 12080

Raw data: `results/m3/hotspots.csv`, one row per hot spot (and one per false
alarm, of which there were none).

## Results

100 hot spots, all 32 cells used at least once. All 100 were detected, all
of them in the hot spot's centre cell. No false alarms: none in the 100
hot-spot-free minutes, and none in a wrong cell during a hot spot.

| | min | p50 | p95 | p99 | max | mean |
| --- | --- | --- | --- | --- | --- | --- |
| detection latency (s) | 5.76 | 8.37 | 10.53 | 11.33 | 11.74 | 8.41 |
| hot spot excess at the alarm (K) | 0.767 | 1.116 | 1.403 | 1.511 | 1.565 | 1.121 |

Detection latency distribution (number of hot spots out of 100):

| s | 5-6 | 6-7 | 7-8 | 8-9 | 9-10 | 10-11 | 11-12 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| hot spots | 3 | 14 | 20 | 32 | 18 | 11 | 2 |

- The hot spot rises at 4 K / 30 s = 0.133 K/s, so latency and excess at the
  alarm move together: a median of 8.37 s matches a median excess of 1.12 K.
  The detector raised its alarm when the hot spot had reached about a quarter
  of its full size.
- The latency did not depend on the sensor's height or the rack: the medians
  per sensor position ranged from 7.7 to 9.2 s, and per rack from 8.0 to
  8.9 s, with 10 to 28 hot spots in each group.
- All 100 alarms arrived 32.6 to 33.3 ms after a whole second of the grid's
  clock, while the hot spot starts were spread over the whole second. The
  1 s sampling and the 200 ms polling run on the same machine clock and keep
  a fixed phase, so the wait for the detector to see a new sample was the
  same in every case. In this run that part was about 33 ms; in another run it
  can be anything from 0 to 200 ms. Against latencies of 6 to 12 s it is small.
- The detector's own timing: 60388 polls, no overruns, no skipped slots,
  poll time p99 1.10 ms, max 3.56 ms; lateness p99 0.28 ms.

## Not covered yet

- No measurement of the tuning trade-off: a lower threshold or fewer
  confirmation samples should detect earlier and raise more false alarms.
- One hot spot at a time; no hot spots during the warm-up; no sensor faults
  (stuck or failed sensors).
- The CSV does not record which rule raised each alarm (score or backstop);
  only the detector's terminal output shows it.
- The baseline is learned once. A slow change that is not shared by the whole
  room (for example one rack's load rising for hours) would show up as a hot
  spot.

## Meaning for the project

Detection latency is set by the hot spot's rise rate and the three-sample
confirmation, not by computing: a whole poll, both Modbus requests and the
algorithm, took at most 3.6 ms. Experiment 1 runs the detector on the cloud
site, where every poll crosses the emulated WAN. With 1 s samples and 6 to
12 s latencies, we expect a WAN round trip of tens of milliseconds to change
these results little; experiment 1 will measure it, and the WAN outage
experiment will show what happens when the link is cut.
