class SendError(Exception):
    def __init__(self, message: str, *, retryable: bool, status_code: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


def retry_delay(retries: int) -> int:
    return min(30 * 2**retries, 960)
