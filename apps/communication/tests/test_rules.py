"""Pure rules: no database."""

from apps.communication import rules


def test_templates_fill_placeholders_and_leave_unknown_ones_visible():
    text = "Dear parent, {student_first_name} ({class}) was absent. {nope}"
    assert rules.render(text, {"student_first_name": "Yaw", "class": "JHS 2B"}) == (
        "Dear parent, Yaw (JHS 2B) was absent. {nope}"
    )
    assert rules.unknown_placeholders(text, rules.TRIGGERS["student_absent"].placeholders) == [
        "nope"
    ]
    assert rules.placeholders_in("{a} and {b_c} but not { x }") == ["a", "b_c"]


def test_the_default_absence_sms_is_one_message():
    filled = rules.preview(rules.TRIGGERS["student_absent"].sms)
    assert filled.startswith("Dear parent, Yaw (JHS 2B) was marked absent on 23 Nov 2026.")
    info = rules.sms_info(filled)
    assert info["parts"] == 1 and info["encoding"] == "GSM-7" and info["limit"] == 160


def test_sms_length_counts_parts_and_unicode():
    assert rules.sms_info("a" * 161)["parts"] == 2
    assert rules.sms_info("a" * 161)["limit"] == 306
    assert rules.sms_info("Ɛ" * 10)["encoding"] == "GSM-7"  # swapped for E: stays cheap
    assert rules.sms_info("你好" * 5)["encoding"] == "UCS-2"


def test_announcement_channels_and_cost():
    assert rules.channel_problems(["app", "sms"], whole_school=True) == []
    assert rules.channel_problems([], whole_school=True) == ["Choose at least one channel."]
    assert rules.channel_problems(["sms"], whole_school=False) == [
        "SMS and email announcements are sent by the office or an admin."
    ]
    assert rules.credits(80, 2) == 160


def test_who_may_message_whom():
    assert rules.may_message("staff", "parent", linked=False)
    assert rules.may_message("parent", "staff", linked=True)
    assert not rules.may_message("parent", "staff", linked=False)
    assert not rules.may_message("parent", "parent", linked=True)
    assert rules.pair_key(9, 4) == rules.pair_key(4, 9) == "4:9"


def test_snippets():
    assert rules.snippet("Thank   you,\nshe will bring it.") == "Thank you, she will bring it."
    assert rules.snippet("x" * 100, 10) == "xxxxxxxxx…"
