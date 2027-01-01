"""Hardware-agnostic biomedical sensor firmware, HAL, and reference drivers.

This package is strictly independent of ``firmware/esp32_stimulus/`` so that
existing deterministic stimulus/replay workflows remain untouched.
"""

__all__ = ["hal", "drivers", "esp32"]
