import statistics

import pytest

from edgelab.plant.inlet_grid import InletGrid, InletGridParams

QUIET = InletGridParams(sensor_offset_k=0.0, noise_sigma_k=0.0, drift_amplitude_k=0.0)


def test_cell_numbering_and_validation():
    grid = InletGrid()
    assert grid.cell(0, 0) == 0
    assert grid.cell(1, 0) == 8
    assert grid.cell(3, 7) == 31
    with pytest.raises(ValueError):
        grid.cell(4, 0)


def test_baseline_has_height_gradient_warmer_at_top():
    grid = InletGrid(QUIET)
    values = grid.baseline_c(0.0)
    assert values[grid.cell(0, 7)] == pytest.approx(22.0)  # bottom
    assert values[grid.cell(0, 0)] == pytest.approx(24.1)  # top: 7 positions x 0.3 K
    assert values[grid.cell(2, 0)] == values[grid.cell(0, 0)]


def test_sensor_offsets_are_bounded_and_seeded():
    a, b, c = InletGrid(seed=1), InletGrid(seed=1), InletGrid(seed=2)
    assert all(abs(o) <= 0.3 for o in a.offsets_k)
    assert a.offsets_k == b.offsets_k
    assert a.offsets_k != c.offsets_k


def test_room_drift_moves_every_cell_together():
    params = InletGridParams(sensor_offset_k=0.0, noise_sigma_k=0.0)
    grid = InletGrid(params)
    shift = [x - y for x, y in zip(grid.baseline_c(300.0), grid.baseline_c(0.0))]
    assert shift == pytest.approx([1.0] * 32)  # a quarter of the 1200 s period: +1 K


def test_noise_has_the_set_standard_deviation():
    params = InletGridParams(sensor_offset_k=0.0, drift_amplitude_k=0.0)
    grid = InletGrid(params, seed=3)
    readings = [grid.sample(0.0)[5] for _ in range(4000)]
    assert statistics.stdev(readings) == pytest.approx(0.15, rel=0.05)
    assert statistics.mean(readings) == pytest.approx(grid.baseline_c(0.0)[5], abs=0.01)


def test_hotspot_rises_linearly_then_holds():
    grid = InletGrid(QUIET)
    grid.start_hotspot(1, 3, 100.0)
    assert grid.centre_excess_k(100.0) == 0.0
    assert grid.centre_excess_k(115.0) == pytest.approx(2.0)
    assert grid.centre_excess_k(130.0) == pytest.approx(4.0)
    assert grid.centre_excess_k(150.0) == pytest.approx(4.0)


def test_hotspot_reaches_neighbours_at_half():
    grid = InletGrid(QUIET)
    grid.start_hotspot(1, 3, 0.0)
    shares = grid.hotspot_cells()
    assert shares == {grid.cell(1, 3): 1.0, grid.cell(1, 2): 0.5, grid.cell(1, 4): 0.5,
                      grid.cell(0, 3): 0.5, grid.cell(2, 3): 0.5}
    excess = [t - b for t, b in zip(grid.true_c(60.0), grid.baseline_c(60.0))]
    assert excess[grid.cell(1, 3)] == pytest.approx(4.0)
    assert excess[grid.cell(2, 3)] == pytest.approx(2.0)
    assert sum(1 for e in excess if e > 0.0) == 5


def test_corner_hotspot_has_two_neighbours():
    grid = InletGrid(QUIET)
    grid.start_hotspot(0, 0, 0.0)
    assert set(grid.hotspot_cells()) == {grid.cell(0, 0), grid.cell(0, 1), grid.cell(1, 0)}


def test_clearing_removes_the_hotspot():
    grid = InletGrid(QUIET)
    grid.start_hotspot(2, 5, 0.0)
    grid.clear_hotspot()
    assert grid.true_c(60.0) == grid.baseline_c(60.0)
    assert grid.hotspot_cells() == {}


def test_same_seed_gives_same_samples():
    a, b = InletGrid(seed=9), InletGrid(seed=9)
    assert [a.sample(t) for t in range(5)] == [b.sample(t) for t in range(5)]
