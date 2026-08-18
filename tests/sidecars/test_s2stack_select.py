import datetime as dt

import pytest

from data.sidecars import s2stack_select as sel


def cand(iso, key=None, cloud=0.0, cov=1.0):
    return {"key": key or iso, "date": dt.date.fromisoformat(iso),
            "cloud_frac": cloud, "coverage": cov}


def probe(c):
    return c["cloud_frac"], c["coverage"]


def run(cands, ref="2023-07-02"):
    return sel.select_frames(cands, dt.date.fromisoformat(ref), probe)


def dates(slots, slot_types=None):
    return [s.candidate["date"].isoformat() for s in slots
            if s.candidate is not None
            and (slot_types is None or s.slot_type in slot_types)]


class TestBurst:
    def test_alternates_around_reference(self):
        cands = [cand(d) for d in (
            "2023-06-02", "2023-06-12", "2023-06-22", "2023-06-27",
            "2023-07-07", "2023-07-12", "2023-07-22", "2023-08-01")]
        slots = run(cands)
        near = [s for s in slots if s.slot_type == "near"]
        assert len(near) == 6 and all(s.frame_valid for s in near)
        # anchor_jul takes Jul 12 (DOY-closest to Jul 15); the burst
        # alternates outward around Jul 2 over the rest.
        jul = next(s for s in slots if s.slot_type == "anchor_jul")
        assert jul.candidate["date"].isoformat() == "2023-07-12"
        assert sorted(dates(near)) == [
            "2023-06-12", "2023-06-22", "2023-06-27",
            "2023-07-07", "2023-07-22", "2023-08-01"]
        # jan/apr/oct have nothing within the DOY cap -> masked, not filled
        for label in ("anchor_jan", "anchor_apr", "anchor_oct"):
            assert not next(s for s in slots if s.slot_type == label).frame_valid

    def test_one_sided_when_other_exhausted(self):
        cands = [cand(d) for d in (
            "2023-06-27", "2023-07-07", "2023-07-12", "2023-07-17",
            "2023-07-22", "2023-07-27", "2023-08-01")]
        slots = run(cands)
        assert len(dates(slots, {"near"})) == 6

    def test_threshold_never_relaxed(self):
        cands = [cand("2023-07-0%d" % d, cloud=0.36) for d in range(1, 8)]
        slots = run(cands)
        assert all(not s.frame_valid for s in slots)

    def test_low_coverage_inadmissible(self):
        cands = [cand("2023-07-01", cov=0.5), cand("2023-07-03")]
        slots = run(cands)
        # Jul 3 goes to the jul anchor (DOY-closest); the low-coverage
        # scene is inadmissible everywhere, so the burst is empty.
        assert dates(slots, {"near"}) == []
        jul = next(s for s in slots if s.slot_type == "anchor_jul")
        assert jul.candidate["date"].isoformat() == "2023-07-03"
        assert "2023-07-01" not in dates(slots)


class TestAnchors:
    def test_doy_closest_within_reference_year(self):
        cands = [cand(d) for d in (
            "2023-01-20", "2023-04-10", "2023-07-14", "2023-10-16",
            "2023-02-28", "2023-06-01")]
        slots = run(cands)
        anchors = {s.slot_type: s for s in slots if "anchor" in s.slot_type}
        assert anchors["anchor_jan"].candidate["date"] == dt.date(2023, 1, 20)
        assert anchors["anchor_apr"].candidate["date"] == dt.date(2023, 4, 10)
        assert anchors["anchor_jul"].candidate["date"] == dt.date(2023, 7, 14)
        assert anchors["anchor_oct"].candidate["date"] == dt.date(2023, 10, 16)

    def test_doy_distance_is_circular(self):
        # Dec 30 is DOY-close to Jan 15 (16 days circular), Mar 1 is 45 away.
        cands = [cand("2023-12-30"), cand("2023-03-01"),
                 cand("2023-04-15"), cand("2023-07-15"), cand("2023-10-15")]
        slots = run(cands)
        jan = next(s for s in slots if s.slot_type == "anchor_jan")
        assert jan.candidate["date"] == dt.date(2023, 12, 30)

    def test_out_of_year_candidates_ignored_for_anchors(self):
        cands = [cand("2022-01-15"), cand("2023-07-01"), cand("2023-07-05")]
        slots = run(cands)
        jan = next(s for s in slots if s.slot_type == "anchor_jan")
        assert not jan.frame_valid

    def test_anchor_wins_dedup_burst_takes_next(self):
        # Jul 16 is within the burst's closest six AND is the jul anchor's
        # DOY-closest scene; the anchor keeps it and the burst takes the
        # next closest (Jul 24) instead.
        cands = [cand(d) for d in (
            "2023-07-16", "2023-06-20", "2023-06-25", "2023-06-30",
            "2023-07-09", "2023-07-24", "2023-07-29", "2023-08-03")]
        slots = run(cands)
        jul = next(s for s in slots if s.slot_type == "anchor_jul")
        assert jul.candidate["date"] == dt.date(2023, 7, 16)
        near = dates(slots, {"near"})
        assert "2023-07-16" not in near
        assert "2023-07-24" in near
        assert len(near) == 6

    def test_anchor_anchor_dedup(self):
        # Mar 1 is exactly 45 DOY from both Jan 15 and Apr 15 - the closest
        # (and only) scene for both anchors; it occupies one slot.
        cands = [cand("2023-03-01")]
        slots = run(cands)
        got = [s for s in slots if "anchor" in s.slot_type and s.frame_valid]
        assert len(got) == 1            # one scene occupies one slot


class TestShape:
    def test_always_ten_slots_valid_chronological_first(self):
        cands = [cand(d) for d in (
            "2023-07-04", "2023-06-20", "2023-04-14", "2023-01-16")]
        slots = run(cands)
        assert len(slots) == 10
        valid = [s for s in slots if s.frame_valid]
        vdates = [s.candidate["date"] for s in valid]
        assert vdates == sorted(vdates)
        assert all(not s.frame_valid for s in slots[len(valid):])

    def test_empty_candidates_all_masked(self):
        slots = run([])
        assert len(slots) == 10 and all(not s.frame_valid for s in slots)
        assert sorted(s.slot_type for s in slots) == sorted(
            ["near"] * 6 + ["anchor_jan", "anchor_apr",
                            "anchor_jul", "anchor_oct"])

    def test_probe_called_lazily_and_memoised(self):
        calls = []
        def counting_probe(c):
            calls.append(c["key"])
            return 0.0, 1.0
        cands = [cand("2023-0%d-01" % m) for m in range(1, 10)]
        sel.select_frames(cands, dt.date(2023, 7, 2), counting_probe)
        assert len(calls) == len(set(calls))    # never re-probed


    def test_anchor_doy_cap(self):
        # An "anchor" 100+ days off its DOY is not a seasonal anchor:
        # beyond ANCHOR_MAX_DOY_DIST the slot is masked, never filled.
        cands = [cand("2023-06-01"), cand("2023-07-01")]
        slots = run(cands)
        jan = next(s for s in slots if s.slot_type == "anchor_jan")
        oct_ = next(s for s in slots if s.slot_type == "anchor_oct")
        assert not jan.frame_valid and not oct_.frame_valid
