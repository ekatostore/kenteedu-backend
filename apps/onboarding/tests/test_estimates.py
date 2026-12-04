from apps.onboarding.estimates import estimates_for


def test_yearly_estimate_matches_the_design():
    [estimate] = estimates_for("500-999", "yearly")
    assert estimate.total == 48_750
    assert estimate.sentence == (
        "about 750 students × GH₵ 65 = GH₵ 48,750 per year on the Yearly plan."
    )


def test_term_estimate():
    [estimate] = estimates_for("200-499", "term")
    assert (estimate.students, estimate.total, estimate.per) == (350, 8_750, "term")


def test_not_sure_shows_both_plans():
    assert [e.plan for e in estimates_for("under-200", "unsure")] == ["yearly", "term"]


def test_unknown_band_has_no_estimate():
    assert estimates_for("lots", "term") == []
