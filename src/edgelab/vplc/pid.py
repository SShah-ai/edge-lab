"""PID controller with output limits and anti-windup, plus lambda tuning."""


class PID:
    """Discrete PID acting on an error signal.

    output = kp * e + integral + kd * de/dt, clamped to [out_min, out_max].
    The integral term accumulates ki * e * dt, and stops accumulating while the
    output is saturated in the direction the error pushes (anti-windup).
    The derivative acts on the error; with kd = 0 it has no effect.
    """

    def __init__(
        self,
        kp: float,
        ki: float = 0.0,
        kd: float = 0.0,
        out_min: float = 0.0,
        out_max: float = 1.0,
    ) -> None:
        if min(kp, ki, kd) < 0.0:
            raise ValueError("gains must be non-negative; choose the error sign instead")
        if out_min >= out_max:
            raise ValueError("out_min must be below out_max")
        self.kp, self.ki, self.kd = kp, ki, kd
        self.out_min, self.out_max = out_min, out_max
        self._integral = 0.0
        self._prev_error: float | None = None

    def reset(self, output: float = 0.0, error: float = 0.0) -> None:
        """Start from a known output, so taking control causes no jump (bumpless).

        Pass the current error too: the integral then absorbs the proportional
        term, and the first update returns the same output.
        """
        output = min(max(output, self.out_min), self.out_max)
        self._integral = output - self.kp * error
        self._prev_error = None

    def update(self, error: float, dt: float) -> float:
        """Return the new output for this error, dt seconds after the last update."""
        if dt <= 0.0:
            raise ValueError(f"dt must be positive, got {dt}")
        derivative = 0.0 if self._prev_error is None else (error - self._prev_error) / dt
        self._prev_error = error

        candidate = self._integral + self.ki * error * dt
        unclamped = self.kp * error + candidate + self.kd * derivative
        output = min(max(unclamped, self.out_min), self.out_max)

        pushing_back_inside = (unclamped > self.out_max and error < 0.0) or (
            unclamped < self.out_min and error > 0.0
        )
        if unclamped == output or pushing_back_inside:
            self._integral = candidate
        return output


def lambda_tuning(process_gain: float, time_constant_s: float, lambda_s: float) -> tuple[float, float]:
    """PI gains for a first-order process (lambda / IMC tuning).

    process_gain: steady-state output change per unit of controller output.
    time_constant_s: the process time constant tau.
    lambda_s: the closed-loop time constant you ask for.
    Returns (kp, ki) with kp = tau / (|K| * lambda) and ki = kp / tau.
    """
    if process_gain == 0.0 or time_constant_s <= 0.0 or lambda_s <= 0.0:
        raise ValueError("need a non-zero gain and positive time constants")
    kp = time_constant_s / (abs(process_gain) * lambda_s)
    return kp, kp / time_constant_s
