"""Errors raised when an SMS or email couldn't be sent."""


class SendError(Exception):
    """`retryable` says whether trying again later could work (network down, provider busy)."""

    def __init__(self, message: str, *, retryable: bool, status_code: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


def retry_delay(retries: int) -> int:
    """Seconds before the next try: 30s, 1m, 2m, 4m, 8m, 16m — then the job gives up."""
    return min(30 * 2**retries, 960)
