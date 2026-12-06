from edgelab import modbus_map as mm


def test_encode_scales_and_rounds():
    assert mm.encode(35.004, mm.TEMP_SCALE) == 3500
    assert mm.encode(35.006, mm.TEMP_SCALE) == 3501


def test_encode_clamps_to_16_bits():
    assert mm.encode(-1.0, mm.TEMP_SCALE) == 0
    assert mm.encode(1000.0, mm.TEMP_SCALE) == 0xFFFF


def test_round_trip_within_one_step():
    for value in (0.0, 0.123, 0.5, 0.999, 1.0):
        raw = mm.encode(value, mm.PERCENT_SCALE)
        assert abs(mm.decode(raw, mm.PERCENT_SCALE) - value) <= 0.5 / mm.PERCENT_SCALE
