"""vPLC process I/O over Modbus TCP: the network version of LocalCoolantIO."""

from collections.abc import Mapping

from edgelab import modbus_map as mm


class ModbusCoolantIO:
    """Read sensors and write commands with one request each per scan."""

    def __init__(self, host: str, port: int = mm.DEFAULT_PORT, timeout_s: float = 0.5) -> None:
        from pymodbus.client import ModbusTcpClient

        self.client = ModbusTcpClient(host, port=port, timeout=timeout_s, retries=0)
        self.heartbeat = 0

    def connect(self) -> None:
        if not self.client.connect():
            params = self.client.comm_params
            raise ConnectionError(f"cannot connect to plant at {params.host}:{params.port}")

    def close(self) -> None:
        self.client.close()

    def read_inputs(self) -> dict[str, float]:
        from pymodbus.exceptions import ModbusException

        try:
            reply = self.client.read_input_registers(0, count=mm.INPUT_COUNT, device_id=mm.UNIT_ID)
        except ModbusException as exc:
            raise ConnectionError(f"reading inputs failed: {exc}") from exc
        if reply.isError():
            raise ConnectionError(f"plant answered with an error: {reply}")
        r = reply.registers
        return {
            "supply_temp_c": mm.decode(r[mm.IR_SUPPLY_TEMP], mm.TEMP_SCALE),
            "return_temp_c": mm.decode(r[mm.IR_RETURN_TEMP], mm.TEMP_SCALE),
            "flow_kg_s": mm.decode(r[mm.IR_FLOW], mm.FLOW_SCALE),
            "heat_duty_kw": mm.decode(r[mm.IR_HEAT_DUTY], mm.DUTY_SCALE_PER_KW),
            "valve_pos": mm.decode(r[mm.IR_VALVE_POS], mm.PERCENT_SCALE),
            "plant_tick": float(r[mm.IR_PLANT_TICK]),
            "tank_level": mm.decode(r[mm.IR_TANK_LEVEL], mm.PERCENT_SCALE),
            "leak_detected": float(bool(r[mm.IR_STATUS] & mm.ST_LEAK)),
            "isolated": float(bool(r[mm.IR_STATUS] & mm.ST_ISOLATED)),
            "pump_running": float(bool(r[mm.IR_STATUS] & mm.ST_PUMP_RUNNING)),
            "reset_button": float(bool(r[mm.IR_STATUS] & mm.ST_RESET_BUTTON)),
        }

    def write_outputs(self, outputs: Mapping[str, float]) -> None:
        from pymodbus.exceptions import ModbusException

        self.heartbeat = self.heartbeat % 0xFFFF + 1  # 1..65535, never the power-on 0
        interlock = (mm.IL_ISOLATE if outputs.get("isolate") else 0) | (mm.IL_ALARM if outputs.get("alarm") else 0)
        values = [
            mm.encode(outputs["valve_cmd"], mm.PERCENT_SCALE),
            mm.encode(outputs.get("pump_cmd", 1.0), mm.PERCENT_SCALE),
            self.heartbeat,
            interlock,
        ]
        try:
            reply = self.client.write_registers(mm.HR_VALVE_CMD, values, device_id=mm.UNIT_ID)
        except ModbusException as exc:
            raise ConnectionError(f"writing outputs failed: {exc}") from exc
        if reply.isError():
            raise ConnectionError(f"plant answered with an error: {reply}")
