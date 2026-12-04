"""Documents API (school addresses; the optional Documents module)."""

from datetime import timedelta

from django.conf import settings
from django.db.models import Count, Q
from django.http import HttpResponse, HttpResponseRedirect
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.core.errors import ApiError, NotFoundError
from apps.core.files import set_download
from apps.core.pagination import PagePagination

from . import serializers as s
from . import services, storage
from .models import CATEGORIES, Document, Folder

TAG = ["Documents"]
VIEW, CREATE = ("documents", "view"), ("documents", "create")


def _query(serializer_class, data, *, partial=False):
    found = serializer_class(data=data, partial=partial)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _document(view, document_id) -> Document:
    found = services.visible(view.account).filter(public_id=document_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that document.")
    return found


def _data(view, document: Document) -> dict:
    return s.document_data(document, can_change=services.can_change(view.account, document))


class OptionsView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="What you may do, the folders and the kinds of document")
    def get(self, request):
        account = self.account
        manages = services.manages(account)
        folders = Folder.objects.annotate(
            n=Count("documents", filter=Q(documents__deleted_at__isnull=True))
        )
        own = services.staff_record(account)
        children = services.students_choice(account) if services.family(account) else []
        return Response(
            {
                "manages": manages,
                "sees_students": services.sees_students(account),
                "keeps_staff_files": services.keeps_staff_files(account),
                "can_upload_staff": services.can_upload(account, "staff"),
                "family": services.family(account),
                "parent_upload": services.family(account)
                and "create" in account.permission_map().get("documents", []),
                "storage_on": storage.configured(),
                "max_mb": settings.DOCUMENTS_MAX_MB,
                "summary": services.summary(self.account) if manages else None,
                "folders": [s.folder_data(f, count=f.n) for f in folders],
                "categories": {
                    owner: [{"value": k, "label": v} for k, v in kinds.items()]
                    for owner, kinds in CATEGORIES.items()
                },
                "my_staff": (
                    {"id": str(own.public_id), "full_name": own.full_name} if own else None
                ),
                "children": [{"id": str(c.public_id), "full_name": c.full_name} for c in children],
            }
        )


SHOWS = ("library", "student", "staff", "mine", "review", "expiring")


class DocumentListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": CREATE}
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        tags=TAG,
        summary="Documents",
        parameters=[
            OpenApiParameter("show", enum=SHOWS),
            OpenApiParameter("student"),
            OpenApiParameter("staff"),
            OpenApiParameter("folder"),
            OpenApiParameter("q"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        rows = services.visible(self.account)
        show = params.get("show") or "library"
        today = timezone.localdate()
        if show == "library":
            rows = rows.filter(owner="library")
            if params.get("folder") == "none":
                rows = rows.filter(folder__isnull=True)
            elif params.get("folder"):
                rows = rows.filter(folder__public_id=params["folder"])
        elif show == "student":
            rows = rows.filter(owner="student")
            if params.get("student"):
                rows = rows.filter(student__public_id=params["student"])
        elif show == "staff":
            rows = rows.filter(owner="staff")
            if params.get("staff"):
                rows = rows.filter(staff__public_id=params["staff"])
        elif show == "mine":
            rows = rows.filter(owner="staff", staff__account=self.account)
        elif show == "review":
            rows = rows.filter(status=Document.Status.WAITING)
        elif show == "expiring":
            rows = rows.filter(
                expires_on__isnull=False, expires_on__lte=today + timedelta(days=services.SOON_DAYS)
            )
        for word in (params.get("q") or "").split()[:4]:
            rows = rows.filter(
                Q(title__icontains=word)
                | Q(filename__icontains=word)
                | Q(student__first_name__icontains=word)
                | Q(student__last_name__icontains=word)
                | Q(staff__first_name__icontains=word)
                | Q(staff__last_name__icontains=word)
            )
        order = ("expires_on",) if show == "expiring" else ("-created_at",)
        paginator = PagePagination()
        page = paginator.paginate_queryset(rows.order_by(*order), request, view=self)
        return paginator.get_paginated_response([_data(self, d) for d in page])

    @extend_schema(
        tags=TAG,
        summary="Upload a document (multipart: file plus the fields)",
        request={"multipart/form-data": s.UploadSerializer},
    )
    def post(self, request):
        upload = request.FILES.get("file")
        if upload is None:
            raise ApiError("Choose a file.", code="invalid", extra={"file": ["Choose a file."]})
        fields = {k: v for k, v in request.data.items() if k != "file"}
        for key in ("student", "staff", "folder", "expires_on"):
            if fields.get(key) == "":
                fields[key] = None
        values = _query(s.UploadSerializer, fields)
        document = services.upload(
            self.account, upload, values, school=self.school, request=request._request
        )
        return Response(_data(self, document), status=status.HTTP_201_CREATED)


class DocumentDetailView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="A document")
    def get(self, request, document_id):
        return Response(_data(self, _document(self, document_id)))

    @extend_schema(tags=TAG, summary="Change a document's details", request=s.UpdateSerializer)
    def patch(self, request, document_id):
        values = _query(s.UpdateSerializer, request.data, partial=True)
        document = services.update(
            self.account, _document(self, document_id), values, request=request._request
        )
        return Response(_data(self, document))

    @extend_schema(tags=TAG, summary="Delete a document (to the Recycle bin)")
    def delete(self, request, document_id):
        services.delete(self.account, _document(self, document_id), request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


VIEWABLE = frozenset({"application/pdf", "image/png", "image/jpeg"})


class DownloadView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(
        tags=TAG,
        summary="Download: a short-lived link to the file (or the file itself locally)",
        responses={(200, "application/octet-stream"): bytes},
    )
    def get(self, request, document_id):
        document = _document(self, document_id)
        link, content = services.download(document)
        if link:
            return HttpResponseRedirect(link)
        response = HttpResponse(content, content_type=document.content_type)
        # Only PDFs and pictures open in the browser; anything else is always saved.
        inline = request.query_params.get("view") == "1" and document.content_type in VIEWABLE
        return set_download(response, document.filename, inline=inline)


class ReviewView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(
        tags=TAG, summary="Accept or reject a parent's upload", request=s.ReviewSerializer
    )
    def post(self, request, document_id):
        values = _query(s.ReviewSerializer, request.data)
        document = services.review(
            self.account,
            _document(self, document_id),
            values["decision"],
            note=values.get("note", ""),
            school=self.school,
            request=request._request,
        )
        return Response(_data(self, document))


class FolderListView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Add a library folder", request=s.FolderSerializer)
    def post(self, request):
        values = _query(s.FolderSerializer, request.data)
        folder = services.save_folder(self.account, values, request=request._request)
        return Response(s.folder_data(folder), status=status.HTTP_201_CREATED)


class FolderDetailView(SchoolViewMixin, APIView):
    permission_required = VIEW

    def _folder(self, folder_id) -> Folder:
        found = Folder.objects.filter(public_id=folder_id).first()
        if found is None:
            raise NotFoundError("We couldn’t find that folder.")
        return found

    @extend_schema(tags=TAG, summary="Rename a folder", request=s.FolderSerializer)
    def patch(self, request, folder_id):
        values = _query(s.FolderSerializer, request.data, partial=True)
        folder = services.save_folder(
            self.account, values, folder=self._folder(folder_id), request=request._request
        )
        return Response(s.folder_data(folder, count=folder.documents.count()))

    @extend_schema(tags=TAG, summary="Delete an empty folder")
    def delete(self, request, folder_id):
        services.delete_folder(self.account, self._folder(folder_id), request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)
