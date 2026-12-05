# PI tuning of the coolant loop

Plant: one CDU, 400 kW design load, 1000 L loop, 32 deg C facility water
(constants and sources in `src/edgelab/plant/coolant.py`). Setpoint 35 deg C.
Tuning: lambda (IMC) method at the design operating point, K = -21.1 K per full
valve stroke, tau = 135 s. Default scenario: idle, training, inference, idle
(2040 s). Measured with `edgelab sim` on the edge laptop, 2026-12-05.

| lambda (s) | max error (K) | rms error (K) | outside +/-0.5 K (%) | valve travel (strokes) |
| --- | --- | --- | --- | --- |
| 15 | 0.581 | 0.160 | 2.7 | 3.67 |
| 30 | 1.010 | 0.287 | 11.2 | 2.17 |
| 60 | 1.643 | 0.504 | 18.6 | 1.30 |
| 120 | 2.511 | 0.868 | 29.4 | 0.83 |
| 240 | 3.652 | 1.444 | 48.3 | 0.57 |

Max error between 20 and 30 s, seeds 0 to 4 (identical for every seed):

| lambda (s) | 20 | 22 | 24 | 26 | 28 | 29 | 30 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| max error (K) | 0.737 | 0.795 | 0.852 | 0.907 | 0.960 | 0.986 | 1.010 |

The worst error comes from the idle-to-training load step, which is the same in
every scenario; random inference bursts are smaller and mostly absorbed by the
coolant's thermal mass.

Requirement: max error under 1 K with the least valve travel. Chosen: lambda =
25 s (measured: max error 0.880 K, rms 0.247 K, 9.0 % outside +/-0.5 K, 2.49 valve strokes), which keeps a margin below 1 K for sensor noise and measurement delay
that the model does not include yet. No delay or noise is modelled in these
runs; revisit after the WAN experiments.
