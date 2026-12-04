"""Newsletters API.

- /api/v1/newsletters/…          a school's newsletters (school addresses, `newsletters` permission)
- /api/v1/console/newsletters/…  KenteEdu's newsletters to school admins (the console)
- /api/v1/newsletters/images/<scope>/<id>/, unsubscribe/<token>/, resend/webhook/: public,
  on the API's own address (emails link there).

The two sets of views share the handlers below; they differ only in who may call them
and which database (and sender) they work in.
"""

import json
import logging

from django.conf import settings
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils.dateparse import parse_datetime
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from drf_spectacular.utils import extend_schema
from rest_framework import exceptions, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.console import roles
from apps.console.authentication import ConsoleViewMixin
from apps.core.errors import ApiError, NotFoundError
from apps.core.pagination import PagePagination

from . import images, services, tracking, transport, unsubscribe
from .models import Newsletter, NewsletterImage, NewsletterRecipient, Unsubscribe

logger = logging.getLogger(__name__)
TAG = ["Newsletters"]
STATUSES = [s for s, _ in Newsletter.Status.choices]


# --- shared ----------------------------------------------------------------------------------


def _iso(value):
    return value.isoformat() if value else None


def _user(user) -> dict | None:
    return {"full_name": user.full_name} if user else None


def newsletter_data(newsletter: Newsletter, school, stats: dict | None, *, full: bool = False):
    data = {
        "id": str(newsletter.public_id),
        "title": newsletter.title,
        "subject": newsletter.subject,
        "status": newsletter.status,
        "audience_tags": services.summary(newsletter, school),
        "scheduled_for": _iso(newsletter.scheduled_for),
        "started_at": _iso(newsletter.started_at),
        "sent_at": _iso(newsletter.sent_at),
        "created_at": _iso(newsletter.created_at),
        "updated_at": _iso(newsletter.updated_at),
        "created_by": _user(newsletter.created_by),
        "sent_by": _user(newsletter.sent_by),
        "recipient_count": newsletter.recipient_count,
        "stats": stats,
    }
    if full:
        sender = services.identity.current(school)
        data |= {
            "preheader": newsletter.preheader,
            "blocks": newsletter.blocks,
            "audience": newsletter.audience,
            "editable": services.editable(newsletter),
            "top_links": services.top_links(newsletter) if newsletter.status != "draft" else [],
            "images": {
                str(image.public_id): {
                    "url": services.identity.image_url(sender, image.public_id),
                    "width": image.width,
                    "height": image.height,
                }
                for image in NewsletterImage.objects.filter(
                    public_id__in=services.b.image_ids(newsletter.blocks)
                )
            },
        }
    return data


class NewsletterBase:
    """What the school's and the console's views share. Subclasses say who's calling."""

    def sender_school(self):
        raise NotImplementedError

    def sender_account(self):
        return None

    def check_may_send(self) -> None:
        """Whole-school staff only, for a school (the console's permission covers it)."""

    def _newsletter(self, newsletter_id) -> Newsletter:
        found = (
            Newsletter.objects.select_related("created_by", "sent_by")
            .filter(public_id=newsletter_id)
            .first()
        )
        if found is None:
            raise NotFoundError("We couldn’t find that newsletter.")
        return found

    def _one(self, newsletter: Newsletter, **extra) -> Response:
        stats = services.counts(Newsletter.objects.filter(pk=newsletter.pk)).get(newsletter.pk)
        return Response(
            newsletter_data(newsletter, self.sender_school(), stats, full=True), **extra
        )


class ListBase(NewsletterBase, APIView):
    @extend_schema(tags=TAG, summary="Newsletters (?status=&q=&page=)")
    def get(self, request):
        queryset = Newsletter.objects.select_related("created_by", "sent_by")
        wanted = request.query_params.get("status", "")
        if wanted in STATUSES:
            queryset = queryset.filter(status=wanted)
        q = request.query_params.get("q", "").strip()
        if q:
            queryset = queryset.filter(Q(title__icontains=q) | Q(subject__icontains=q))
        queryset = queryset.order_by("-updated_at")
        paginator = PagePagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        stats = services.counts(Newsletter.objects.filter(pk__in=[n.pk for n in page]))
        school = self.sender_school()
        return paginator.get_paginated_response(
            [newsletter_data(n, school, stats.get(n.pk)) for n in page]
        )

    @extend_schema(tags=TAG, summary="Start a newsletter (a draft)")
    def post(self, request):
        newsletter = services.save(
            None,
            request.data,
            school=self.sender_school(),
            account=self.sender_account(),
            user=request.user,
            request=request,
        )
        return self._one(newsletter, status=status.HTTP_201_CREATED)


class DetailBase(NewsletterBase, APIView):
    @extend_schema(tags=TAG, summary="A newsletter, with its stats")
    def get(self, request, newsletter_id):
        return self._one(self._newsletter(newsletter_id))

    @extend_schema(tags=TAG, summary="Change a draft or a scheduled newsletter")
    def put(self, request, newsletter_id):
        newsletter = services.save(
            self._newsletter(newsletter_id),
            request.data,
            school=self.sender_school(),
            account=self.sender_account(),
            user=request.user,
            request=request,
        )
        return self._one(newsletter)

    @extend_schema(tags=TAG, summary="Delete a newsletter")
    def delete(self, request, newsletter_id):
        services.delete(self._newsletter(newsletter_id), user=request.user, request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ActionBase(NewsletterBase, APIView):
    action_name = ""

    @extend_schema(tags=TAG, summary="send, schedule, unschedule, test or duplicate")
    def post(self, request, newsletter_id):
        newsletter = self._newsletter(newsletter_id)
        school, account = self.sender_school(), self.sender_account()
        if self.action_name in ("send", "schedule"):
            self.check_may_send()
        if self.action_name == "send":
            newsletter = services.send_now(
                newsletter, school=school, account=account, user=request.user, request=request
            )
        elif self.action_name == "schedule":
            raw = request.data.get("scheduled_for")
            when = parse_datetime(raw) if isinstance(raw, str) else None
            newsletter = services.schedule(
                newsletter, when, school=school, account=account, user=request.user, request=request
            )
        elif self.action_name == "unschedule":
            newsletter = services.unschedule(newsletter, user=request.user, request=request)
        elif self.action_name == "test":
            to = request.data.get("to") or ([request.user.email] if request.user.email else [])
            sent = services.send_test(newsletter, to, school=school, user=request.user)
            return Response({"sent_to": sent})
        elif self.action_name == "duplicate":
            copy = services.duplicate(newsletter, user=request.user)
            return self._one(copy, status=status.HTTP_201_CREATED)
        return self._one(newsletter)


class RecipientsBase(NewsletterBase, APIView):
    @extend_schema(tags=TAG, summary="Who it went to (?status=&q=&page=)")
    def get(self, request, newsletter_id):
        newsletter = self._newsletter(newsletter_id)
        queryset = newsletter.recipients.all()
        wanted = request.query_params.get("status", "")
        if wanted == "opened":
            queryset = queryset.filter(opened_at__isnull=False)
        elif wanted == "clicked":
            queryset = queryset.filter(clicked_at__isnull=False)
        elif wanted == "unsubscribed":
            queryset = queryset.filter(unsubscribed_at__isnull=False)
        elif wanted in NewsletterRecipient.Status.values:
            queryset = queryset.filter(status=wanted)
        q = request.query_params.get("q", "").strip()
        if q:
            queryset = queryset.filter(
                Q(email__icontains=q) | Q(name__icontains=q) | Q(label__icontains=q)
            )
        paginator = PagePagination()
        page = paginator.paginate_queryset(queryset.order_by("name", "email"), request, view=self)
        return paginator.get_paginated_response(
            [
                {
                    "email": r.email,
                    "name": r.name,
                    "kind": r.kind,
                    "label": r.label,
                    "status": r.status,
                    "status_label": r.get_status_display(),
                    "error": r.error,
                    "sent_at": _iso(r.sent_at),
                    "opened_at": _iso(r.opened_at),
                    "clicked_at": _iso(r.clicked_at),
                    "opens": r.opens,
                    "clicks": r.clicks,
                    "unsubscribed_at": _iso(r.unsubscribed_at),
                }
                for r in page
            ]
        )


class PreviewBase(NewsletterBase, APIView):
    @extend_schema(tags=TAG, summary="Draw an email from a subject, preview text and blocks")
    def post(self, request):
        return Response(services.preview(self.sender_school(), request.data))


class EstimateBase(NewsletterBase, APIView):
    @extend_schema(tags=TAG, summary="How many people an audience reaches")
    def post(self, request):
        return Response(
            services.estimate(
                self.sender_school(), request.data.get("audience"), self.sender_account()
            )
        )


class ImageUploadBase(NewsletterBase, APIView):
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(tags=TAG, summary="Upload a picture for an image block (JPEG or PNG, 5 MB)")
    def post(self, request):
        upload = request.FILES.get("file")
        if upload is None:
            raise ApiError(
                "Choose a picture.", code="invalid", extra={"file": ["Choose a picture."]}
            )
        school = self.sender_school()
        image = images.save(upload, school_pk=school.pk if school else None, by=request.user)
        return Response(
            {
                "id": str(image.public_id),
                "url": services.identity.image_url(
                    services.identity.current(school), image.public_id
                ),
                "width": image.width,
                "height": image.height,
            },
            status=status.HTTP_201_CREATED,
        )


class UnsubscribedBase(NewsletterBase, APIView):
    @extend_schema(tags=TAG, summary="Addresses that don’t get newsletters (?q=&page=)")
    def get(self, request):
        queryset = Unsubscribe.objects.all()
        q = request.query_params.get("q", "").strip()
        if q:
            queryset = queryset.filter(Q(email__icontains=q) | Q(name__icontains=q))
        paginator = PagePagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(
            [
                {
                    "email": u.email,
                    "name": u.name,
                    "reason": u.reason,
                    "reason_label": u.get_reason_display(),
                    "at": _iso(u.created_at),
                }
                for u in page
            ]
        )

    @extend_schema(tags=TAG, summary="Let an address get newsletters again ({email})")
    def delete(self, request):
        email = request.data.get("email") if isinstance(request.data, dict) else None
        if not isinstance(email, str) or not unsubscribe.come_back(email):
            raise NotFoundError("That address isn’t on the list.")
        from apps.audit.services import record_event

        record_event("newsletters.resubscribed", actor=request.user, summary=email, request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class OptionsBase(NewsletterBase, APIView):
    def extra_options(self) -> dict:
        return {}

    @extend_schema(tags=TAG, summary="Whether sending and tracking are set up, and the choices")
    def get(self, request):
        school = self.sender_school()
        sender = services.identity.current(school)
        return Response(
            {
                "sending_on": transport.configured(),
                "tracking_on": tracking.configured(),
                "from": sender.from_email if transport.configured() else "",
                "reply_to": sender.reply_to,
                "my_email": request.user.email or "",
                "colour": sender.colour,
                **self.extra_options(),
            }
        )


# --- a school's ----------------------------------------------------------------------------------

VIEW, CREATE, EDIT, DELETE = (("newsletters", a) for a in ("view", "create", "edit", "delete"))
BY_METHOD = {"GET": VIEW, "POST": CREATE, "PUT": EDIT, "DELETE": DELETE}


class SchoolSide(SchoolViewMixin):
    permission_required = BY_METHOD

    def sender_school(self):
        return self.school

    def sender_account(self):
        return self.account

    def check_may_send(self) -> None:
        role = self.account.role
        if not (role.data_scope == "all" or role.is_system):
            raise exceptions.PermissionDenied("Only the office can send newsletters.")


class SchoolList(SchoolSide, ListBase):
    pass


class SchoolDetail(SchoolSide, DetailBase):
    pass


class SchoolAction(SchoolSide, ActionBase):
    permission_required = CREATE


class SchoolRecipients(SchoolSide, RecipientsBase):
    pass


class SchoolPreview(SchoolSide, PreviewBase):
    permission_required = VIEW


class SchoolEstimate(SchoolSide, EstimateBase):
    permission_required = VIEW


class SchoolImageUpload(SchoolSide, ImageUploadBase):
    pass


class SchoolUnsubscribed(SchoolSide, UnsubscribedBase):
    permission_required = {"GET": VIEW, "DELETE": EDIT}


class SchoolOptions(SchoolSide, OptionsBase):
    def extra_options(self) -> dict:
        from apps.academics.models import GradeLevel, SchoolClass
        from apps.campuses import services as campuses

        role = self.account.role
        mine = campuses.allowed(self.account)
        found = campuses.choices(self.account) if campuses.on() else []
        return {
            "may_send": role.data_scope == "all" or role.is_system,
            "levels": [
                {"id": str(level.public_id), "name": level.name}
                for level in GradeLevel.objects.order_by("position", "name")
            ],
            "classes": [
                {"id": str(c.public_id), "name": c.name, "level": str(c.level.public_id)}
                for c in SchoolClass.objects.select_related("level")
            ],
            "campuses": found,
            "campus_limited": mine is not None,
        }


# --- KenteEdu's (the console) ------------------------------------------------------------------


class ConsoleSide(ConsoleViewMixin):
    permission_required = {
        "GET": roles.NEWSLETTERS_VIEW,
        "POST": roles.NEWSLETTERS_MANAGE,
        "PUT": roles.NEWSLETTERS_MANAGE,
        "DELETE": roles.NEWSLETTERS_MANAGE,
    }

    def sender_school(self):
        return None


class ConsoleList(ConsoleSide, ListBase):
    pass


class ConsoleDetail(ConsoleSide, DetailBase):
    pass


class ConsoleAction(ConsoleSide, ActionBase):
    permission_required = roles.NEWSLETTERS_MANAGE


class ConsoleRecipients(ConsoleSide, RecipientsBase):
    pass


class ConsolePreview(ConsoleSide, PreviewBase):
    permission_required = roles.NEWSLETTERS_VIEW


class ConsoleEstimate(ConsoleSide, EstimateBase):
    permission_required = roles.NEWSLETTERS_VIEW


class ConsoleImageUpload(ConsoleSide, ImageUploadBase):
    pass


class ConsoleUnsubscribed(ConsoleSide, UnsubscribedBase):
    pass


class ConsoleOptions(ConsoleSide, OptionsBase):
    def extra_options(self) -> dict:
        from apps.tenancy.models import Plan, School

        return {
            "may_send": True,
            "statuses": [
                {"value": value, "label": label}
                for value, label in (
                    ("trial", "Trial"),
                    ("active", "Active"),
                    ("read_only", "Read-only"),
                    ("suspended", "Suspended"),
                )
            ],
            "plans": [{"value": p.code, "label": p.label} for p in Plan.objects.order_by("pk")],
            "schools": [
                {"id": str(s.public_id), "name": s.name, "status": s.status}
                for s in School.objects.exclude(status__in=("draft", "archived")).order_by("name")
            ],
        }


# --- public: pictures, unsubscribing, Resend's webhook -----------------------------------------


def image_view(request, scope: str, image_id):
    """A picture in a sent email. Public: the id is random. Kept a year by browsers and mail
    services (a picture never changes; a new upload gets a new id)."""
    try:
        with services.in_scope(scope):
            image = NewsletterImage.objects.filter(public_id=image_id).first()
            content = images.read(image) if image is not None else None
    except LookupError:
        content = None
    if not content:
        return HttpResponse(status=404)
    response = HttpResponse(content, content_type=image.content_type)
    response["Cache-Control"] = "public, max-age=31536000, immutable"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@method_decorator(csrf_exempt, name="dispatch")
class UnsubscribeView(View):
    """GET: a page asking to confirm (link checkers open links: they mustn't unsubscribe
    anyone). POST: the button on that page, or the mail app's one-click unsubscribe."""

    def _page(self, request, context: dict, status_code: int = 200):
        context = {"product_name": settings.PRODUCT_NAME, **context}
        response = render(request, "newsletters/unsubscribe.html", context, status=status_code)
        # The page is plain HTML with its own styles and two forms: nothing else may load or
        # run, it can't be framed, and the signed link in its address is never sent on.
        response["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
            "frame-ancestors 'none'; base-uri 'none'"
        )
        response["Referrer-Policy"] = "no-referrer"
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response

    def _find(self, token: str):
        found = unsubscribe.read(token)
        if found is None:
            return None, None
        scope = f"s{found['s']}" if found["s"] else "p"
        return found, scope

    def get(self, request, token):
        return self._handle(request, token, action=None)

    def post(self, request, token):
        if request.POST.get("List-Unsubscribe") == "One-Click":
            return self._handle(request, token, action="leave", one_click=True)
        action = request.POST.get("action")
        return self._handle(
            request, token, action=action if action in ("leave", "return") else None
        )

    def _handle(self, request, token, *, action, one_click=False):
        found, scope = self._find(token)
        if found is None:
            return self._page(request, {"state": "bad"}, 404)
        try:
            with services.in_scope(scope) as school:
                sender = services.identity.current(school)
                if "t" in found:  # a test copy
                    if one_click:
                        return HttpResponse("This was a test.", content_type="text/plain")
                    return self._page(request, {"state": "test", "sender": sender.name})
                person = (
                    NewsletterRecipient.objects.select_related("newsletter")
                    .filter(pk=found.get("r"))
                    .first()
                )
                if person is None:
                    return self._page(request, {"state": "bad"}, 404)
                if action == "leave":
                    unsubscribe.leave(person)
                elif action == "return":
                    unsubscribe.come_back(person.email)
                    if person.unsubscribed_at:
                        person.unsubscribed_at = None
                        person.save(update_fields=["unsubscribed_at", "updated_at"])
                if one_click:
                    return HttpResponse("Unsubscribed.", content_type="text/plain")
                state = "left" if unsubscribe.is_unsubscribed(person.email) else "ask"
                if action == "return":
                    state = "back"
                return self._page(
                    request, {"state": state, "sender": sender.name, "email": person.email}
                )
        except LookupError:
            if one_click:
                return HttpResponse("Try again later.", status=503, content_type="text/plain")
            return self._page(request, {"state": "away"}, 503)


@method_decorator(csrf_exempt, name="dispatch")
class ResendWebhookView(View):
    """Resend → POST here for each event (sent, delivered, opened, clicked, bounced…)."""

    def post(self, request):
        if getattr(request, "school", None) is not None or not tracking.configured():
            return JsonResponse({"detail": "Not found."}, status=404)
        if not tracking.verify(request.body, request.headers):
            return JsonResponse({"detail": "Bad signature."}, status=401)
        event_id = request.headers.get("svix-id", "")
        if tracking.seen(event_id):
            return JsonResponse({"ok": True, "result": "seen"})
        try:
            payload = json.loads(request.body)
        except ValueError:
            return JsonResponse({"detail": "Not JSON."}, status=400)
        try:
            result = tracking.handle(payload if isinstance(payload, dict) else {})
        except Exception:
            logger.exception("Newsletter webhook failed")
            raise  # Resend tries again later
        tracking.mark_seen(event_id)
        return JsonResponse({"ok": True, "result": result})
