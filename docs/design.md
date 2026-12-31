# Design

Edge and cloud testbed for the facility edge of a liquid-cooled AI data hall. Two laptops act as two
sites: an edge site next to the hall and a cloud site that monitors many sites. The edge site runs cooling
control, safety interlocks and local analytics; the cloud site runs central monitoring.

The project was first meant to run on StarlingX and later ran on OpenStack. StarlingX needs more hardware
than these laptops have, so this version uses k3s (see the StarlingX section below).

The data hall is generic and built only from public knowledge. Every physical constant in a simulation
cites a public source or is labelled as a synthetic value chosen for the simulation. All results in this
repository come from runs on the two laptops described below.

## The two sites

| | Laptop 1: cloud site | Laptop 2: edge site |
| --- | --- | --- |
| Model | Dell Latitude 7490 | Dell Latitude 7420 |
| CPU | Intel Core i5-8350U, 4 cores / 8 threads | Intel Core i7-1185G7, 4 cores / 8 threads |
| RAM | 7.1 GiB total, about 4.4 GiB available with the desktop running | 30 GiB total, about 27 GiB available |
| OS | Ubuntu 26.04.1 LTS | Ubuntu 26.04.1 LTS |
| Python | 3.14.4 | 3.14.4 |
| Network | Ethernet to the home router; Wi-Fi off | Wi-Fi only; a USB Ethernet adapter is present but unused |
| Runs | k3s server (control plane), cloud MQTT broker, historian, cloud copies of critical services | k3s agent, edge MQTT broker, vPLC, detectors, edge analytics, device simulators, allocator |

Each results document records the kernel version and other conditions of its runs.

Roles: the wired laptop holds the control plane, so a Wi-Fi drop cannot stall the cluster; the other has
the memory for the busiest site. The edge laptop is also the development machine.

Notes that follow from the hardware:

- The path between the sites is one Wi-Fi hop (edge to router) plus Ethernet (router to cloud). Its
  baseline round-trip time is measured before adding netem and reported next to every two-laptop result.
  The USB Ethernet adapter stays unplugged during measurements, or the wired route would replace Wi-Fi.
- The edge CPU is newer and faster per core than the cloud CPU. Processing time is measured on each site,
  never assumed equal.
- The cloud laptop has little spare memory, so every pod there gets a memory limit.
- Both CPUs have 2 threads per physical core. A critical pod that gets its own core gets both threads of
  that core.
- The package requires Python 3.12 or newer. A fresh Ubuntu machine needs `python3.14-venv` before
  `python3 -m venv` works.

## Architecture

Purdue model mapping: the simulated plant is level 0, the vPLC level 1, alarms and dashboards level 2,
edge analytics and the historian level 3, the cloud site levels 4 and 5.

- **Devices** (simulated, on the edge laptop). Each device timestamps events on its own clock, so the
  laptops never need synchronised clocks.
  - Coolant loop plant (`edgelab plant`): GPU rack heat load following a synthetic AI workload profile
    (idle, steady training, bursty inference), a coolant distribution unit (CDU) with pump and valve,
    coolant temperature and flow dynamics, an expansion tank, and injectable leak events. Serves its
    sensors and actuators over Modbus TCP.
  - Rack inlet temperature grid (`edgelab grid`): 4 racks x 8 sensors, one sample per second, with
    injectable hot spots. Served over Modbus TCP.
  - Vibration sensors on the CDU pump and two fan walls (`edgelab vibration`): 10 kHz, with injectable
    imbalance, misalignment and bearing fault signatures. Publish raw blocks over MQTT.
- **Edge**:
  - vPLC (`edgelab vplc`, critical): fixed 100 ms scan cycle; PI control of the coolant supply
    temperature through the facility water valve; a latching leak interlock that trips on a leak sensor
    or a low expansion tank level, stops the pump, closes the rack-side isolation valve and raises an
    alarm. Targets: scan deadline and interlock reaction time.
  - Thermal anomaly detector (`edgelab detector`, critical): finds hot spots in the inlet grid with a
    robust spatial score. Target: detection latency.
  - Vibration analytics (`edgelab vibanalytics`, non-critical): FFT at the edge; publishes features (RMS,
    1x and 2x amplitudes, band RMS, dominant peaks) over MQTT. Raw samples stay at the edge because they
    are too heavy for the uplink.
  - Mosquitto broker, bridged to the cloud broker. The bridge forwards only the features.
- **Cloud**: Mosquitto broker; historian (`edgelab historian`, SQLite); a bandwidth meter
  (`edgelab mqttmeter`); cloud copies of the vPLC and the thermal detector, used to compare edge processing
  with cloud processing.
- **WAN**: `tc netem` adds delay and jitter to the traffic between the sites (for example 20 ms each way,
  plus or minus 2 ms) to stand in for a regional cloud, and can cut the link for outage tests. On one
  machine, `deploy/lab.sh` builds the two sites from a network namespace and a veth pair.
- **Resource allocator** (`edgelab place`, `edgelab allocate`; the Kubernetes backend is planned):
  1. Placement: critical workloads first. A site is feasible when network round trip plus processing time
     fits inside the workload's latency target (SLO). Prefer the cloud when it meets the target, and
     respect each site's CPU and uplink bandwidth.
  2. Runtime control: a feedback loop every 0.5 to 1 s reads the critical services' p95 latency from their
     Prometheus `/metrics` histograms. Above 80% of the SLO it halves the CPU allowed to non-critical work
     and waits for a full window of new scans; otherwise it gives back 0.1 CPU per step (additive increase,
     multiplicative decrease, as in TCP).
  3. Backends: in-place pod resize for Kubernetes (the `resize` subresource, stable since Kubernetes 1.35),
     and Linux cgroups for the single-machine version.
- **Kubernetes mechanics** (planned): PriorityClasses for critical and non-critical work, Guaranteed QoS
  for critical pods, and optionally the static CPU manager on the edge node so critical pods get their own
  cores.

## Design choices

Each choice is explained in more detail in the document named next to it.

- **Plant model**: one lumped coolant temperature, forward Euler at 100 ms; the heat exchanger's duty is
  capped at the coolant's capacity rate, so the supply never falls below the facility water temperature
  (`src/edgelab/plant/coolant.py`).
- **PI tuning**: lambda (IMC) tuning at the design operating point; lambda = 25 s, chosen from measured
  runs for a maximum error under 1 K with the least valve travel (`docs/tuning.md`).
- **Modbus TCP between devices and vPLC**: one read and one write per scan, fixed-point registers, a
  heartbeat in each direction; the facility water valve fails open when the vPLC heartbeat stops for 2 s
  (`docs/modbus.md`).
- **Scan timing**: scans run on a fixed time grid; a scan that overruns skips the missed slots; the program
  gets the real time since the previous scan, so the controller integrates correctly when slots are
  skipped (`docs/timing.md`).
- **Leak interlock**: separate from control, runs before the PI each scan, latches until the trip
  conditions are gone and the operator presses reset; the PI is held during a trip and continues from its
  held state after the reset (`docs/interlock.md`).
- **Event timing in measurements**: leak sensor and hot spot moments are randomised and recorded on the
  device's own clock, so measured reaction times are not locked to the phase between two periodic loops
  (`docs/interlock.md`, `docs/detector.md`).
- **Thermal detector**: each cell against its own learned baseline, then against the median of all cells,
  scored with the median absolute deviation; an alarm needs three consecutive samples above the threshold,
  plus an absolute backstop (`docs/detector.md`).
- **MQTT**: raw vibration blocks at QoS 0 on the edge broker only; features at QoS 1 across the bridge,
  with a persistent bridge session so features are queued while the link is down (`docs/bandwidth.md`).
- **Reconnects**: the vPLC and the detector retry a lost Modbus connection and resume; a latched trip stays
  latched through an outage.

## Experiments

1. Edge versus cloud control: run the vPLC and the thermal detector at each site under emulated WAN delay.
   Measure scan deadline misses, control error, interlock reaction time and detection latency. Report what
   is measured, including if the cooling loop turns out insensitive to WAN delay.
2. Bandwidth: bytes over the WAN for raw vibration data versus edge-computed features
   (`docs/bandwidth.md`).
3. Autonomy: cut the WAN link for a set time. The edge must keep controlling; measure what the MQTT bridge
   queues, loses and resends when the link returns.
4. Co-existence: critical services sharing CPU with analytics under no control, a fixed CPU cap, the
   allocator, and real-time priority (`docs/coexistence.md`).

## StarlingX

StarlingX is not installed; its hardware requirements are above these laptops. The cluster runs k3s, with
the cloud and edge laptops in the roles of a StarlingX System Controller and a subcloud. Manifests use only
standard Kubernetes objects so they carry over. The README will say plainly what ran (k3s) and list what
would differ on StarlingX (installation, its Kubernetes version and whether in-place pod resize is
available, Distributed Cloud management), taken from StarlingX documentation.

## Milestones

1. Repository skeleton: Python package with one `edgelab` command and subcommands; `pytest` runs. (done)
2. Coolant loop plant simulator and vPLC with scan cycle and PI control; measure cycle time and jitter on
   one laptop. (done)
3. Leak interlock and thermal anomaly detector; measure reaction and detection latency. (done)
4. MQTT path: Mosquitto, vibration sensors, FFT analytics, historian; measure raw versus feature bandwidth.
   (done)
5. Single-machine lab with emulated WAN; edge-versus-cloud and WAN outage experiments. (done)
6. Allocator (placement plus feedback loop, cgroup backend); co-existence experiment. (done)
7. Two-laptop cluster with Ansible: k3s server and agent (pinned version), node labels
   `edgelab/site=cloud|edge`, netem role, container image build (Docker) and import into containerd.
8. Kubernetes manifests (kustomize) and the allocator's Kubernetes backend; rerun the experiments on the
   cluster.
9. README with an architecture diagram, results from the laptops, notes on running the same manifests on
   StarlingX (which is Kubernetes underneath), and runbooks.

## Conventions

- Python package and command: `edgelab`. Subcommands follow the per-module `register(subparsers)` pattern
  in `src/edgelab/cli.py`; heavy imports (numpy, paho-mqtt) go inside handlers, and a test checks it.
- Python 3.12 or newer. Each dependency is added in the milestone that first uses it.
- Ansible in roles, idempotent: a second run changes nothing.
- The k3s version is pinned after checking the current stable release, its Kubernetes version (1.35 or
  newer for in-place resize) and its support for Ubuntu 26.04.
- Before measuring over Wi-Fi, Wi-Fi power saving is turned off on the edge laptop, and both laptops use
  the same power profile for every run.
- Never committed: IP addresses, MAC addresses, network names, the k3s join token, kubeconfig files or SSH
  keys.
