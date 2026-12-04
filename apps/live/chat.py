"""What the live connection does for chat (C1), in a worker thread with the school's
database: who is typing, and who is online."""

from apps.tenancy.scope import school_scope

from .tickets import Holder


def whoami(holder: Holder) -> dict | None:
    from apps.access.models import SchoolAccount
    from apps.communication.services import chat_people

    with school_scope(holder.school):
        account = SchoolAccount.objects.select_related("user").filter(pk=holder.account).first()
        if account is None:
            return None
        chat_people.seen(holder.school, holder.account)
        return {"id": str(account.public_id), "name": account.user.full_name}


def seen(holder: Holder) -> None:
    from apps.communication.services import chat_people

    with school_scope(holder.school):
        chat_people.seen(holder.school, holder.account)


def typing_targets(holder: Holder, conversation_id: str) -> list[int] | None:
    """The others in the conversation, or None if this person isn't in it."""
    from apps.communication.services import chat

    with school_scope(holder.school):
        return chat.is_member(holder.account, conversation_id)
