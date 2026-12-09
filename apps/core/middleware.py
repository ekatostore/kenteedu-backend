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
