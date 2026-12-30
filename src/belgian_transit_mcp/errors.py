"""Errors a tool can report back to the model.

The adapters for iRail, De Lijn and STIB/MIVB raise one of these instead of leaking
httpx or parser exceptions. The server turns them into MCP tool errors, so the message
should tell the model what went wrong and, where possible, what to do about it.
"""


class TransitError(Exception):
    """Base class for expected, reportable failures."""


class ConfigError(TransitError):
    """A setting is invalid, or De Lijn rejected the API key."""


class CredentialStoreError(TransitError):
    """The operating system's credential store is missing or failing."""


class InvalidInputError(TransitError):
    """The tool arguments are well-formed, but can't be used, alone or together."""


class NotFoundError(TransitError):
    pass


class RateLimitedError(TransitError):
    """The upstream kept answering 429 after the allowed retries."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class UpstreamUnavailableError(TransitError):
    """The upstream timed out, refused the connection or kept failing with 5xx."""


class UpstreamError(TransitError):
    """The upstream answered, but with something we cannot use."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
