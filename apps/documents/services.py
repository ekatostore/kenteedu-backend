"""Documents: uploads and who may see them, parents' uploads and the office's review, the
school library and its folders, signed downloads, and expiry reminders.

Who does what:
- The office (whole-school staff whose role can edit documents: admins) keeps the library
  and its folders, uploads and reviews student files, and sees every student file.
- Staff files are seen by the member of staff themself and by whole-school staff who can
  edit staff records (the people who keep personnel files); those upload them too.
- Parents upload files for their own children (waiting for the office to accept them) and
  see the ones shared with them. Everyone sees the library documents shared with them.
"""

import re
import uuid
from datetime import date, timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.people.models import Staff, Student
from apps.people.services.scope import students_for
from apps.tenancy.context import atomic

from . import storage
from .models import CATEGORIES, Document, Folder

SOON_DAYS = 30
FILE_TYPES = {
    "application/pdf": (b"%PDF-", None),
    "image/png": (b"\x89PNG\r\n\x1a\n", None),
    "image/jpeg": (b"\xff\xd8\xff", None),
    # Office files are zip archives: the name's ending says which.
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (
        b"PK\x03\x04",
        ".docx",
    ),
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": (b"PK\x03\x04", ".xlsx"),
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": (
        b"PK\x03\x04",
        ".pptx",
    ),
}
FAMILY_SCOPES = {"own_children", "self"}


def denied(message: str) -> ApiError:
    return ApiError(message, code="permission_denied", status=403)


def invalid(message: str, field: str) -> ApiError:
    return ApiError(message, code="invalid", extra={field: [message]})


# --- who ----------------------------------------------------------------------------------------


def _perms(account, module: str = "documents") -> list:
    return account.permission_map().get(module, [])


def whole_school(account) -> bool:
    return account.role.data_scope == "all" or account.role.is_system


def manages(account) -> bool:
    return whole_school(account) and "edit" in _perms(account)


def sees_students(account) -> bool:
    return whole_school(account) and "view" in _perms(account)


def keeps_staff_files(account) -> bool:
    return (
        whole_school(account) and "view" in _perms(account) and "edit" in _perms(account, "staff")
    )


def family(account) -> bool:
    return account.role.data_scope in FAMILY_SCOPES


def audiences_for(account) -> list[str]:
    kind = account.role.kind
    mine = {"parent": "parents", "student": "students"}.get(kind, "staff")
    return [mine, Document.Audience.EVERYONE]


def office_accounts():
    from apps.access.models import SchoolAccount

    found = SchoolAccount.objects.select_related("user", "role").filter(
        status=SchoolAccount.Status.ACTIVE
    )
    return [a for a in found if manages(a)]


def staff_file_keepers():
    from apps.access.models import SchoolAccount

    found = SchoolAccount.objects.select_related("user", "role").filter(
        status=SchoolAccount.Status.ACTIVE
    )
    return [a for a in found if keeps_staff_files(a)]


def visible(account):
    """Every document this person may see (library, student and staff files)."""
    rows = Document.objects.select_related("student", "staff", "folder", "uploaded_by")
    library = Q(owner="library") & (
        Q() if manages(account) else Q(audience__in=audiences_for(account), status="accepted")
    )
    from apps.campuses.services import limit_staff, limits, students_in

    campuses = limits(account)  # Multi-Campus (G4): the office sees its campuses' files
    if sees_students(account):
        students = Q(owner="student")
        if campuses is not None:
            students &= Q(student__in=students_in(campuses).values("pk"))
    elif family(account):
        students = Q(owner="student", student__in=students_for(account)) & (
            Q(shared_with_family=True) | Q(uploaded_by=account.user)
        )
    else:
        students = Q(pk__in=[])
    if keeps_staff_files(account):
        staff = Q(owner="staff")
        if campuses is not None:
            staff &= Q(staff__in=limit_staff(account, Staff.objects.all()).values("pk")) | Q(
                staff__account=account
            )
    else:
        staff = Q(owner="staff", staff__account=account)
    return rows.filter(library | students | staff)


def can_upload(account, owner: str, *, student=None, staff=None) -> bool:
    perms = _perms(account)
    if "create" not in perms:
        return False
    if owner == "library":
        return manages(account)
    if owner == "student":
        if manages(account):
            return True
        return family(account) and students_for(account).filter(pk=student.pk).exists()
    if owner == "staff":
        return keeps_staff_files(account) and "create" in perms
    return False


def can_change(account, document: Document) -> bool:
    if document.owner == "staff":
        return keeps_staff_files(account) and "edit" in _perms(account)
    if manages(account):
        return True
    # A parent can take back their own upload while it waits.
    return document.uploaded_by_id == account.user_id and document.status == "waiting"


# --- files --------------------------------------------------------------------------------------


def _check_file(upload) -> tuple[bytes, str, str]:
    limit = settings.DOCUMENTS_MAX_MB * 1024 * 1024
    if upload.size > limit:
        raise ApiError(
            f"Files can be up to {settings.DOCUMENTS_MAX_MB} MB.",
            code="file_too_big",
            extra={"file": [f"Up to {settings.DOCUMENTS_MAX_MB} MB."]},
        )
    data = upload.read()
    name = re.sub(r"[^\w .()-]", "_", upload.name or "document").strip() or "document"
    name = name[-200:]
    lower = name.lower()
    for kind, (magic, ending) in FILE_TYPES.items():
        if data.startswith(magic) and (ending is None or lower.endswith(ending)):
            return data, kind, name
    raise ApiError(
        "Upload a PDF, a photo (PNG or JPEG) or a Word, Excel or PowerPoint file.",
        code="invalid_file",
        extra={"file": ["PDF, PNG, JPEG, DOCX, XLSX or PPTX."]},
    )


def _category(owner: str, value: str) -> str:
    value = value or "other"
    if value not in CATEGORIES[owner]:
        raise invalid("Choose a kind of document from the list.", "category")
    return value


def upload(account, upload_file, data: dict, *, school, request=None) -> Document:
    owner = data["owner"]
    student, staff = data.get("student"), data.get("staff")
    if owner == "student" and student is None:
        raise invalid("Which student is it for?", "student")
    if owner == "staff" and staff is None:
        raise invalid("Which member of staff is it for?", "staff")
    if not can_upload(account, owner, student=student, staff=staff):
        raise denied("You can’t add this kind of document.")
    if not storage.configured():
        raise Conflict("Document uploads aren’t set up for this school yet.", code="storage_off")
    content, kind, filename = _check_file(upload_file)
    title = (data.get("title") or "").strip() or filename.rsplit(".", 1)[0][:150]
    from_family = owner == "student" and not manages(account)
    expires_on = data.get("expires_on")
    if expires_on is not None and expires_on < timezone.localdate() - timedelta(days=3650):
        raise invalid("Check the expiry date.", "expires_on")
    key = f"schools/{school.pk}/{uuid.uuid4().hex}"
    store = storage.get_storage()
    try:
        store.put(key, content, kind)
    except storage.StorageError as error:
        raise ApiError(
            "The file couldn’t be saved just now. Try again in a minute.",
            code="storage_failed",
            status=503,
        ) from error
    try:
        with atomic():
            document = Document.objects.create(
                owner=owner,
                student=student if owner == "student" else None,
                staff=staff if owner == "staff" else None,
                folder=data.get("folder") if owner == "library" else None,
                title=title[:150],
                category=_category(owner, data.get("category", "")),
                audience=data.get("audience") or Document.Audience.STAFF,
                shared_with_family=from_family or bool(data.get("shared_with_family")),
                notes=(data.get("notes") or "").strip(),
                expires_on=expires_on,
                status=Document.Status.WAITING if from_family else Document.Status.ACCEPTED,
                storage_key=key,
                filename=filename,
                content_type=kind,
                size=len(content),
                uploaded_by=account.user,
            )
            record_event(
                "documents.uploaded",
                actor=account.user,
                target=document,
                summary=f"{document.title} · {_whose(document)}",
                request=request,
            )
    except Exception:
        store.delete(key)
        raise
    if from_family:
        _tell_office(school, document)
    return document


def _whose(document: Document) -> str:
    if document.owner == "student" and document.student:
        return document.student.full_name
    if document.owner == "staff" and document.staff:
        return document.staff.full_name
    return "Library"


def update(account, document: Document, data: dict, *, request=None) -> Document:
    if not can_change(account, document):
        raise denied("You can’t change this document.")
    fields = ["title", "notes", "expires_on"]
    if document.owner == "library":
        fields += ["folder", "audience"]
    if document.owner == "student" and manages(account):
        fields += ["shared_with_family"]
    with atomic():
        for key in fields:
            if key in data:
                value = data[key]
                setattr(document, key, value.strip() if isinstance(value, str) else value)
        if "category" in data:
            document.category = _category(document.owner, data["category"])
        if "expires_on" in data:
            document.expiry_told = ""
        if not document.title:
            raise invalid("Give the document a title.", "title")
        document.save()
        record_event(
            "documents.changed",
            actor=account.user,
            target=document,
            summary=document.title,
            request=request,
        )
    return document


def delete(account, document: Document, *, request=None) -> None:
    """Into the Recycle bin; the file stays in storage until the bin is emptied."""
    if not can_change(account, document):
        raise denied("You can’t delete this document.")
    with atomic():
        document.delete(by=account.user)
        record_event(
            "documents.deleted",
            actor=account.user,
            target=document,
            summary=f"{document.title} · {_whose(document)}",
            request=request,
        )


def download(document: Document) -> tuple[str | None, bytes | None]:
    """(a signed link, None) from the bucket, or (None, the file's bytes) from a folder."""
    store = storage.get_storage()
    try:
        link = store.link(
            document.storage_key, filename=document.filename, content_type=document.content_type
        )
        if link:
            return link, None
        return None, store.read(document.storage_key)
    except storage.StorageError as error:
        raise ApiError(
            "The file couldn’t be fetched just now. Try again in a minute.",
            code="storage_failed",
            status=503,
        ) from error


# --- parents' uploads ---------------------------------------------------------------------------


def _tell_office(school, document: Document) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import DOCUMENT_UPLOADED

    who = document.uploaded_by.full_name if document.uploaded_by else "A parent"
    notifier.notify(
        school,
        DOCUMENT_UPLOADED,
        accounts=office_accounts(),
        title=f"Document to review · {document.student.full_name}",
        body=f"{who} uploaded {document.category_label.lower()}: {document.title}.",
        link="/documents?tab=review",
        action_label="Review",
        dedupe=f"document_waiting:{document.pk}",
    )


def review(
    account, document: Document, decision: str, *, note: str = "", school=None, request=None
) -> Document:
    if not manages(account):
        raise denied("The office reviews uploaded documents.")
    if document.status != Document.Status.WAITING:
        raise Conflict("This document has already been reviewed.", code=document.status)
    with atomic():
        document.status = (
            Document.Status.ACCEPTED if decision == "accept" else Document.Status.REJECTED
        )
        document.review_note = note.strip()[:200]
        document.reviewed_by = account.user
        document.reviewed_at = timezone.now()
        document.save()
        record_event(
            f"documents.{'accepted' if decision == 'accept' else 'rejected'}",
            actor=account.user,
            target=document,
            summary=f"{document.title} · {_whose(document)}",
            request=request,
        )
    _tell_uploader(school, document)
    return document


def _tell_uploader(school, document: Document) -> None:
    from apps.access.models import SchoolAccount
    from apps.communication.services import notify as notifier
    from apps.notifications.events import DOCUMENT_REVIEWED

    if school is None or document.uploaded_by_id is None:
        return
    account = (
        SchoolAccount.objects.select_related("user", "role")
        .filter(user_id=document.uploaded_by_id)
        .first()
    )
    if account is None:
        return
    accepted = document.status == Document.Status.ACCEPTED
    title = f"{document.title} was accepted" if accepted else f"{document.title} wasn’t accepted"
    body = f"{document.student.full_name}’s {document.category_label.lower()}."
    if document.review_note:
        body += f" {document.review_note}"
    elif not accepted:
        body += " Please upload it again or speak to the school office."
    notifier.notify(
        school,
        DOCUMENT_REVIEWED,
        accounts=[account],
        title=title,
        body=body,
        link=f"/documents?tab=family&student={document.student.public_id}",
        dedupe=f"document_reviewed:{document.pk}",
    )


# --- folders ------------------------------------------------------------------------------------


def save_folder(account, data: dict, *, folder: Folder | None = None, request=None) -> Folder:
    if not manages(account):
        raise denied("The office keeps the library.")
    name = (data.get("name", folder.name if folder else "") or "").strip()
    if not name:
        raise invalid("Give the folder a name.", "name")
    clash = Folder.objects.filter(name__iexact=name)
    if folder is not None:
        clash = clash.exclude(pk=folder.pk)
    if clash.exists():
        raise Conflict(f"There’s already a folder called {name}.", code="folder_exists")
    with atomic():
        folder = folder or Folder(position=Folder.objects.count())
        folder.name = name[:80]
        if "position" in data:
            folder.position = data["position"]
        folder.save()
        record_event(
            "documents.folder_saved",
            actor=account.user,
            target=folder,
            summary=name,
            request=request,
        )
    return folder


def delete_folder(account, folder: Folder, *, request=None) -> None:
    if not manages(account):
        raise denied("The office keeps the library.")
    if folder.documents.exists():
        raise Conflict("Move or delete the documents in it first.", code="has_documents")
    with atomic():
        folder.delete(by=account.user)
        record_event(
            "documents.folder_deleted",
            actor=account.user,
            target=folder,
            summary=folder.name,
            request=request,
        )


# --- expiry -------------------------------------------------------------------------------------


def expiring(today: date | None = None):
    today = today or timezone.localdate()
    return Document.objects.filter(
        expires_on__isnull=False, expires_on__lte=today + timedelta(days=SOON_DAYS)
    ).exclude(status=Document.Status.REJECTED)


def remind_expiring(school, *, today: date | None = None) -> int:
    """30 days before and on the day: the office (or the keepers of staff files) and, for
    their own files, the member of staff. Once at each stage."""
    from apps.communication.services import notify as notifier
    from apps.notifications.events import DOCUMENT_EXPIRING

    today = today or timezone.localdate()
    told = 0
    office = staff_keepers = None
    for document in expiring(today).select_related("student", "staff__account"):
        stage = "expired" if document.expires_on <= today else "soon"
        if document.expiry_told == stage or (stage == "soon" and document.expiry_told):
            continue
        if document.owner == "staff":
            staff_keepers = staff_file_keepers() if staff_keepers is None else staff_keepers
            accounts = list(staff_keepers)
            if document.staff and document.staff.account_id:
                accounts.append(document.staff.account)
        else:
            office = office_accounts() if office is None else office
            accounts = list(office)
        when = f"{document.expires_on.day} {document.expires_on:%b %Y}"
        title = (
            f"Expired · {document.title}"
            if stage == "expired"
            else f"Expires {when} · {document.title}"
        )
        notifier.notify(
            school,
            DOCUMENT_EXPIRING,
            accounts=list({a.pk: a for a in accounts}.values()),
            title=title,
            body=f"{_whose(document)}: {document.category_label} "
            + ("expired today." if stage == "expired" else f"expires on {when}."),
            link=_link(document),
            action_label="Open",
            dedupe=f"document_expiry:{document.pk}:{stage}:{document.expires_on.isoformat()}",
        )
        Document.objects.filter(pk=document.pk).update(expiry_told=stage)
        told += 1
    return told


def _link(document: Document) -> str:
    if document.owner == "student" and document.student:
        return f"/students/{document.student.public_id}?tab=documents"
    if document.owner == "staff" and document.staff:
        return f"/staff/{document.staff.public_id}?tab=documents"
    return "/documents?tab=expiring"


def summary(account=None) -> dict:
    """Of the documents this person may see (G4: their campuses' files)."""
    today = timezone.localdate()
    rows = Document.objects.all() if account is None else visible(account)
    return {
        "library": rows.filter(owner="library").count(),
        "waiting": rows.filter(status=Document.Status.WAITING).count(),
        "expiring": expiring(today).filter(pk__in=rows.values("pk"), expires_on__gte=today).count(),
        "expired": rows.filter(expires_on__lt=today).count(),
    }


def students_choice(account):
    """Children a parent can upload for."""
    return Student.objects.filter(pk__in=students_for(account).values("pk")).order_by("first_name")


def staff_record(account) -> Staff | None:
    return Staff.objects.filter(account=account).first()
