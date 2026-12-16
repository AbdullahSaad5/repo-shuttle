"""User-facing RepoShuttle errors."""


class CopierError(RuntimeError):
    """An expected error that can be shown without a traceback."""


class ValidationError(CopierError):
    """Invalid or unsafe user input."""


class RunStopped(CopierError):
    """The user chose to end the whole run."""
