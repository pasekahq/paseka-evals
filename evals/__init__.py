"""Eval runner of paseka: turns the measurement files of a profile run into one JSON report."""


class InputError(Exception):
    """A usage, input or thresholds error: the run exits 2 and writes no report."""
