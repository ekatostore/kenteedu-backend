from apps.core.antispam import looks_like_bot


def test_people_pass():
    assert not looks_like_bot({"honeypot": "", "elapsed_ms": 45_000})
    assert not looks_like_bot({"elapsed_ms": 3_000})


def test_missing_meta_is_treated_as_a_person():
    assert not looks_like_bot(None)
    assert not looks_like_bot({})
    assert not looks_like_bot("nonsense")  # type: ignore[arg-type]


def test_filled_honeypot_is_a_bot():
    assert looks_like_bot({"honeypot": "Acme Ltd", "elapsed_ms": 60_000})


def test_too_fast_is_a_bot():
    assert looks_like_bot({"honeypot": "", "elapsed_ms": 900})


def test_booleans_are_not_durations():
    assert not looks_like_bot({"elapsed_ms": True})
