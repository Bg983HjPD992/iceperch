"""Which Y'CbCr matrix the app reading the virtual camera expects (V2-PLAN M2.5).

Apps ignore the device's colorimetry label and assume a matrix of their own. Measured 2026-12-11 with 75%
colour bars through the whole chain (fakephone -> service -> /dev/video9 -> app, read off the screen):

    BT.601: Firefox, Zoom (native)
    BT.709: Chrome, Chromium, OBS (YUYV)

Anything not in the table gets BT.601, which is what every app got before this table existed, so a wrong
or missing entry is never worse than v1. Names are /proc/<pid>/comm of the process holding the device (the
same names `iceperch doctor` shows). Apps that reach the camera through PipeWire's camera portal show up as
the portal, not as themselves, and also get the default.
"""

from __future__ import annotations

DEFAULT = "bt601"
READS_709 = frozenset({
    "chrome",       # Google Chrome and Chromium: the camera is opened by the browser process
    "chromium",
    "obs",          # OBS Studio, V4L2 source in YUYV (its default emulated BGR3 is wrong either way)
})


def matrix_for(readers: list[str] | tuple[str, ...]) -> str:
    """The matrix to convert to for these readers. With several (v4l2loopback < 0.13 lets more than one app
    open the camera), BT.709 only if every one of them wants it."""
    if readers and all(r.lower() in READS_709 for r in readers):
        return "bt709"
    return DEFAULT
