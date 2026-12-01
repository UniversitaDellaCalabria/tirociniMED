"""
How objects are written in the logs.

The logs are collected only by the University: users are written with their
personal data (codice fiscale, last and first name, email) next to the id,
and bookings, enrollments and diary entries also name their student. Free
texts (diary, notes) are written only by length.
"""

import logging

logger = logging.getLogger(__name__)


def describe_user(user):
    """
    Describes a user for the logs.

    Args:
        user: A User, an AnonymousUser or None.

    Returns:
        E.g. "User#12 RSSMRA80A01D086X Rossi Mario <mario.rossi@unical.it>",
        or "anonymous".
    """
    if user is None or getattr(user, "pk", None) is None:
        return "anonymous"
    parts = [f"User#{user.pk}", user.username]
    taxpayer_id = getattr(user, "taxpayer_id", None)
    if taxpayer_id and taxpayer_id.upper() != (user.username or "").upper():
        parts.append(f"CF {taxpayer_id}")
    name = " ".join(part for part in (user.last_name, user.first_name) if part)
    if name:
        parts.append(name)
    if user.email:
        parts.append(f"<{user.email}>")
    return " ".join(parts)


def _student(value):
    """The user a booking, enrollment or diary entry refers to, if any."""
    model = type(value).__name__
    if model == "Enrollment":
        return value.user
    if model == "ActivityUserBooking":
        return value.enrollment.user
    if model == "ActivityUserLogBook":
        return value.booking.enrollment.user
    return None


def describe(value):
    """
    Describes any value for the logs.

    Users with their personal data; model instances as "Model#pk" with their
    status, if any, and their student; texts only by length.

    Args:
        value: Any argument or result of a service.

    Returns:
        A short string.
    """
    pk = getattr(value, "pk", None)
    if pk is not None:
        if type(value).__name__ == "User":
            return describe_user(value)
        status = getattr(value, "status", None)
        text = f"{type(value).__name__}#{pk}"
        if status is not None:
            text += f"(status={status})"
        try:
            student = _student(value)
        except Exception:  # never break the caller because of the logs
            logger.debug("Student of %s not available", text, exc_info=True)
            student = None
        if student is not None:
            text += f" [{describe_user(student)}]"
        return text
    if isinstance(value, str):
        return f"<text, {len(value)} chars>"
    if value is None or isinstance(value, (bool, int)):
        return repr(value)
    return type(value).__name__
