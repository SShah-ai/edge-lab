# Modbus TCP between the plant and the vPLC

The plant (`edgelab plant`) is the Modbus server, the field device. The vPLC
(`edgelab vplc`) is the client: each scan it sends one read and one write.
Unit ID 1, TCP port 5020. The standard port 502 is below 1024, so on Linux
only root can listen on it. Constants are in `src/edgelab/modbus_map.py`.

Function codes are from the Modbus Application Protocol Specification V1.1b3
(Modbus Organization): 4 reads input registers, 16 writes multiple holding
registers.

## Register map

Each register is an unsigned 16-bit integer (0 to 65535) holding a scaled
fixed-point value, for example 35.27 deg C is sent as 3527.

Input registers (sensors, read with function code 4):

| Address | Tag | Unit and scale | Range |
| --- | --- | --- | --- |
| 0 | supply_temp_c | deg C x 100 | 0 to 655.35 |
| 1 | return_temp_c | deg C x 100 | 0 to 655.35 |
| 2 | flow_kg_s | kg/s x 100 | 0 to 655.35 |
| 3 | heat_duty_kw | kW x 10, flow x cp x (return - supply) | 0 to 6553.5 |
| 4 | valve_pos | valve position, % x 100 | 0 to 10000 |
| 5 | plant_tick | +1 per plant step, wraps to 0 after 65535 | |

Holding registers (commands, written with function code 16):

| Address | Tag | Unit and scale | Notes |
| --- | --- | --- | --- |
| 0 | valve_cmd | % x 100 | 0 to 10000 |
| 1 | pump_cmd | % x 100 | the vPLC always writes 10000 (full speed) |
| 2 | vplc_heartbeat | count | +1 per scan, 1 to 65535, never 0 |

Addresses are zero-based, as sent on the wire. Device manuals often number
input register 0 as 30001 and holding register 0 as 40001.

## Heartbeats and fail-safe

- The vPLC increments `vplc_heartbeat` every scan. The plant notes the time
  of each change. If the value stays the same for longer than the watchdog
  time (2 s by default, `--watchdog`), the plant ignores `valve_cmd` and
  opens the valve fully.
- The plant starts in this fail-safe state and stays in it until it sees the
  first heartbeat change from the power-on value 0.
- `plant_tick` is the heartbeat in the other direction: a vPLC can tell a
  frozen plant from a quiet one. Milestone 2 only reports it.

Why the valve fails open: full facility water flow drives the coolant supply
down toward the facility water temperature, 32 deg C (ASHRAE W32). That stays
inside the 30 to 37 deg C secondary supply band in `coolant.py`, while a
closed valve under load lets the GPU coolant heat up with nothing removing
the heat. The cost of failing open is overcooling. At idle load, the vPLC
needs a few minutes to close the valve again after it takes over.

## Library

pymodbus 3.16 (`pymodbus>=3.16.2,<3.17`). The server uses the `SimDevice` and
`SimData` classes with an `action` callback. The older `ModbusDeviceContext`
and `ModbusServerContext` classes are deprecated in 3.16 and will be removed
in version 4. The callback copies the plant's current values into the input
registers on every read, and passes every holding register write to the plant.
