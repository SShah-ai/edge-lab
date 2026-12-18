"""Serve a simulated device over Modbus TCP and step it in real time.

Any device with the four members of ModbusDevice can be served: the coolant
plant and the inlet grid both use this.
"""

import asyncio
from collections.abc import Callable
from typing import Protocol


class ModbusDevice(Protocol):
    holding: list[int]  # holding register values at start-up

    def input_registers(self) -> list[int]: ...

    def write_holding(self, address: int, values: list[int]) -> None: ...

    def step(self, dt: float) -> None: ...


async def serve(
    device: ModbusDevice,
    host: str = "127.0.0.1",
    port: int = 5020,
    step_s: float = 0.1,
    duration_s: float | None = None,
    on_step: Callable[[ModbusDevice], None] | None = None,
    unit_id: int = 1,
) -> None:
    """Serve Modbus TCP and step the device every step_s seconds of wall time.

    Raises OSError, before the first step, when it cannot listen on host:port.
    """
    from pymodbus.server import ModbusTcpServer
    from pymodbus.simulator import DataType, SimData, SimDevice

    async def on_request(function_code, start_address, address, count, current_registers, set_values):
        if function_code == 4:
            values = device.input_registers()
            current_registers[: len(values)] = values
        elif set_values is not None:
            device.write_holding(address, list(set_values))
        return None

    sim = SimDevice(
        id=unit_id,
        simdata=(
            [SimData(0, values=[False], datatype=DataType.BITS)],  # coils (unused)
            [SimData(0, values=[False], datatype=DataType.BITS)],  # discrete inputs (unused)
            [SimData(0, values=list(device.holding), datatype=DataType.REGISTERS)],
            [SimData(0, values=device.input_registers(), datatype=DataType.REGISTERS)],
        ),
        action=on_request,
    )
    server = ModbusTcpServer(sim, address=(host, port))
    try:
        # Listen before simulating: when the address is taken, stop here instead of
        # simulating a device that no client can reach.
        await server.serve_forever(background=True)
    except RuntimeError as exc:
        raise OSError(f"cannot listen on {host}:{port}; is another server still running there?") from exc

    clock = asyncio.get_running_loop()
    start = clock.time()
    steps = 0
    try:
        while duration_s is None or steps * step_s < duration_s:
            steps += 1
            await asyncio.sleep(max(0.0, start + steps * step_s - clock.time()))
            device.step(step_s)
            if on_step is not None:
                on_step(device)
    finally:
        await server.shutdown()
