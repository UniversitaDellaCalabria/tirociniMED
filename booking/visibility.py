"""
What is usable in the frontend, given the "active" flags.

An element with is_active = False is no longer visible or usable, and the
same holds for everything that depends on it:

- apprenticeship → activities → activity departments → slots, tutors;
- organization → site → department → activity departments in it;
- an inactive enrollment hides the apprenticeship from its student, an
  inactive tutor assignment removes the tutor from that activity
  department (the manager role follows the activity department).

What has already been done is kept (decided by the user, 2026-11-25):
certified attendances in a slot, activity department or structure that is
later deactivated still count for the progress, and the student still sees
them in the history with their diary. An inactive apprenticeship,
enrollment or activity hides everything, attendances included.

The Django admin is not affected: staff can always see and reactivate.

Every function takes an optional `prefix`, the lookup path from the
queried model to the object (e.g. "availability__" from a booking).
"""
from django.db.models import Q

# Lookups that must all be true for an activity department to be usable.
_ACTIVITY_DEPARTMENT = [
    "is_active",
    "activity__is_active",
    "activity__apprenticeship__is_active",
    "department__is_active",
    "department__site__is_active",
    "department__site__organization__is_active",
]


def _all_true(lookups, prefix):
    return Q(**{f"{prefix}{lookup}": True for lookup in lookups})


def enrollment_q(prefix=""):
    """Enrollments visible to their student: active, in an active apprenticeship."""
    return _all_true(["is_active", "apprenticeship__is_active"], prefix)


def activity_q(prefix=""):
    """Activities visible: active, in an active apprenticeship."""
    return _all_true(["is_active", "apprenticeship__is_active"], prefix)


def activity_department_q(prefix=""):
    """Activity departments usable: active, with active activity, apprenticeship and structures."""
    return _all_true(_ACTIVITY_DEPARTMENT, prefix)


def availability_q(prefix=""):
    """Slots usable: active, in a usable activity department."""
    return _all_true(["is_active"] + [f"activity_department__{lookup}" for lookup in _ACTIVITY_DEPARTMENT], prefix)


def tutor_q(prefix=""):
    """Tutor assignments usable: active, in a usable activity department."""
    return _all_true(["is_active"] + [f"activity_department__{lookup}" for lookup in _ACTIVITY_DEPARTMENT], prefix)


def visible_booking_q(prefix=""):
    """
    Bookings the student still sees: in a visible enrollment and an active
    activity (inactive slots and departments do not hide them, see above).
    """
    return enrollment_q(f"{prefix}enrollment__") & Q(
        **{f"{prefix}availability__activity_department__activity__is_active": True}
    )


def is_activity_department_usable(activity_department):
    """Python check of activity_department_q on one object (follows the relations)."""
    department = activity_department.department
    activity = activity_department.activity
    return all((
        activity_department.is_active,
        activity.is_active,
        activity.apprenticeship.is_active,
        department.is_active,
        department.site.is_active,
        department.site.organization.is_active,
    ))


def is_availability_usable(availability):
    """Python check of availability_q on one object."""
    return availability.is_active and is_activity_department_usable(availability.activity_department)


def is_enrollment_visible(enrollment):
    """Python check of enrollment_q on one object."""
    return enrollment.is_active and enrollment.apprenticeship.is_active
