"""Modbus register map shared by the plant (server) and the vPLC (client).

Addresses are the zero-based numbers sent on the wire. Device manuals often
write input register 0 as "30001" and holding register 0 as "40001".
Values are unsigned 16-bit integers holding a scaled fixed-point number.
Full table and reasons: docs/modbus.md.
"""

UNIT_ID = 1
DEFAULT_PORT = 5020  # the standard port 502 needs root on Linux

# Input registers (read-only, function code 4): sensors
IR_SUPPLY_TEMP = 0  # deg C x 100
IR_RETURN_TEMP = 1  # deg C x 100
IR_FLOW = 2  # kg/s x 100
IR_HEAT_DUTY = 3  # kW x 10, from flow * cp * (return - supply)
IR_VALVE_POS = 4  # valve position feedback, % x 100
IR_PLANT_TICK = 5  # +1 per plant step, wraps at 65535
IR_TANK_LEVEL = 6  # expansion tank level, % x 100
IR_STATUS = 7  # status bits, see ST_*
INPUT_COUNT = 8

# Holding registers (read/write, function codes 3, 6 and 16): commands
HR_VALVE_CMD = 0  # % x 100, 0 to 10000
HR_PUMP_CMD = 1  # % x 100; 0 stops the pump
HR_VPLC_HEARTBEAT = 2  # +1 per vPLC scan
HR_INTERLOCK = 3  # interlock command bits, see IL_*
HOLDING_COUNT = 4

# Bits in IR_STATUS
ST_LEAK = 0x01  # leak sensor wet
ST_ISOLATED = 0x02  # rack-side isolation valve closed
ST_PUMP_RUNNING = 0x04
ST_RESET_BUTTON = 0x08  # operator reset pushbutton pressed

# Bits in HR_INTERLOCK
IL_ISOLATE = 0x01  # close the rack-side isolation valve
IL_ALARM = 0x02  # alarm beacon on

TEMP_SCALE = 100
FLOW_SCALE = 100
DUTY_SCALE_PER_KW = 10
PERCENT_SCALE = 10_000  # a fraction 0..1 becomes 0..10000 (% x 100)


def encode(value: float, scale: float) -> int:
    """Scale to a 16-bit register value, clamped to 0..65535."""
    return min(max(round(value * scale), 0), 0xFFFF)


def decode(raw: int, scale: float) -> float:
    return raw / scale


# Rack inlet grid: a separate Modbus device (edgelab grid), read by the detector.
GRID_DEFAULT_PORT = 5021
GRID_CELLS = 32  # input registers 0..31: cell temperatures, deg C x 100
GIR_SAMPLE = 32  # input register: +1 per new sample, wraps at 65535
GRID_INPUT_COUNT = 33
GHR_ALARM_CELL = 0  # holding register: detector alarm, 0 = none, else cell 1..32
GHR_DETECTOR_HEARTBEAT = 1  # holding register: +1 per detector poll
GRID_HOLDING_COUNT = 2
