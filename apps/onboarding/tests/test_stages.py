from apps.onboarding import stages


def test_forward_moves():
    assert stages.can_move(stages.NEW, stages.CONTACTED)
    assert stages.can_move(stages.CONTACTED, stages.DEMO_BOOKED)
    assert stages.can_move(stages.DEMO_BOOKED, stages.APPROVED)
    assert stages.can_move(stages.NEW, stages.APPROVED)  # straight to approved is fine


def test_school_created_is_for_the_system_only():
    assert not stages.can_move(stages.APPROVED, stages.SCHOOL_CREATED)
    assert stages.can_move(stages.APPROVED, stages.SCHOOL_CREATED, by_system=True)
    assert stages.next_stages(stages.SCHOOL_CREATED) == []


def test_decline_and_reopen():
    for stage in stages.OPEN:
        assert stages.can_move(stage, stages.DECLINED)
    assert stages.next_stages(stages.DECLINED) == [stages.CONTACTED]


def test_no_moving_backwards_to_new_or_to_the_same_stage():
    for stage in stages.LABELS:
        assert not stages.can_move(stage, stages.NEW)
        assert not stages.can_move(stage, stage)


def test_next_stages_keep_pipeline_order():
    assert stages.next_stages(stages.NEW) == [
        stages.CONTACTED,
        stages.DEMO_BOOKED,
        stages.APPROVED,
        stages.DECLINED,
    ]
