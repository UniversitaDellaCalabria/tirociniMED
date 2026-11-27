"""
Portable date filtering on DateTimeFields.

Datetimes are stored in UTC (USE_TZ=True). Filtering by a local calendar day
with lookups such as "__date" or "__day" makes the database convert every
stored value to the local time zone (CONVERT_TZ on MariaDB/MySQL, which needs
the time zone tables loaded there, otherwise it silently matches nothing).
Here the bounds are converted in Python instead, so the database only compares
UTC values with UTC values: same result on PostgreSQL, MariaDB/MySQL and
SQLite, and the column index can be used.
"""

import datetime

from django.utils import timezone


def local_day_start(day):
    """
    Returns the aware datetime of the start (00:00) of a local calendar day.

    Args:
        day: A datetime.date, meant in the current time zone.

    Returns:
        An aware datetime.datetime.
    """
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))


def local_day_range(date_from=None, date_to=None):
    """
    Returns the half-open range [start, end) covering local days from..to.

    Args:
        date_from: First local day included, or None (no lower bound).
        date_to: Last local day included, or None (no upper bound).

    Returns:
        A (start, end) tuple of aware datetimes or None: filter with
        "<field>__gte=start" and "<field>__lt=end".
    """
    start = local_day_start(date_from) if date_from else None
    end = local_day_start(date_to + datetime.timedelta(days=1)) if date_to else None
    return start, end


def local_day_filter(field, date_from=None, date_to=None):
    """
    Returns the filter kwargs selecting values of a DateTimeField whose local
    day is between date_from and date_to (both included, either optional).

    Args:
        field: The field path, e.g. "booking__availability__date_start".
        date_from: First local day included, or None.
        date_to: Last local day included, or None.

    Returns:
        A dict to pass to QuerySet.filter().
    """
    start, end = local_day_range(date_from, date_to)
    filters = {}
    if start is not None:
        filters[f"{field}__gte"] = start
    if end is not None:
        filters[f"{field}__lt"] = end
    return filters
