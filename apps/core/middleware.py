"""Headers every API answer carries (security review, 3 Dec 2026).

- Cache-Control: no-store, unless the view chose otherwise (the logo, newsletter pictures and
  photos do). API answers hold school data: a shared computer's browser, or a proxy on the
  way, must not keep them.
- A Content-Security-Policy on JSON that allows nothing: if an answer is ever opened as a
  page, it can't run, load or be framed.
"""

API_PREFIX = "/api/"
LOCKED_DOWN = "default-src 'none'; frame-ancestors 'none'"


class ApiHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not request.path.startswith(API_PREFIX):
            return response
        if not response.has_header("Cache-Control"):
            response["Cache-Control"] = "no-store"
        kind = response.get("Content-Type", "")
        if kind.startswith("application/json") and not response.has_header(
            "Content-Security-Policy"
        ):
            response["Content-Security-Policy"] = LOCKED_DOWN
        return response
