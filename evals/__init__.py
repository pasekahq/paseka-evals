"""Eval runner of paseka: turns the measurement files of a profile run into one JSON report."""

REPORT_KIND = "paseka-evals-profile-report"
REPORT_VERSION = 1


class InputError(Exception):
    """A usage, input or thresholds error: the run exits 2 and writes no report."""
