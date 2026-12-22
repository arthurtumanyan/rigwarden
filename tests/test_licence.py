import json

import pytest
from hypothesis import given, settings, strategies as st

from rigwarden.licence import (ProfileError, check_transmission, file_sha256, load_profile,
                                occupied_span)
from tests.conftest import PROFILES, US_PROFILE


@pytest.fixture(scope="module")
def us():
    return load_profile(US_PROFILE, file_sha256(US_PROFILE))


def check(profile, **kw):
    args = {"rig_mode": "PKTUSB", "emission": "data", "bandwidth_hz": 50, "power_w": 50,
            "audio_offset_hz": 0}
    args.update(kw)
    return check_transmission(profile, **args)


def test_profile_refused_when_digest_differs(tmp_path):
    copy = tmp_path / "p.json"
    copy.write_bytes(US_PROFILE.read_bytes())
    with pytest.raises(ProfileError):
        load_profile(copy, "0" * 64)
    with pytest.raises(ProfileError):
        load_profile(copy, "")


def test_profile_refused_when_edited_after_pinning(tmp_path):
    copy = tmp_path / "p.json"
    copy.write_bytes(US_PROFILE.read_bytes())
    pin = file_sha256(copy)
    data = json.loads(copy.read_text())
    data["segments"][0]["max_pep_w"] = 5000
    copy.write_text(json.dumps(data))
    with pytest.raises(ProfileError):
        load_profile(copy, pin)


@pytest.mark.parametrize("name", ["template-national.json", "template-cept-tr6101-visitor.json"])
def test_templates_refuse_everything(name):
    path = PROFILES / name
    profile = load_profile(path, file_sha256(path))
    assert profile.segments == ()
    assert not check(profile, dial_hz=14_074_000).allowed


def test_bad_segment_rejected(tmp_path):
    data = json.loads(US_PROFILE.read_text())
    data["segments"][0]["emissions"] = ["voice"]
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ProfileError):
        load_profile(path, file_sha256(path))


def test_ft8_on_20m_allowed(us):
    v = check(us, dial_hz=14_074_000, audio_offset_hz=1500)
    assert v.allowed and v.bands == ("20m",)
    assert v.occupied_low_hz == 14_075_500 and v.occupied_high_hz == 14_075_550


def test_data_above_20m_data_segment_refused(us):
    # 14.150 MHz is the end of the 20 m data segment; this signal crosses it.
    assert not check(us, dial_hz=14_149_000, audio_offset_hz=990, bandwidth_hz=50).allowed
    assert check(us, dial_hz=14_149_000, audio_offset_hz=950, bandwidth_hz=50).allowed


def test_signal_touching_band_edge_exactly(us):
    assert check(us, dial_hz=14_000_000, audio_offset_hz=0).allowed
    assert not check(us, rig_mode="PKTLSB", dial_hz=14_000_000, audio_offset_hz=0).allowed


def test_lsb_span_below_dial(us):
    low, high = occupied_span(7_200_000, "LSB", 2_700, 300)
    assert (low, high) == (7_197_000, 7_199_700)


def test_phone_7075_to_7100_refused(us):
    v = check(us, rig_mode="LSB", emission="phone", dial_hz=7_100_000, audio_offset_hz=300,
              bandwidth_hz=2_400)
    assert not v.allowed


def test_phone_in_data_segment_refused(us):
    assert not check(us, rig_mode="USB", emission="phone", dial_hz=14_100_000,
                     audio_offset_hz=300, bandwidth_hz=2_400).allowed


def test_contiguous_segments_join_for_cw(us):
    # 20 m data and phone segments both allow CW, so a CW signal on the boundary is fine.
    assert check(us, rig_mode="CW", emission="cw", dial_hz=14_150_000, bandwidth_hz=200).allowed


def test_30m_power_cap(us):
    assert check(us, dial_hz=10_136_000, power_w=100).allowed is True
    verdict = check_transmission(us, dial_hz=10_136_000, rig_mode="PKTUSB", emission="data",
                                 bandwidth_hz=50, power_w=250, audio_offset_hz=1000)
    assert not verdict.allowed and verdict.max_power_w == 200


def test_station_cap_is_stricter(us):
    v = check_transmission(us, dial_hz=14_074_000, rig_mode="PKTUSB", emission="data",
                           bandwidth_hz=50, power_w=150, audio_offset_hz=1000,
                           station_max_power_w=100)
    assert not v.allowed and v.max_power_w == 100


def test_hf_data_bandwidth_cap(us):
    assert not check(us, dial_hz=14_074_000, bandwidth_hz=3_000, audio_offset_hz=100).allowed


def test_6m_cw_only_below_50100(us):
    assert check(us, rig_mode="CW", emission="cw", dial_hz=50_050_000, bandwidth_hz=200).allowed
    assert not check(us, dial_hz=50_050_000).allowed
    assert check(us, dial_hz=50_313_000, audio_offset_hz=1000).allowed


def test_60m_and_out_of_band_refused(us):
    assert not check(us, dial_hz=5_357_000, audio_offset_hz=1000).allowed
    assert not check(us, dial_hz=13_000_000).allowed


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, 0, True])
def test_bad_numbers_refused(us, bad):
    assert not check(us, dial_hz=bad).allowed
    assert not check(us, dial_hz=14_074_000, power_w=bad).allowed


def test_unknown_mode_and_emission_refused(us):
    assert not check(us, dial_hz=14_074_000, rig_mode="SPACE").allowed
    assert not check(us, dial_hz=14_074_000, emission="voice").allowed


def _covered(profile, emission, low, high):
    """Independent oracle: every segment boundary point inside the span is covered."""
    points = {low, high} | {s.low_hz for s in profile.segments if low < s.low_hz < high} \
        | {s.high_hz for s in profile.segments if low < s.high_hz < high}
    for p in points:
        if not any(s.low_hz <= p <= s.high_hz and emission in s.emissions for s in profile.segments):
            return False
    # Also check midpoints between consecutive boundary points.
    ordered = sorted(points)
    for a, b in zip(ordered, ordered[1:]):
        mid = (a + b) / 2
        if not any(s.low_hz <= mid <= s.high_hz and emission in s.emissions for s in profile.segments):
            return False
    return True


@settings(max_examples=3000, deadline=None)
@given(
    dial=st.integers(min_value=1_700_000, max_value=460_000_000),
    offset=st.integers(min_value=0, max_value=3_000),
    bw=st.integers(min_value=1, max_value=2_800),
    emission=st.sampled_from(["cw", "data", "phone", "image"]),
    mode=st.sampled_from(["USB", "LSB", "CW", "FM", "PKTUSB", "PKTLSB"]),
)
def test_allowed_implies_inside_permitting_segments(dial, offset, bw, emission, mode):
    us = load_profile(US_PROFILE, file_sha256(US_PROFILE))
    v = check_transmission(us, dial_hz=dial, rig_mode=mode, emission=emission, bandwidth_hz=bw,
                           power_w=10, audio_offset_hz=offset)
    low, high = occupied_span(dial, mode, bw, offset)
    assert v.allowed == _covered(us, emission, low, high)
