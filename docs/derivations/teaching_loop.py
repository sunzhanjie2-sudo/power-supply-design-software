"""Unity-feedback example shared by the printed Bode figure and its HTML lesson."""
from math import pi, sqrt


def example_loop():
    omega_c = 2 * pi * 1000
    tau_p = 1 / (sqrt(3) * omega_c)
    k_int = omega_c * sqrt(1 + (omega_c * tau_p) ** 2)
    return tau_p, k_int


def peak_current_pole(rising, falling, ramp):
    """One-cycle valley-current perturbation. All three slopes are positive magnitudes in the same units."""
    return (ramp - falling) / (rising + ramp)
