"""When is a long-running corpus build actually stuck?

Crop count is the obvious progress signal and it is wrong: it only advances
during fetch. The first complete run spent 522 s in scene labelling and 0.3 s
in packaging, writing no crops at all, and the crop-count watchdog duly
announced "STALL: no new crop for 15 min" while the process was working
perfectly. A watchdog that cries wolf is one that gets ignored, which is worse
than no watchdog.

What actually separated the real hangs from the healthy-but-quiet stages was
CPU. Measured on this project:

  * genuine hang   - 0.0 s CPU per 60 s wall, threads parked in getaddrinfo
  * labelling      - 0.4-59.6 s CPU per 60 s wall, no crops written
  * fetch          - crops advancing

So the rule is a conjunction: no new crops AND no CPU. Either alone is a
normal state.
"""
from __future__ import annotations

from dataclasses import dataclass

# A stage can legitimately block on one slow network read while using almost no
# CPU, so the floor is not zero - it is "less CPU than a single busy thread
# would burn in a rounding error". Measured hangs sat at 0.0 s per 60 s; the
# quietest healthy stage observed still managed 0.4 s.
MIN_CPU_SECONDS_PER_SAMPLE = 0.2


@dataclass(frozen=True)
class Progress:
    """One observation of whether the run moved."""
    crops: int
    cpu_seconds: float


def is_stalled(previous: Progress, current: Progress, *,
               min_cpu_seconds: float = MIN_CPU_SECONDS_PER_SAMPLE) -> bool:
    """True only when the run produced no crops AND burned no CPU.

    Both conditions are required. Crops alone would flag every non-fetch
    stage; CPU alone would miss a busy-loop that produces nothing, which is
    why the crop count stays in the conjunction rather than being dropped.
    """
    if current.crops > previous.crops:
        return False
    return (current.cpu_seconds - previous.cpu_seconds) < min_cpu_seconds
