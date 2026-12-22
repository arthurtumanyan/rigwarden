import pytest

from rigwarden.swpc import FeedError, latest, space_weather

OLD_KP = [["time_tag", "Kp", "a_running", "station_count"],
          ["2026-12-22 00:00:00.000", "2.33", "9", "8"],
          ["2026-12-22 03:00:00.000", "3.00", "15", "8"]]
NEW_KP = [{"time_tag": "2026-12-22T00:00:00", "Kp": 2.33, "a_running": 9},
          {"time_tag": "2026-12-22T03:00:00", "Kp": 3.0, "a_running": 15}]
OLD_FLUX = [["time_tag", "flux"], ["2026-12-21 20:00:00", "151"], ["2026-12-22 20:00:00", "148"]]
NEW_FLUX = [{"time_tag": "2026-12-21T20:00:00", "flux": 151},
            {"time_tag": "2026-12-22T20:00:00", "flux": 148}]


@pytest.mark.parametrize("payload", [OLD_KP, NEW_KP])
def test_kp_both_layouts(payload):
    item = latest(payload, ("kp",))
    assert item["value"] == 3.0 and item["time"].startswith("2026-12-22T03:00")


@pytest.mark.parametrize("payload", [OLD_FLUX, NEW_FLUX])
def test_flux_both_layouts(payload):
    assert latest(payload, ("flux",))["value"] == 148


@pytest.mark.parametrize("payload", [[], {}, [[1], {"a": 1}], [["time_tag", "kp"], ["x", "1"]],
                                     [{"time_tag": "2026-12-22", "kp": None}]])
def test_bad_feeds(payload):
    with pytest.raises(FeedError):
        latest(payload, ("kp",))


def test_space_weather_reports_age_and_errors():
    def fetch(url, timeout):
        if "k-index" in url:
            return NEW_KP
        raise FeedError("down")
    now = 1_766_383_200.0  # 2025-12-22 06:00 UTC
    result = space_weather(now=now, fetch=fetch)
    assert result["kp"]["value"] == 3.0 and isinstance(result["kp"]["age_s"], int)
    assert "error" in result["f107"]
