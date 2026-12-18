# Experiment 3: WAN outages

What happens when the link between the sites is cut. The edge has to keep controlling and protecting the
cooling loop; the MQTT bridge has to keep the vibration features it cannot send and deliver them when the
link returns. Three cuts of 60, 300 and 600 s with the vPLC and the detector at the edge, and one 60 s
cut with the vPLC and the detector at the cloud site.

## Method

- The single-machine lab (`deploy/lab.sh`). `deploy/lab.sh cut` drops every packet on the veth pair
  (netem loss 100 %); `deploy/lab.sh clear` restores it. Nothing on the link is closed or reset, as with
  a real WAN failure: the two ends only stop hearing from each other.
- MQTT path: three vibration sensors at the edge, one block per second each; edge analytics publish one
  features message per block at QoS 1 to the edge broker; the edge broker bridges the features to the cloud
  broker in the namespace; the historian at the cloud site stores them in SQLite.
- Mosquitto 2.0.22 with its defaults for the bridge: keepalive 60 s, at most 1000 queued and 20 in-flight
  QoS 1 messages per client, messages kept in memory only. The bridge keeps its session
  (`cleansession false`, `deploy/mosquitto/edge-lab.conf`), so the edge broker queues the features while
  the bridge is down. The edge broker publishes its statistics every 5 s.
- Edge control in the same runs: plant and inlet grid as in docs/edge-vs-cloud.md (a leak every 60 s, a
  hot spot every 120 s, seed 0), vPLC and detector at the edge. Their traffic does not cross the veth pair.
- Each run: the cut starts 120 s after the plant (plant time 120 s), lasts 60, 300 or 600 s, and the runs
  continue for 300 s after the link returns.
- cloudcut: the vPLC and the detector at the cloud site, no MQTT path, and a 60 s cut from plant time
  170 s, placed over leak 3 (sensor wet at 183.5 s). The grid starts 62 s after the plant, so its first hot
  spot also falls inside the cut.
- Lost and duplicated messages come from the sequence numbers the historian stored. A message is late when
  it took more than 1 s longer than the median delivery time before the cut, so no clock synchronisation
  is needed. The bridge state comes from the edge broker's client count, sampled every 5 s.

Runs on the edge laptop on 2026-12-18, at commit d982a4b. Raw data in `results/m5/outage/`, per run:
`RUN-times.txt` (plant start, grid start, cut and restore, Unix time), `RUN-features.csv` (one row per
stored features message: sensor, seq, device time, arrival time), `RUN-edge-sys.txt` (edge broker
statistics), `RUN-plant.csv`, `RUN-leaks.csv` and `RUN-hotspots.csv` as in experiment 1.

## Results: the MQTT bridge

| Run | cut | sent | stored | lost | duplicates | late | max delay | first delivery after the link returned |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| out60 | 60 s | 1440 | 1440 | 0 | 0 | 285 | 95.9 s | 36.3 s |
| out300 | 300 s | 2160 | 2160 | 0 | 0 | 921 | 307.8 s | 8.6 s |
| out600 | 600 s | 3060 | 2246 | 814 | 0 | 1040 | 617.3 s | 18.0 s |

"Sent" is 3 sensors times the number of blocks. In each run the whole backlog arrived in one burst, within
about a second of the first delivery.

| Run | edge broker: stored messages before the cut / max | dropped | bridge gave up | bridge back |
| --- | --- | --- | --- | --- |
| out60 | 53 / 338 | 0 | +95 s | +101 s |
| out300 | 53 / 962 | 0 | +124 s | +310 s |
| out600 | 53 / 1093 | 814 | +121 s | +619 s |

Times are from the start of the cut, at the 5 s resolution of the broker statistics. The 53 stored before
the cut are the broker's own retained messages.

## Results: control during the cut

| Run | leaks during the cut | isolated | reaction | hot spots during the cut | latency | fail-safe during the cut | lowest tank level |
| --- | --- | --- | --- | --- | --- | --- | --- |
| out60 | 1 | 1 | 38.978 ms | 1 | 8.67 s | never | 79.2 % |
| out300 | 5 | 5 | 39.728 to 94.137 ms | 3 | 7.84 to 10.50 s | never | 79.2 % |
| out600 | 10 | 10 | 12.166 to 93.420 ms | 5 | 7.14 to 10.50 s | never | 79.2 % |
| cloudcut | 1 | 0 | - | 1 | 47.25 s | 173 to 230 s | 76.0 % |

In cloudcut the leaks and hot spots outside the cut behaved as in the other runs: reaction 17.499 to
71.759 ms, hot spot 2 detected after 8.02 s.

## Findings

- The edge kept controlling. With the vPLC and the detector at the edge, every leak during a cut of up to
  600 s was isolated within one scan period, and every hot spot was detected as quickly as without a cut.
  A WAN outage does not reach them.
- With the vPLC at the cloud site, a 60 s cut removed protection. The plant lost the vPLC heartbeat and
  went fail-safe 3 s after the cut, with the facility water valve fully open. Leak 3 started at 180.1 s and
  was never isolated: no trip, no alarm, the pump kept running and the coolant leaked until the simulated
  repair at 200 s. The tank fell to 76.0 % instead of 79.2 %, about 2 L of the synthetic 50 L tank instead
  of about 0.4 L. With the valve fully open the supply fell to 33.6 deg C. The hot spot that started during
  the cut was only detected after the link returned, 47.25 s after it started and at its full 4 K. When the
  link returned, the vPLC and the detector reconnected and the next leak was isolated in 17.499 ms.
- The bridge lost nothing while its queue had room. For 60 and 300 s cuts every features message arrived
  once, up to 307.8 s late. For the 600 s cut the queue filled 340 s into the cut (3 sensors at 1 message per
  second, against 1000 queued plus 20 in flight), and the edge broker dropped 814 messages, the same 814 the
  historian is missing. It kept the oldest messages and dropped the newest: the gap is seq 466 to 743 for
  every sensor, the messages sent from 340 s into the cut until the bridge reconnected, 18 s after the link
  returned. Six or seven messages per sensor inside the gap (seq 471 to 473, 491 to 493 and, for two sensors,
  500) were kept; why the queue accepted those few was not investigated.
- The keepalive, not the link, set the recovery time. The edge broker only notices a silent link when the
  bridge keepalive fails, 95 to 124 s after the cut. After a 60 s cut the link was back before the bridge had
  given up, and the first message arrived only when the old connection timed out, 36.3 s after the link
  returned. After the longer cuts the bridge had already given up and was retrying, and the first message
  arrived 8.6 and 18.0 s after the link returned.

For this lab, the default queue covers an outage of about 5 minutes. Longer outages need a larger queue
(`max_queued_messages`, or a byte limit with `max_queued_bytes`), persistence so that a broker restart
during an outage does not lose the queue, or a store at the edge that is replayed after the outage. A
shorter keepalive notices the outage sooner and recovers sooner, at the cost of more traffic and of false
disconnects on a slow link.

## Not covered yet

- One run per outage length.
- A link that flaps or loses part of its packets, instead of a clean cut.
- A broker restart during an outage; the queue is in memory only.
- Other keepalive and queue settings.
- The vPLC log during cloudcut is not part of the raw data; the cut is visible in the plant log as the
  fail-safe period.
