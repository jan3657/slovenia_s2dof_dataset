"""The stall rule, built from what actually distinguished hangs from work.

    python -m pytest data/aerial/tests/test_corpus_stall.py -v
"""
from __future__ import annotations

from data.aerial.corpus.stall import MIN_CPU_SECONDS_PER_SAMPLE, Progress, is_stalled


def test_crops_advancing_is_never_a_stall():
    assert is_stalled(Progress(crops=10, cpu_seconds=100.0),
                      Progress(crops=11, cpu_seconds=100.0)) is False


def test_labelling_burns_cpu_without_writing_crops_and_is_not_a_stall():
    """The false alarm this module exists to stop. The first complete run
    spent 522 s in scene labelling writing zero crops, and the crop-count
    watchdog announced a stall while the process was working correctly."""
    assert is_stalled(Progress(crops=242, cpu_seconds=1000.0),
                      Progress(crops=242, cpu_seconds=1059.6)) is False


def test_packaging_is_quick_and_quiet_but_still_not_a_stall():
    assert is_stalled(Progress(crops=242, cpu_seconds=1000.0),
                      Progress(crops=242, cpu_seconds=1000.3)) is False


def test_no_crops_and_no_cpu_is_a_stall():
    """The measured signature of every real hang on this project: threads
    parked in getaddrinfo, 0.0 s CPU per 60 s of wall clock."""
    assert is_stalled(Progress(crops=83, cpu_seconds=500.0),
                      Progress(crops=83, cpu_seconds=500.0)) is True


def test_a_busy_loop_producing_nothing_is_not_masked_by_the_cpu_term():
    """CPU alone would clear a spin. The crop count stays in the conjunction
    so a stage that burns CPU forever without output is still visible - it
    just is not called a stall, which is the honest answer: it is a different
    fault and needs a different signal."""
    assert is_stalled(Progress(crops=5, cpu_seconds=0.0),
                      Progress(crops=5, cpu_seconds=600.0)) is False


def test_the_cpu_floor_is_not_zero():
    """A stage blocked on one slow network read uses almost no CPU but is
    healthy, so the floor sits just above the measured hang value of 0.0."""
    assert MIN_CPU_SECONDS_PER_SAMPLE > 0.0
    just_under = Progress(crops=1, cpu_seconds=MIN_CPU_SECONDS_PER_SAMPLE * 0.5)
    assert is_stalled(Progress(crops=1, cpu_seconds=0.0), just_under) is True


def test_crops_going_backwards_does_not_crash_the_rule():
    """Files can be cleaned up mid-run; the rule must not treat that as
    progress, nor blow up."""
    assert is_stalled(Progress(crops=10, cpu_seconds=100.0),
                      Progress(crops=8, cpu_seconds=100.0)) is True
