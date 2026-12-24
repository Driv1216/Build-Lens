"""Failures every application service may raise."""


class PrerequisiteError(ValueError):
    """The caller asked for something this operation's documented preconditions rule out.

    Raise this instead of a bare ``ValueError``, which the API reports as an internal error.
    """
