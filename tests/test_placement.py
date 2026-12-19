"""Placement planner: which site each workload gets, and why the others were rejected."""

import tomllib
from pathlib import Path

import pytest

from edgelab.allocator.placement import Site, Workload, from_config, plan
from edgelab.cli import main

EXAMPLE = Path(__file__).parent.parent / "deploy" / "placement" / "lab.toml"
EDGE = Site("edge", local=True, rtt_ms=0.0, cpu=8.0)
CLOUD = Site("cloud", local=False, rtt_ms=40.0, cpu=8.0, uplink_kbps=256.0)


def placed(placements):
    return {p.workload.name: p.site.name if p.site else None for p in placements}


def test_example_config_places_protection_at_the_edge_and_monitoring_in_the_cloud():
    sites, workloads = from_config(tomllib.loads(EXAMPLE.read_text()))
    result = plan(sites, workloads)
    assert placed(result) == {"vplc": "edge", "detector": "cloud", "vibanalytics": "edge", "historian": "cloud"}
    reasons = {p.workload.name: p.rejected for p in result}
    assert reasons["vplc"] == {"cloud": "must keep running without the WAN"}
    assert "kbit/s of device data" in reasons["vibanalytics"]["cloud"]


def test_a_workload_that_needs_local_never_goes_across_the_wan():
    w = Workload("interlock", critical=True, needs_local=True, slo_ms=1000.0, period_ms=100.0)
    assert placed(plan([CLOUD, EDGE], [w])) == {"interlock": "edge"}


def test_a_scan_longer_than_its_period_is_rejected():
    far = Site("cloud", local=False, rtt_ms=101.0, cpu=8.0)
    w = Workload("vplc", period_ms=100.0, round_trips=2, processing_ms=0.8)
    [p] = plan([far, EDGE], [w])
    assert p.site is EDGE
    assert p.rejected["cloud"] == "scan 202.8 ms does not fit its 100 ms period"


def test_a_missed_latency_target_is_rejected():
    w = Workload("vplc", slo_ms=150.0, period_ms=100.0, round_trips=2, processing_ms=0.8)
    [p] = plan([CLOUD, EDGE], [w])
    assert p.site is EDGE
    assert p.rejected["cloud"] == "latency 180.8 ms misses its 150 ms target"
    assert w.latency_ms(EDGE) == pytest.approx(100.8)


def test_cpu_and_uplink_are_used_up_in_order():
    a = Workload("a", cpu=6.0, input_kbps=200.0)
    b = Workload("b", cpu=1.0, input_kbps=100.0)  # uplink full after a
    c = Workload("c", cpu=3.0)                    # CPU full after a
    result = plan([CLOUD, EDGE], [a, b, c])
    assert placed(result) == {"a": "cloud", "b": "edge", "c": "edge"}
    assert result[1].rejected["cloud"] == "needs 100 kbit/s of device data, uplink has 56 left"
    assert result[2].rejected["cloud"] == "needs 3 CPU, 2 left"


def test_critical_workloads_are_placed_first():
    small = Site("cloud", local=False, rtt_ms=1.0, cpu=1.0)
    batch = Workload("batch", cpu=1.0)
    alarm = Workload("alarm", critical=True, slo_ms=1000.0, cpu=1.0)
    result = plan([small, EDGE], [batch, alarm])
    assert [p.workload.name for p in result] == ["alarm", "batch"]
    assert placed(result) == {"alarm": "cloud", "batch": "edge"}


def test_preference_order_comes_from_the_config():
    config = tomllib.loads(EXAMPLE.read_text())
    config["prefer"] = ["edge", "cloud"]
    sites, workloads = from_config(config)
    assert set(placed(plan(sites, workloads)).values()) == {"edge"}


def test_unknown_settings_are_reported():
    with pytest.raises(ValueError, match="bad site or workload"):
        from_config({"sites": {"edge": {"local": True, "rtt_ms": 0.0, "cpu": 1.0}},
                     "workloads": {"vplc": {"slo": 100}}})
    with pytest.raises(ValueError, match="unknown sites: moon"):
        from_config({"prefer": ["moon"], "sites": {}, "workloads": {}})


def test_place_command_prints_the_plan(capsys):
    assert main(["place", str(EXAMPLE)]) == 0
    out = capsys.readouterr().out
    assert "vplc" in out and "not cloud: must keep running without the WAN" in out


def test_place_command_fails_when_a_critical_workload_has_no_site(tmp_path, capsys):
    config = tmp_path / "tight.toml"
    config.write_text('[sites.edge]\nlocal = true\nrtt_ms = 0.0\ncpu = 0.1\n\n'
                      '[workloads.vplc]\ncritical = true\ncpu = 1.0\n')
    assert main(["place", str(config)]) == 1
    out = capsys.readouterr().out
    assert "vplc           NONE" in out
    assert "no feasible site for critical workloads: vplc" in out
