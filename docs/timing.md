# vPLC scan timing on the edge laptop

How well the vPLC keeps its 100 ms scan schedule when it controls the plant
over Modbus TCP, on an idle laptop and with every CPU busy. Measured on the edge
laptop on 2026-12-08, at commit 6d93700. Raw data, one row per scan:
`results/m2/timing-idle.csv` and `results/m2/timing-stress.csv`.

## Method

- `edgelab plant` and `edgelab vplc` run as two processes on the same laptop
  and talk over 127.0.0.1, port 5020. Each scan is one read of 6 input
  registers and one write of 3 holding registers.
- Scan n is due at start + n x 100 ms (`ScanCycle.run`).
- Lateness: start of the scan minus its due time.
- Scan time: end minus start of read, program and write.
- Overrun: a scan time longer than the 100 ms period.
- Percentiles use the nearest-rank method, so each value is a measured scan.
- Each run is 600 s, 6000 scans.

Conditions:

| Item | Value |
| --- | --- |
| Kernel | 7.0.0-44-generic, CONFIG_HZ=1000 |
| Python | 3.14.4 |
| Logical CPUs | 8 |
| CPU frequency | intel_pstate driver, powersave governor, energy_performance_preference = performance (power profile "performance") |
| Power | AC adapter connected |
| Network | loopback only; USB Ethernet adapter unplugged |

Run A: idle laptop. Run B: `stress-ng --cpu 0` (one CPU-bound worker per
logical CPU, 8 workers, same priority as the plant and the vPLC) running during
the whole vPLC run.

Commands, with the plant already running (`edgelab plant`):

    edgelab vplc --duration 600 --timing results/m2/timing-idle.csv

    stress-ng --cpu 0 --timeout 660s --metrics-brief
    edgelab vplc --duration 600 --timing results/m2/timing-stress.csv

## Results

| Run | Lateness p50 | p95 | p99 | max | Scan time p50 | p95 | p99 | max | Overruns | Skipped slots |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A: idle | 0.239 | 0.256 | 0.270 | 0.304 | 0.817 | 1.014 | 1.079 | 2.012 | 0 | 0 |
| B: 8 CPU workers | 0.035 | 0.047 | 1.030 | 4.029 | 0.954 | 4.045 | 4.413 | 20.028 | 0 | 0 |

All times in ms.

Distribution of scan time (number of scans out of 6000):

| Scan time (ms) | A: idle | B: 8 CPU workers |
| --- | --- | --- |
| 0 to 0.5 | 686 | 0 |
| 0.5 to 1.5 | 5310 | 3701 |
| 1.5 to 2.0 | 3 | 89 |
| 2.0 to 2.5 | 1 | 306 |
| 2.5 to 3.0 | 0 | 35 |
| 3.0 to 3.5 | 0 | 305 |
| 3.5 to 4.0 | 0 | 37 |
| 4.0 to 4.5 | 0 | 1498 |
| 4.5 to 5.0 | 0 | 9 |
| 5 to 10 | 0 | 18 |
| above 10 | 0 | 2 |

Lateness in run B: 5897 scans started less than 0.25 ms late, 81 between 1.00
and 1.25 ms, and 10 more than 1.5 ms.

## Findings

Measured:

- No overruns and no skipped slots in either run. The worst scan used 20 % of
  the 100 ms period.
- Idle: lateness is an offset of about 0.24 ms with a spread of 0.065 ms
  between p50 and max. Scan time is about 1 ms, almost all of it two Modbus
  round trips.
- Under CPU load the median lateness is lower (0.035 ms), but the tail is
  longer: p99 scan time 4.4 ms, max 20 ms.
- Under CPU load, scan times cluster near 2, 3 and 4 ms and near 8 ms instead
  of spreading evenly.
- Control was not affected: in the vPLC status lines of the last 100 s of each
  run, the supply temperature stayed between 34.95 and 34.99 deg C.

Explanations, not yet tested:

- The idle offset and the lower median under load: on an idle laptop the cores
  enter deep sleep states (C-states) between scans, and waking takes time;
  under load no core sleeps. A test would disable deep C-states during an idle
  run and compare.
- The clusters under load: when a CPU-bound worker holds the CPU, the plant or
  the vPLC waits for the scheduler to switch. The EEVDF scheduler's default base
  slice is 0.75 ms x (1 + log2 of the CPU count), 3 ms on 8 CPUs, and with
  CONFIG_HZ=1000 preemption is checked every 1 ms, which fits waits of 1 to 4 ms
  and about 8 ms for two slices in a row.

## Meaning for the project

The coolant loop's time constant is about 135 s (docs/tuning.md), so delays of
up to 20 ms do not affect temperature control at a 100 ms scan. A faster task
on a busy node, for example a 10 ms interlock, would have overrun twice in run
B (2 scans above 10 ms) and used 40 to 45 % of its period in 1498 scans.
Milestone 6 (co-existence) repeats run B with the allocator giving the vPLC
guaranteed CPU and compares the tail with these results.

These runs used the plant model before the heat exchanger cap (commit
2bf469c). The cap only changes the plant above 80 % valve opening and does not
change the timing measurement.
