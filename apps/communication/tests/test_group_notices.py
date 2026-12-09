import pytest
from django.utils import timezone

from apps.access.models import SchoolAccount
from apps.communication.models import Participant
from apps.notifications import events
from apps.notifications.models import Notification

from .conftest import ALIAS

pytestmark = pytest.mark.django_db(databases=["default", ALIAS])


def _id(account) -> str:
    return str(SchoolAccount.objects.get(pk=account.pk).public_id)


def _notices(account):
    return Notification.objects.filter(
        recipient=account.user, event=events.NEW_MESSAGE, read_at__isnull=True
    )


def _start(admin, people, **extra):
    return admin.post(
        "/api/v1/messages/",
        {
            "kind": "group",
            "name": "JHS 1A",
            "members": [_id(people["teacher"]), _id(people["mother"])],
            **extra,
        },
        format="json",
    ).json()


def test_members_are_told_when_the_group_is_started(messaging_on, admin, people, sign_in):
    made = _start(admin, people)
    for person in (people["teacher"], people["mother"]):
        notice = _notices(person).get()
        assert notice.title == "Ama Owusu added you to JHS 1A"
        assert notice.link == f"/messages/{made['id']}"
        assert notice.action_label == "Open group"
    assert not _notices(SchoolAccount.objects.get(user__full_name="Ama Owusu")).exists()
    mother = sign_in(people["mother"])
    assert mother.get("/api/v1/notifications/counts/").json()["total"] == 1
    mother.get(f"/api/v1/messages/{made['id']}/")
    assert not _notices(people["mother"]).exists()


def test_a_first_message_goes_in_the_same_notice(messaging_on, admin, people):
    _start(admin, people, text="Welcome, everyone")
    notice = _notices(people["teacher"]).get()
    assert notice.title == "Ama Owusu added you to JHS 1A"
    assert notice.body == "Welcome, everyone"


def test_the_next_message_updates_the_notice_rather_than_adding_one(messaging_on, admin, people):
    made = _start(admin, people)
    admin.post(f"/api/v1/messages/{made['id']}/", {"text": "PTA on Friday"}, format="json")
    notice = _notices(people["mother"]).get()
    assert notice.title == "Ama Owusu in JHS 1A"
    assert notice.body == "PTA on Friday"


def test_people_added_later_are_told(messaging_on, admin, people):
    made = _start(admin, people)
    Notification.objects.update(read_at=timezone.now())
    added = admin.post(
        f"/api/v1/messages/{made['id']}/people/",
        {"people": [_id(people["other_parent"]), _id(people["teacher"])]},
        format="json",
    ).json()
    assert added == {"added": 1}
    notice = _notices(people["other_parent"]).get()
    assert notice.title == "Ama Owusu added you to JHS 1A"
    assert not _notices(people["teacher"]).exists()
    assert not _notices(people["mother"]).exists()


def test_being_added_back_is_a_new_notice_and_a_fresh_start(messaging_on, admin, people, sign_in):
    made = _start(admin, people)
    mother = sign_in(people["mother"])
    mother.patch(f"/api/v1/messages/{made['id']}/settings/", {"mute": "always"}, format="json")
    mother.delete(f"/api/v1/messages/{made['id']}/people/{_id(people['mother'])}/")
    Notification.objects.update(read_at=timezone.now())
    admin.post(
        f"/api/v1/messages/{made['id']}/people/",
        {"people": [_id(people["mother"])]},
        format="json",
    )
    assert _notices(people["mother"]).count() == 1
    back = Participant.objects.get(account=people["mother"], conversation__public_id=made["id"])
    assert back.left_at is None and back.muted_until is None


def test_quiet_hours_keep_it_to_the_bell(messaging_on, people, sign_in, member, monkeypatch):
    from apps.communication.services import notify

    calls = []
    real = notify.notify

    def spy(*args, **kwargs):
        calls.append(kwargs.get("in_app_only"))
        return real(*args, **kwargs)

    monkeypatch.setattr(notify, "notify", spy)
    sign_in(people["mother"]).put(
        "/api/v1/messages/preferences/",
        {"quiet_start": "00:00", "quiet_end": "23:59"},
        format="json",
    )
    teacher = sign_in(people["teacher"])
    teacher.post(
        "/api/v1/messages/",
        {"kind": "group", "name": "1A parents", "members": [_id(people["mother"])]},
        format="json",
    )
    assert calls == [True]
    assert _notices(people["mother"]).get().title == "Kojo Mensah added you to 1A parents"
