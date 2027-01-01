"""Admission row dicts shared across the gateway session authority."""
from dataclasses import asdict


def admission_row(record):
    """The admission row dict of *record* (None stays None) that the drain, the settlement and the
    producers read; a claim's row keeps its ``transcript_mark``."""
    if record is None:
        return None
    row = asdict(record)
    row.pop('queued_owner_epoch', None)
    row.pop('batch', None)
    return row
