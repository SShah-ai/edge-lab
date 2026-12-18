# Raw versus feature bandwidth over the bridge

How many bytes cross the link from the edge to the cloud when the edge sends
only vibration features, and when it also sends the raw samples. On the
laptops the link is the MQTT bridge from the edge broker to the cloud broker;
in milestone 5 the same bridge runs over an emulated WAN.

## Setup

- Three vibration sensors (`edgelab vibration`): the CDU pump and two fan
  walls, all healthy. Each publishes one raw block per second to the edge
  broker: 10 000 int16 samples plus an 18-byte header, 20 018 bytes, QoS 0.
  Signal model and synthetic values: `src/edgelab/plant/vibration.py`.
- Edge analytics (`edgelab vibanalytics`): one FFT per block (Hann window,
  1 Hz resolution) and one JSON features message per block, QoS 1: RMS, 1x
  and 2x amplitudes, RMS in four frequency bands, the three largest peaks.
- Two Mosquitto 2.0.22 brokers on the edge laptop (configs in
  `deploy/mosquitto/`). The edge broker bridges to the cloud broker.
  Ubuntu's AppArmor profile for Mosquitto reads configuration only from
  files directly in `/etc/mosquitto`, so the configs are installed there as
  copies (see the comments at the top of each file).
- On the cloud broker: the historian (`edgelab historian`, SQLite) and the
  meter (`edgelab mqttmeter`). The meter reads the cloud broker's own counter
  `$SYS/broker/bytes/received` and adds up payload sizes per topic, in windows
  that start and end at counter updates (`src/edgelab/cloud/meter.py`).

| Run | Edge broker config | Bridge forwards |
| --- | --- | --- |
| A | `edge.conf` | features only (the design) |
| B | `edge-raw.conf` | features and raw blocks (for comparison) |

Both runs: 1800 s of sensor data, 60 s meter windows, on the edge laptop on
2026-12-12, at commit c0545fa. Same conditions as docs/timing.md: kernel
7.0.0-44-generic, Python 3.14.4, power profile performance, AC adapter
connected, loopback only, laptop otherwise idle. Commands (run B uses
`edgelab-edge-raw.conf` and `bandwidth-raw.csv`):

    mosquitto -c /etc/mosquitto/edgelab-cloud.conf
    mosquitto -c /etc/mosquitto/edgelab-edge.conf
    edgelab mqttmeter --interval 60 --duration 1870 --csv results/m4/bandwidth-features.csv
    edgelab historian --db run-a.db --duration 1850
    edgelab vibanalytics --duration 1830
    edgelab vibration --duration 1800

Raw data: `results/m4/bandwidth-features.csv` and `results/m4/bandwidth-raw.csv`,
one row per window.

## Results

The figures below use the 29 full windows of each run (60 s each, 180
features messages each, 1740 s in total). The first and last windows also
contain time before the sensors started and after they stopped.

| | Run A: features only | Run B: features and raw |
| --- | --- | --- |
| bytes received by the cloud broker | 632.3 B/s (5.06 kbit/s) | 60 783 B/s (486 kbit/s) |
| lowest and highest 60 s window | 624.8 and 636.2 B/s | 60 718 and 60 844 B/s |
| feature payload | 505.2 B/s | 505.2 B/s |
| raw payload | 0 | 60 054 B/s |
| per day, at this rate | 54.6 MB | 5.25 GB |

- Sending features instead of raw blocks cut the traffic into the cloud by a
  factor of 96 (60 783 / 632.3). On payload alone the factor is 119
  (60 054 / 505.2), the figure `edgelab vibanalytics` printed at the end of
  each run (119 : 1).
- MQTT adds a cost per message on top of the payload. In run A it was 42.4
  bytes per features message (168.4 bytes of payload on average): the
  32-character topic, the MQTT header, the packet identifier QoS 1 needs, and
  the historian's acknowledgement back to the broker. In run B the raw
  messages, with a shorter topic and no acknowledgement at QoS 0, cost about
  32 bytes each. For small feature messages this overhead is a fifth of the
  traffic; for 20 kB raw blocks it is 0.2 %.
- The feature rate rose in two small steps, from about 625 to 630 B/s after
  the first two minutes and to about 636 B/s after the first 1000 s. Those
  are the moments when the block sequence number and the block time in each
  JSON message gain a digit (100 and 1000), two bytes more per message.
- Every message arrived: in each run the historian stored 5400 rows (1800
  blocks x 3 sensors), and the analytics analysed 5400 blocks with no
  rejected messages.
- The edge analytics needed 0.43 ms (run A) and 0.40 ms (run B) per block on
  average over each run (0.04 % of the 1 s block time), after a slower start
  of 1.7 to 1.9 ms per block in the first 30 blocks.

## What the numbers mean

The raw stream of just three sensors needs about 0.5 Mbit/s continuously,
5 GB per day; at the same rate per sensor, 100 sensors would need about
16 Mbit/s for raw vibration data alone. The features need about 5 kbit/s for
the same three machines. What is lost is the waveform itself: the cloud can
trend and compare features, but cannot run a new analysis on old raw data.
In this lab the edge does not store raw blocks; a real installation would keep
a buffer of them at the edge and send raw data on request.

## Not covered yet

- No WAN in between: the brokers share one laptop. Milestone 5 adds netem
  delay and outages to this bridge (docs/edge-vs-cloud.md, docs/outage.md).
- Compression of raw blocks (for example sending only changes, or a lossless
  compressor) was not tried; it would narrow the gap, at a CPU cost at the
  edge.
- MQTT keepalives and the meter's own subscriptions are included in the
  counter; they are small next to these rates and were not separated.
