"""Live scan timing over HTTP, in the Prometheus text format.

`edgelab vplc --metrics-port PORT` and `edgelab detector --metrics-port PORT` serve
http://127.0.0.1:PORT/metrics with one histogram: how long after its due moment each scan
ended (lateness plus scan time), in seconds. This is the latency a task's target is about:
a scan that starts late or runs long ends late.

The buckets are 0.1 ms wide between 1 and 2 ms, below the 2 ms target of experiment 4,
and coarser elsewhere. A reader such as the CPU allocator works out a percentile over the
last seconds from the change in the bucket counts, the way Prometheus's histogram_quantile
does.

prometheus_client is imported only when metrics are turned on, so the CLI stays light.
"""

from edgelab.vplc.timing import ScanTiming

METRIC = "edgelab_scan_completion_seconds"
BUCKETS_S = (0.0005, 0.001, 0.0011, 0.0012, 0.0013, 0.0014, 0.0015, 0.0016, 0.0017, 0.0018,
             0.0019, 0.002, 0.0025, 0.003, 0.004, 0.005, 0.01, 0.02, 0.05, 0.1)


class ScanMetrics:
    """A completion time histogram for one task, served on 127.0.0.1:port (0 picks a free port)."""

    def __init__(self, task: str, port: int, host: str = "127.0.0.1") -> None:
        from prometheus_client import CollectorRegistry, Histogram, start_http_server

        self.registry = CollectorRegistry()
        histogram = Histogram(METRIC, "Time from a scan's due moment to its end", ["task"],
                              buckets=BUCKETS_S, registry=self.registry)
        self._task = histogram.labels(task=task)
        self._server, self._thread = start_http_server(port, addr=host, registry=self.registry)

    @property
    def port(self) -> int:
        return self._server.server_port

    def observe(self, timing: ScanTiming) -> None:
        self._task.observe(timing.end_s - timing.due_s)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)
