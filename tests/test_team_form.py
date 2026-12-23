from datetime import datetime, timedelta, timezone

from scoring.team_form import (
    DEFAULT_CSV_PATH,
    MatchRecord,
    build_evidence,
    build_evidence_for_event,
    format_evidence_ru,
    poisson_1x2,
    recent_form,
    resolve_team_id,
    rest_days,
)

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _m(day, home, away, hg, ag, hid=None, aid=None):
    return MatchRecord(
        date=T0 + timedelta(days=day),
        home_id=hid or f"id_{home}",
        away_id=aid or f"id_{away}",
        home=home,
        away=away,
        home_goals=hg,
        away_goals=ag,
        season="2025/2026",
    )


def make_matches():
    return [
        _m(0, "A", "B", 2, 0),
        _m(7, "B", "C", 1, 1),
        _m(10, "C", "B", 0, 1),
        _m(14, "A", "C", 1, 2),
        _m(21, "C", "A", 0, 3),
        _m(28, "B", "A", 2, 1),
        _m(35, "A", "B", 0, 0),
        _m(42, "A", "C", 4, 1),
    ]


def test_resolve_team_id_exact_and_normalized():
    matches = make_matches()
    assert resolve_team_id("A", matches) == "id_A"
    assert resolve_team_id("Unknown", matches) is None


def test_recent_form_last_five_and_venue_filter():
    matches = make_matches()
    before = T0 + timedelta(days=60)
    form = recent_form(matches, "id_A", before, n=5)
    # A matches (chronological): A-B 2:0 W, A-C 1:2 L, C-A 0:3 W, B-A 2:1 L, A-B 0:0 D, A-C 4:1 W
    # last 5: L, W, L, D, W
    assert form["results"] == "LWLDW"
    assert form["wins"] == 2 and form["draws"] == 1 and form["losses"] == 2
    assert form["points"] == 7

    home_form = recent_form(matches, "id_A", before, venue="home", n=5)
    assert home_form["results"] == "WLDW"
    assert home_form["matches"] == 4


def test_rest_days():
    matches = make_matches()
    before = T0 + timedelta(days=50)
    assert rest_days(matches, "id_A", before) == 8  # last A match at day 42
    assert rest_days(matches, "id_Unknown", before) is None


def test_poisson_1x2_sums_to_one_and_home_advantage():
    p = poisson_1x2(1.6, 1.0)
    assert abs(sum(p) - 1.0) < 1e-6
    assert p[0] > p[2]


def test_build_evidence_returns_form_splits_model():
    matches = make_matches()
    before = T0 + timedelta(days=50)
    ev = build_evidence(matches, "A", "B", before)
    assert ev["available"] is True
    assert ev["home"]["form"]["matches"] == 5
    assert ev["away"]["form"]["matches"] == 5
    # A home: day 0, 14, 35, 42; B away: day 0, 10, 35.
    assert ev["home"]["split"]["matches"] == 4
    assert ev["away"]["split"]["matches"] == 3
    assert ev["model_probs"] is not None
    assert abs(sum(ev["model_probs"].values()) - 1.0) < 1e-3
    assert ev["expected_goals"]["home"] > 0
    lines = format_evidence_ru(ev)
    assert any("Форма A:" in line for line in lines)
    assert any("Модель: П1" in line for line in lines)


def test_build_evidence_missing_team_graceful():
    matches = make_matches()
    ev = build_evidence(matches, "A", "NoSuchTeam", T0 + timedelta(days=50))
    assert ev["available"] is False
    assert ev["reason"] == "team_not_found"
    out = build_evidence_for_event("A", "B", T0 + timedelta(days=50), csv_path="/nonexistent.csv")
    assert out["available"] is False


def test_format_evidence_injuries_and_unavailable():
    matches = make_matches()
    ev = build_evidence(
        matches, "A", "B", T0 + timedelta(days=50),
        injuries={"home": [{"name": "Player A", "reason": "Knee Injury"}],
                  "away": []},
    )
    lines = format_evidence_ru(ev)
    assert any("Пропуски:" in line and "Player A" in line for line in lines)
    assert format_evidence_ru({"available": False}) == [
        "Статистика формы: нет данных по командам."
    ]


def test_real_rpl_cache_if_present():
    if not DEFAULT_CSV_PATH.exists():
        return
    ev = build_evidence_for_event("Ростов", "Спартак", "2027-02-27T12:15:00Z")
    assert ev["available"] is True
    assert ev["model_probs"] is not None
    assert abs(sum(ev["model_probs"].values()) - 1.0) < 1e-3
