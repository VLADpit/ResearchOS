"""Controlled exceptions of the Open Access acquisition layer.

Like the other document services, these exceptions are independent of
FastAPI: mapping them to HTTP status codes is the API layer's responsibility
(see ``researchos.api.errors``). Source failures, missing PDFs and download
failures are deliberately distinct error types so the UI can explain what
went wrong.
"""


class OAError(Exception):
    """Base class for Open Access acquisition errors."""


class OAUrlNotAllowedError(OAError):
    """Raised when the requested URL is not a discovered Open Access candidate.

    Guards against the client asking the backend to download arbitrary URLs:
    only URLs published in the paper's own stored provider metadata are
    fetchable.
    """


class UnsafeUrlError(OAError):
    """Raised when a URL is rejected by the SSRF safety validator.

    Covers disallowed schemes, embedded credentials, and hosts that resolve
    to private, loopback, link-local, multicast or otherwise non-public IP
    addresses — including redirect targets and DNS answers that change
    between validations.
    """


class OADownloadError(OAError):
    """Raised when the remote PDF could not be downloaded.

    Network failures, non-success HTTP statuses and excessive redirect
    chains. The original exception stays attached as context; its message
    (which may contain the URL) is never persisted or returned to clients.
    """
