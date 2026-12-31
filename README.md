# edge-lab

A testbed for the facility edge of a liquid-cooled AI data hall. It splits cooling control and
monitoring between an edge site next to the hall and a cloud site. Then it measures what the split
costs in latency and bandwidth, and what happens when the link between the sites fails.

Everything runs on two laptops. The plant, the sensors and the data hall are simulated. The data hall is
generic and built from public sources. Each physical constant in the code cites a source or is marked as
a synthetic value chosen for the simulation.

## Architecture

```
 edge site                                          cloud site
 ---------                                          ----------
 coolant loop plant --Modbus TCP-- vPLC
   (CDU, pump, valves,             (PI control,
    tank, leak events)              leak interlock)
 rack inlet grid ------Modbus TCP-- thermal detector
 vibration sensors --MQTT-- edge broker ==bridge==> cloud broker --> historian (SQLite)
                              |      features only       |
                         vibration analytics         bandwidth meter
                         (FFT, features)
                                   <---- emulated WAN (netem) ---->
```

- **Two sites, one k3s cluster.** A wired laptop is the cloud site and runs the control plane. A Wi-Fi
  laptop is the edge site. The cluster is planned for milestone 7. Until then the sites run as a
  single-machine lab (below).
- **Plant to vPLC over Modbus TCP.** The vPLC scans every 100 ms: one read, the program, one write. Both
  sides send a heartbeat. The facility water valve fails open when the vPLC heartbeat stops for 2 s.
- **vPLC.** PI control of the coolant supply temperature, tuned with the lambda method. A latching leak
  interlock runs before the PI each scan. It stops the pump and closes the rack isolation valve on a wet
  leak sensor or a low tank level. The PI is held while the interlock is tripped.
- **Thermal detector.** Finds hot spots in a 4 x 8 grid of rack inlet sensors. It compares each sensor
  with its own baseline and with the rest of the room, using a median-based score.
- **Vibration analytics.** An FFT of each raw block at the edge. Only the features (RMS, 1x and 2x
  amplitudes, band RMS, peaks) cross the bridge to the cloud. The raw blocks stay at the edge.
- **MQTT.** One Mosquitto broker per site. The edge broker bridges features to the cloud broker at QoS 1,
  with a persistent session, so features queue while the link is down.
- **Cloud.** A historian stores the features in SQLite. A meter counts the bytes that reach the cloud
  broker. Cloud copies of the vPLC and the detector are used to compare control from the edge with
  control from the cloud.

More detail: [docs/design.md](docs/design.md).

## Single-machine lab

`deploy/lab.sh` builds both sites on one laptop. The normal system is the edge site. A network
namespace is the cloud site. A veth pair connects them, with addresses from 198.18.0.0/15, the range
set aside for network benchmarks. `tc netem` on both ends of the veth pair adds delay and jitter, or
drops every packet to simulate an outage. The script touches no other interface, route or firewall
rule. `down` removes everything that `up` created.

## Status

| Milestone | State |
| --- | --- |
| 1. Package skeleton, one `edgelab` command, tests | done |
| 2. Plant simulator, vPLC with scan cycle and PI control, scan timing | done |
| 3. Leak interlock and thermal detector, reaction and detection latency | done |
| 4. MQTT path: vibration sensors, FFT features, bridge, historian, bandwidth | done |
| 5. Single-machine lab with emulated WAN, edge versus cloud, WAN outages | done |
| 6. Latency-aware CPU allocator, co-existence of critical and non-critical work | done |
| 7. Two-laptop k3s cluster with Ansible | next |
| 8. Kubernetes manifests, allocator Kubernetes backend, experiments on the cluster | planned |
| 9. Runbooks and notes on running the manifests on StarlingX | planned |

Milestone 5: the lab script, reconnects after a lost link, experiment 1 (edge versus cloud control) and
experiment 3 (WAN outages). The first round of experiment 1 showed two controller bugs. After a trip, the PI
restarted from a reset that hid the control error. When scans overran, the PI integrated with the nominal
period instead of the real one. Both are fixed, and the second round ran with the corrected controller.

Milestone 6: a placement planner (`edgelab place`), a CPU allocator (`edgelab allocate`) and experiment 4
(co-existence). In the first round a fixed CPU cap met the latency target. That was an artefact: the quota
period equalled the scan period. With a different period the same cap failed. Real-time priority protected
the critical tasks; CPU quotas did not.

## Results

Measured on the edge laptop. The edge versus cloud row uses the single-machine lab with emulated WAN delay;
the other rows have everything on one machine and no WAN in between. Each document describes the method
and the conditions of its runs.

| Measurement | Result | Source |
| --- | --- | --- |
| PI control, lambda 25 s, offline simulation of a 2040 s load scenario | max error 0.880 K, rms error 0.247 K | [docs/tuning.md](docs/tuning.md) |
| vPLC scan time, idle laptop, 6000 scans | p99 1.079 ms, max 2.012 ms, 0 overruns | [docs/timing.md](docs/timing.md) |
| vPLC scan time, 8 CPU-bound workers, 6000 scans | p99 4.413 ms, max 20.028 ms, 0 overruns | [docs/timing.md](docs/timing.md) |
| Leak interlock reaction time, 100 leaks | p50 44.068 ms, p99 97.360 ms, max 98.840 ms; all 100 isolated | [docs/interlock.md](docs/interlock.md) |
| Hot spot detection latency, 100 hot spots | p50 8.37 s, max 11.74 s; 100 of 100 detected, 0 false alarms | [docs/detector.md](docs/detector.md) |
| Bytes into the cloud broker, 3 vibration sensors | features only 632.3 B/s, features and raw 60 783 B/s, a factor of 96 | [docs/bandwidth.md](docs/bandwidth.md) |
| vPLC and detector at the edge, then in the cloud behind 0, 20 and 50 ms each way, 30 leaks and 15 hot spots per run | interlock reaction max 99.9, 99.9, 137.4 and 393.1 ms; peak supply 37.98 to 38.02 °C and 15 of 15 hot spots detected in every run | [docs/edge-vs-cloud.md](docs/edge-vs-cloud.md) |
| WAN cut of 60, 300 and 600 s; MQTT bridge with default Mosquitto queue (1000 messages) | edge vPLC isolated all 16 leaks during the cuts; bridge lost 0, 0 and 814 features messages; a cloud vPLC isolated 0 of 1 leak during a 60 s cut | [docs/outage.md](docs/outage.md) |
| 8 CPU-bound workers next to the vPLC and detector; target p95 of 2 ms, 120 windows of 5 s per run | vPLC windows missed: 106 with no control, 118 with a 4 CPU cap, 50 with the allocator, 0 with real-time priority; analytics throughput 100 %, 71 %, 15 % and 101 % | [docs/coexistence.md](docs/coexistence.md) |

The interlock reaction time is set by the 100 ms scan period: the wait until the next scan reads the
sensor, plus about 1 ms for the read, program and write. The detection latency is set by how fast the hot
spot grows and by the three-sample confirmation, not by computing time. The raw data is in `results/`.

## Install and run

Needs Python 3.12 or newer and Linux. On Ubuntu, install `python3-venv` (or `python3.14-venv`) first.

```bash
git clone https://github.com/SShah-ai/edge-lab.git
cd edge-lab
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

Run the tests:

```bash
.venv/bin/python -m pytest -q
```

Run the plant and the vPLC together, faster than real time, and print the control error:

```bash
.venv/bin/edgelab sim
```

Run the plant and the vPLC as two processes over Modbus TCP (two terminals, Ctrl+C to stop):

```bash
.venv/bin/edgelab plant
```
```bash
.venv/bin/edgelab vplc
```

`edgelab --help` lists every command, and `edgelab COMMAND --help` lists its options. The MQTT path needs
Mosquitto. The broker configs are in `deploy/mosquitto/`, and the commands for a full run are in
[docs/bandwidth.md](docs/bandwidth.md).

The lab needs root for the namespace and netem:

```bash
sudo deploy/lab.sh up
sudo deploy/lab.sh wan 20 2
sudo deploy/lab.sh cloud .venv/bin/edgelab vplc --host 198.18.0.1
sudo deploy/lab.sh down
```

With the lab up, start the plant with `--host 198.18.0.1` so the cloud site can reach it. `wan 20 2`
delays each direction by 20 ms, plus or minus 2 ms. `cloud` runs a command at the cloud site as your
own user. `cut` drops every packet, and `clear` removes delay and loss.

## Layout

| Path | Contents |
| --- | --- |
| `src/edgelab/plant/` | coolant loop, inlet grid and vibration simulators and their servers |
| `src/edgelab/vplc/` | scan cycle, PI, leak interlock, Modbus I/O, reconnects |
| `src/edgelab/detector/` | thermal and vibration detectors |
| `src/edgelab/cloud/` | historian and bandwidth meter |
| `src/edgelab/allocator/` | placement planner and CPU allocator |
| `deploy/` | lab script, Mosquitto configs and a placement example |
| `docs/` | design and one document per measurement |
| `results/` | raw CSV data from the runs |
| `tests/` | pytest suite |

## License

MIT, see [LICENSE](LICENSE).
