# ---------------------------------------------------------------------------
# Part 7: typed errors for the core functions.
#
# The CLI and the API are TWO FRONT DOORS to the same controller (think
# kubectl vs the Kubernetes API server). The shared 'core_*' functions
# RETURN data and RAISE these exceptions; the CLI handlers wrap them and
# print, the API (api/main.py) wraps them and maps each type to an HTTP
# status code. 'quiet=True' means a lower-level helper already printed the
# details to the console, so the CLI wrapper should not print again - that
# keeps the CLI output byte-for-byte what it was before the refactor.
# ---------------------------------------------------------------------------
class CloudError(Exception):
    """Base for controller errors. str(e) is the human message."""
    def __init__(self, message, quiet=False):
        super().__init__(message)
        self.quiet = quiet


class SpecError(CloudError):
    """A service YAML is missing/broken. Carries the FULL display line
    (including its '[err] '/'ERROR:' prefix) so the CLI prints it verbatim."""


class NotFoundError(CloudError):
    """Unknown service / no replicas / no volumes (API: HTTP 404)."""


class ConflictError(CloudError):
    """Request conflicts with the service's nature, e.g. scaling a
    single-instance database (API: HTTP 409)."""


class BadInputError(CloudError):
    """Invalid value, e.g. replica count out of range (API: HTTP 400)."""


class DockerError(CloudError):
    """A docker command itself failed (API: HTTP 500)."""
