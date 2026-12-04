"""Whether a term's attendance and results can still change."""

from apps.core.errors import ApiError


class TermClosed(ApiError):
    status_code = 409
    default_code = "term_closed"


def ensure_open(term) -> None:
    """Closing a term (06/12) locks its registers, scores, assessments, approvals and report
    card remarks. A School Admin can reopen it from Academic setup."""
    if term is not None and term.closed_at is not None:
        raise TermClosed(
            f"{term.name} is closed, so its attendance and results are locked. "
            "A School Admin can reopen the term in Academic setup.",
            code="term_closed",
        )
