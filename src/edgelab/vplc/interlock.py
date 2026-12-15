"""Leak interlock: a latching protection function that runs before the PI loop.

Trip when the leak sensor is wet or the expansion tank level is below low-low.
A trip stops the pump, closes the rack-side isolation valve and turns the alarm
beacon on. It stays tripped until both trip conditions are gone and the
operator presses the reset button (a released-to-pressed edge). Holding the
button down before or during the trip does not count as a reset.
"""

from collections.abc import Mapping

from edgelab.vplc.scan import CoolantControl, Tags

# Synthetic value chosen for the simulation: 15 L lost from the 50 L tank,
# which starts at 80 %.
LOW_LOW_TANK_LEVEL = 0.50

# Trip reasons, as bits so both can be reported at once
REASON_LEAK_SENSOR = 1
REASON_TANK_LOW_LOW = 2


def describe_reason(reason: int) -> str:
    names = []
    if reason & REASON_LEAK_SENSOR:
        names.append("leak sensor")
    if reason & REASON_TANK_LOW_LOW:
        names.append("tank level low-low")
    return " and ".join(names) or "none"


class LeakInterlock:
    def __init__(self, low_low_level: float = LOW_LOW_TANK_LEVEL) -> None:
        self.low_low_level = low_low_level
        self.tripped = False
        self.reason = 0  # what caused the current trip
        self._button_was_pressed = True  # a button already held at start is not an edge

    def conditions(self, inputs: Mapping[str, float]) -> int:
        reason = 0
        if inputs["leak_detected"]:
            reason |= REASON_LEAK_SENSOR
        if inputs["tank_level"] < self.low_low_level:
            reason |= REASON_TANK_LOW_LOW
        return reason

    def update(self, inputs: Mapping[str, float]) -> bool:
        """Evaluate one scan; return True while tripped."""
        present = self.conditions(inputs)
        pressed = bool(inputs["reset_button"])
        reset_edge = pressed and not self._button_was_pressed
        self._button_was_pressed = pressed
        if present and not self.tripped:
            self.tripped = True
            self.reason = present
        elif self.tripped and reset_edge and not present:
            self.tripped = False
            self.reason = 0
        return self.tripped


class ProtectedCoolantControl:
    """The vPLC program: interlock first, then the PI loop unless tripped.

    While tripped the PI is held (not updated) and the valve command keeps its
    last value. After a reset the PI restarts bumpless from that value.
    """

    def __init__(self, control: CoolantControl, interlock: LeakInterlock, start_valve: float) -> None:
        self.control = control
        self.interlock = interlock
        self.valve_cmd = start_valve

    def resume(self, inputs: Mapping[str, float]) -> None:
        """After a lost connection: continue bumpless from the valve position the plant reports.

        The interlock keeps its state: a trip stays latched through an outage.
        """
        self.valve_cmd = inputs["valve_pos"]
        if not self.interlock.tripped:
            error = inputs["supply_temp_c"] - self.control.setpoint_c
            self.control.pid.reset(self.valve_cmd, error)

    def run(self, inputs: Mapping[str, float], dt: float) -> Tags:
        was_tripped = self.interlock.tripped
        tripped = self.interlock.update(inputs)
        if tripped:
            return {"valve_cmd": self.valve_cmd, "pump_cmd": 0.0, "isolate": 1.0, "alarm": 1.0,
                    "tripped": 1.0, "trip_reason": float(self.interlock.reason)}
        if was_tripped:
            error = inputs["supply_temp_c"] - self.control.setpoint_c
            self.control.pid.reset(self.valve_cmd, error)
        self.valve_cmd = self.control.run(inputs, dt)["valve_cmd"]
        return {"valve_cmd": self.valve_cmd, "pump_cmd": 1.0, "isolate": 0.0, "alarm": 0.0,
                "tripped": 0.0, "trip_reason": 0.0}
