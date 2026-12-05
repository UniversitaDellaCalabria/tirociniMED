"""
Business operations on bookings.

Views, admin actions and APIs should change bookings only through these
functions: they run in a transaction, lock the availability to count the
seats safely, and write the status history.
"""
import datetime
import functools
import logging
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.utils import formats, timezone
from django.utils.html import escape
from django.utils import translation
from django.utils.translation import gettext_lazy as _

import nh3

from apprenticeship.models import ApprenticeshipActivity

from core.log_format import describe, describe_user
from . import notifications, visibility
from .models import (
    ActivityAvailability,
    ActivityUserBooking,
    ActivityUserBookingStatus,
    ActivityUserLogBook,
    ActivityUserLogBookHistory,
    ActorRole,
    OVERLAP_STATUSES,
    SEAT_STATUSES,
    BookingStatus,
    Enrollment,
    LogBookAction,
    LogBookStatus,
    overlapping_bookings,
)


class BookingError(ValidationError):
    """An operation is not allowed by the booking rules."""


logger = logging.getLogger(__name__)


def logged(func):
    """
    Logs a service call: DEBUG when called, INFO when done, WARNING when
    refused by the rules (BookingError) or not permitted (PermissionDenied),
    ERROR with traceback for unexpected exceptions. Messages are in English.

    Args:
        func: The service function.

    Returns:
        The wrapped function.
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        described = ", ".join(describe(value) for value in (*args, *kwargs.values()))
        logger.debug("%s(%s) called", func.__name__, described)
        try:
            result = func(*args, **kwargs)
        except BookingError as error:
            with translation.override("en"):
                reason = "; ".join(str(message) for message in error.messages)
            logger.warning("%s(%s) refused: %s", func.__name__, described, reason)
            raise
        except PermissionDenied as error:
            with translation.override("en"):
                reason = str(error)
            logger.warning("%s(%s) not permitted: %s", func.__name__, described, reason)
            raise
        except Exception:
            logger.exception("%s(%s) failed", func.__name__, described)
            raise
        logger.info("%s(%s) done: %s", func.__name__, described, describe(result))
        return result

    return wrapper


# --- Helpers ---------------------------------------------------------------


def _lock_availability(availability):
    """
    Reloads the availability locking its row until the end of the transaction.

    Args:
        availability: The ActivityAvailability to lock.

    Returns:
        The locked ActivityAvailability.
    """
    return ActivityAvailability.objects.select_for_update().get(pk=availability.pk)


def _add_status(booking, status, user, notes=""):
    """
    Appends a status to the booking history (updating booking.status).

    Args:
        booking: The ActivityUserBooking.
        status: The new BookingStatus.
        user: The user making the change.
        notes: Optional notes.

    Returns:
        The created ActivityUserBookingStatus.
    """
    return ActivityUserBookingStatus.objects.create(
        booking=booking, status=status, notes=notes, created_by=user, updated_by=user
    )


def can_certify(user, activity_department):
    """
    Checks if a user can certify the bookings of an activity in a department.

    Args:
        user: The user to check.
        activity_department: The ActivityDepartment.

    Returns:
        True if the user is the manager or an active tutor of the activity
        department, and the activity department is usable (see
        booking.visibility). Superusers have no special rights: they must
        be explicitly assigned as manager or tutor.
    """
    if not visibility.is_activity_department_usable(activity_department):
        return False
    if activity_department.manager_id == user.pk:
        return True
    return activity_department.tutors.filter(user=user, is_active=True).exists()


def _check_booking_user(user, booking):
    """
    Raises PermissionDenied if the user is not the owner of the booking.

    Args:
        user: The user making the change.
        booking: The ActivityUserBooking.

    Raises:
        PermissionDenied: If the user is not the enrolled user of the booking.
    """
    if booking.enrollment.user_id != user.pk:
        raise PermissionDenied(_("Users can change only their own bookings."))


def _check_tutor(user, booking):
    """
    Raises PermissionDenied if the user is not the manager or a tutor of
    the booked activity department.

    Args:
        user: The user making the change.
        booking: The ActivityUserBooking.

    Raises:
        PermissionDenied: If the user is not allowed.
    """
    if not can_certify(user, booking.availability.activity_department):
        raise PermissionDenied(_("Only the manager or a tutor of the activity department can do this."))
    if not (booking.availability.is_active and visibility.is_enrollment_visible(booking.enrollment)):
        raise BookingError(_("This availability is not active."))


def _check_apprenticeship_open(availability):
    """
    Raises BookingError if the apprenticeship of the slot is over, or the
    slot is outside the apprenticeship period.

    Args:
        availability: The ActivityAvailability being booked.

    Raises:
        BookingError: If bookings are no longer possible.
    """
    apprenticeship = availability.activity_department.activity.apprenticeship
    if timezone.localdate() > apprenticeship.date_end:
        raise BookingError(_("The apprenticeship is over: bookings are no longer possible."))
    if availability.ends_after_apprenticeship():
        raise BookingError(_("This slot ends after the end of the apprenticeship."))
    if availability.starts_before_apprenticeship():
        raise BookingError(_("This slot starts before the start of the apprenticeship."))


# Bookings that count towards the per-activity limit: everything except
# absences and cancelled bookings (queued ones count, so the queue cannot
# be used to hoard slots).
LIMITED_STATUSES = [BookingStatus.CONFIRMED, BookingStatus.CERTIFIED, BookingStatus.QUEUED]


def active_bookings_count(enrollment, activity):
    """
    Counts the bookings of an enrollment that count towards the limit of an
    activity (at most activity.min_entries).

    Args:
        enrollment: The Enrollment.
        activity: The ApprenticeshipActivity.

    Returns:
        The number of confirmed, certified and queued bookings of the
        activity; confirmed and queued ones only in usable slots (see
        booking.visibility).
    """
    return enrollment.bookings.filter(
        _done_or_usable(),
        availability__activity_department__activity=activity,
        status__in=LIMITED_STATUSES,
    ).count()


def _done_or_usable():
    """Bookings certified, or in a usable slot: the others no longer bind the student."""
    return Q(status=BookingStatus.CERTIFIED) | visibility.availability_q("availability__")


def booked_in_other_department(enrollment, activity_department):
    """
    Checks if the enrollment has bookings of the same activity in another
    department. A user chooses the department with the first booking and
    is bound to it while any booking of the activity is not cancelled.
    Departments no longer usable (see booking.visibility) do not bind.

    Args:
        enrollment: The Enrollment.
        activity_department: The ActivityDepartment being booked.

    Returns:
        True if a booking not DELETED exists for the same activity in a
        different department.
    """
    return (
        enrollment.bookings
        .filter(
            visibility.activity_department_q("availability__activity_department__"),
            availability__activity_department__activity_id=activity_department.activity_id,
        )
        .exclude(availability__activity_department=activity_department)
        .exclude(status=BookingStatus.DELETED)
        .exists()
    )


def _check_no_overlap(user_id, availability, message):
    """
    Raises BookingError if the user has another booking, in any
    apprenticeship, whose slot overlaps the availability.

    Args:
        user_id: The primary key of the user.
        availability: The ActivityAvailability being booked.
        message: The error message, telling who has the overlap.

    Raises:
        BookingError: If an overlapping booking exists.
    """
    other = (
        overlapping_bookings(user_id, availability.date_start, availability.date_end, availability.pk)
        .filter(_done_or_usable())
        .select_related("availability__activity_department")
        .first()
    )
    if other is not None:
        raise BookingError(message % {"slot": other.availability})


# --- Operations ------------------------------------------------------------


@logged
@transaction.atomic
def book(enrollment, availability, user):
    """
    Books an availability for an enrolled user.

    The booking is CONFIRMED if there is a free seat, otherwise QUEUED.
    A booking previously cancelled (DELETED) is reused.

    Args:
        enrollment: The Enrollment of the user.
        availability: The ActivityAvailability to book.
        user: The user making the booking: must be the enrolled user.

    Returns:
        The ActivityUserBooking, with its new status.

    Raises:
        PermissionDenied: If the user is not the enrolled user.
        BookingError: If the booking is not allowed.
    """
    if enrollment.user_id != user.pk:
        raise PermissionDenied(_("Users can book only for themselves."))
    availability = _lock_availability(availability)
    activity_department = availability.activity_department
    activity = activity_department.activity

    if not visibility.is_enrollment_visible(enrollment):
        raise BookingError(_("The enrollment is not active."))
    if not visibility.is_availability_usable(availability):
        raise BookingError(_("This availability is not active."))
    if enrollment.apprenticeship_id != activity.apprenticeship_id:
        raise BookingError(_("This availability does not belong to the apprenticeship of the enrollment."))
    if availability.date_start <= timezone.now():
        raise BookingError(_("This availability has already started."))
    _check_apprenticeship_open(availability)
    if booked_in_other_department(enrollment, activity_department):
        raise BookingError(_("This activity is already booked in another department."))
    if active_bookings_count(enrollment, activity) >= activity.min_entries:
        raise BookingError(
            _("You already have %(count)s bookings for this activity: the required attendances.")
            % {"count": activity.min_entries}
        )
    _check_no_overlap(user.pk, availability, _("This slot overlaps another of your bookings: %(slot)s."))

    booking, created = ActivityUserBooking.objects.get_or_create(
        enrollment=enrollment,
        availability=availability,
        defaults={"created_by": user, "updated_by": user},
    )
    if not created:
        if booking.status not in (None, BookingStatus.DELETED):
            raise BookingError(_("This availability is already booked."))
        booking.updated_by = user
        booking.save(update_fields=["updated_by", "updated_at"])

    status = BookingStatus.CONFIRMED if availability.free_seats() > 0 else BookingStatus.QUEUED
    _add_status(booking, status, user)
    notifications.booking_saved(booking)
    return booking


def booking_cancel_until(booking, availability=None):
    """
    Returns until when the student can cancel a booking.

    Args:
        booking: The CONFIRMED or QUEUED ActivityUserBooking.
        availability: Its ActivityAvailability, if already loaded.

    Returns:
        The cancellation deadline of the slot for a confirmed booking, the
        start of the slot for a queued one (it takes no seat).
    """
    availability = availability or booking.availability
    if booking.status == BookingStatus.QUEUED:
        return availability.date_start
    return availability.cancellation_deadline()


@logged
@transaction.atomic
def cancel(booking, user, notes=""):
    """
    Cancels a confirmed booking until the cancellation deadline
    (cancellation_hours of the apprenticeship before the availability
    starts), or a queued one until the start of the availability (a queued
    booking takes no seat, so the deadline does not apply).

    If a confirmed booking is cancelled, the users in the queue are
    notified by email that a seat is free (see notify_queue).

    Args:
        booking: The ActivityUserBooking to cancel.
        user: The user making the change: must be the booking user.
        notes: Optional notes.

    Returns:
        The ActivityUserBooking, with status DELETED.

    Raises:
        PermissionDenied: If the user is not the booking user.
        BookingError: If the booking cannot be cancelled.
    """
    _check_booking_user(user, booking)
    availability = _lock_availability(booking.availability)
    booking.refresh_from_db()

    if booking.status not in (BookingStatus.CONFIRMED, BookingStatus.QUEUED):
        raise BookingError(_("Only confirmed or queued bookings can be cancelled."))
    if timezone.now() >= booking_cancel_until(booking, availability):
        raise BookingError(_("The deadline to cancel this booking has passed."))

    freed_seat = booking.status == BookingStatus.CONFIRMED
    _add_status(booking, BookingStatus.DELETED, user, notes)
    if freed_seat:
        # The emails are sent only if the cancellation is committed (notifications.send).
        notify_queue(availability)
    notifications.booking_cancelled(booking)
    return booking


@logged
@transaction.atomic
def cancel_on_behalf(booking, user, notes):
    """
    Cancels a confirmed or queued booking on behalf of the student (e.g.
    when the cancellation deadline has passed), until the start of the slot.

    Allowed to the manager and the active tutors of the activity
    department of the slot. The reason is required: it is recorded in the
    status history and sent to the student. As in cancel, if a confirmed
    booking is cancelled the users in the queue are notified that a seat
    is free; the student can then book again.

    Args:
        booking: The ActivityUserBooking to cancel.
        user: The manager or tutor making the change.
        notes: The reason of the cancellation (required).

    Returns:
        The ActivityUserBooking, with status DELETED.

    Raises:
        PermissionDenied: If the user is not the manager or a tutor of the
            activity department.
        BookingError: If the reason is missing or the booking cannot be
            cancelled.
    """
    availability = _lock_availability(booking.availability)
    booking.refresh_from_db()
    _check_tutor(user, booking)
    notes = (notes or "").strip()
    if not notes:
        raise BookingError(_("The reason of the cancellation is required."))
    if booking.status not in (BookingStatus.CONFIRMED, BookingStatus.QUEUED):
        raise BookingError(_("Only confirmed or queued bookings can be cancelled."))
    if availability.date_start <= timezone.now():
        raise BookingError(_("This availability has already started."))

    freed_seat = booking.status == BookingStatus.CONFIRMED
    _add_status(booking, BookingStatus.DELETED, user, notes)
    if freed_seat:
        # The emails are sent only if the cancellation is committed (notifications.send).
        notify_queue(availability)
    notifications.booking_cancelled_on_behalf(booking, user, notes)
    return booking


@logged
@transaction.atomic
def confirm_from_queue(booking, user):
    """
    Confirms a queued booking, if a seat is free.

    The users in the queue are notified when a seat becomes free: the
    first one confirming takes it.

    Args:
        booking: The QUEUED ActivityUserBooking.
        user: The user confirming: must be the booking user.

    Returns:
        The ActivityUserBooking, with status CONFIRMED.

    Raises:
        PermissionDenied: If the user is not the booking user.
        BookingError: If the booking is not queued, the availability has
            started or no seat is free.
    """
    _check_booking_user(user, booking)
    availability = _lock_availability(booking.availability)
    booking.refresh_from_db()

    if booking.status != BookingStatus.QUEUED:
        raise BookingError(_("Only queued bookings can be confirmed."))
    if not (visibility.is_enrollment_visible(booking.enrollment) and visibility.is_availability_usable(availability)):
        raise BookingError(_("This availability is not active."))
    if availability.date_start <= timezone.now():
        raise BookingError(_("This availability has already started."))
    _check_apprenticeship_open(availability)
    if availability.free_seats() <= 0:
        raise BookingError(_("No seat is free for this availability."))
    _check_no_overlap(user.pk, availability, _("This slot overlaps another of your bookings: %(slot)s."))

    _add_status(booking, BookingStatus.CONFIRMED, user)
    notifications.booking_saved(booking)
    return booking


@logged
def notify_queue(availability):
    """
    Emails the users in the queue of an availability that a seat is free.

    Args:
        availability: The ActivityAvailability with a free seat.

    Returns:
        The number of users notified (with an email address); none if the
        slot is no longer usable (see booking.visibility).
    """
    if not visibility.is_availability_usable(availability):
        return 0
    return notifications.seat_freed(availability)


@logged
@transaction.atomic
def certify(booking, user, notes=""):
    """
    Certifies the attendance of a confirmed booking, once it has started.

    Args:
        booking: The ActivityUserBooking to certify.
        user: The tutor certifying.
        notes: Optional notes.

    Returns:
        The ActivityUserBooking, with status CERTIFIED.

    Raises:
        PermissionDenied: If the user is not a tutor of the activity.
        BookingError: If the booking cannot be certified.
    """
    booking = ActivityUserBooking.objects.select_for_update().get(pk=booking.pk)
    _check_tutor(user, booking)
    if booking.status != BookingStatus.CONFIRMED:
        raise BookingError(_("Only confirmed bookings can be certified."))
    if booking.availability.date_start > timezone.now():
        raise BookingError(_("This availability has not started yet."))
    _add_status(booking, BookingStatus.CERTIFIED, user, notes)
    notifications.attendance_recorded(booking)
    _notify_if_completed(booking.enrollment)
    return booking


@logged
@transaction.atomic
def mark_absent(booking, user, justified=False, notes=""):
    """
    Marks a confirmed booking as absent, once it has started.

    An ABSENT booking can later be changed to JUSTIFIED_ABSENT.

    Args:
        booking: The ActivityUserBooking.
        user: The tutor making the change.
        justified: True for JUSTIFIED_ABSENT, False for ABSENT.
        notes: Optional notes (e.g. the justification).

    Returns:
        The ActivityUserBooking, with the new status.

    Raises:
        PermissionDenied: If the user is not a tutor of the activity.
        BookingError: If the change is not allowed.
    """
    booking = ActivityUserBooking.objects.select_for_update().get(pk=booking.pk)
    _check_tutor(user, booking)
    allowed = [BookingStatus.CONFIRMED]
    if justified:
        allowed.append(BookingStatus.ABSENT)
    if booking.status not in allowed:
        raise BookingError(_("The current status of the booking does not allow this change."))
    if booking.availability.date_start > timezone.now():
        raise BookingError(_("This availability has not started yet."))
    status = BookingStatus.JUSTIFIED_ABSENT if justified else BookingStatus.ABSENT
    _add_status(booking, status, user, notes)
    notifications.attendance_recorded(booking)
    return booking


@logged
@transaction.atomic
def add_walk_in(enrollment, availability, user, notes=""):
    """
    Adds as present a student who came to a started slot without a booking.

    Allowed only if a seat is free, i.e. freed by an absent student. The
    booking is created by the tutor and certified at once; the department
    rule applies as for normal bookings.

    Args:
        enrollment: The Enrollment of the student.
        availability: The started ActivityAvailability.
        user: The tutor or manager of the activity department.
        notes: Optional notes.

    Returns:
        The CERTIFIED ActivityUserBooking.

    Raises:
        PermissionDenied: If the user is not the manager or a tutor of
            the activity department.
        BookingError: If the student cannot be added.
    """
    availability = _lock_availability(availability)
    activity_department = availability.activity_department
    if not can_certify(user, activity_department):
        raise PermissionDenied(_("Only the manager or a tutor of the activity department can do this."))
    if not visibility.is_enrollment_visible(enrollment):
        raise BookingError(_("The enrollment is not active."))
    if not availability.is_active:
        raise BookingError(_("This availability is not active."))
    if enrollment.apprenticeship_id != activity_department.activity.apprenticeship_id:
        raise BookingError(_("This availability does not belong to the apprenticeship of the enrollment."))
    if availability.date_start > timezone.now():
        raise BookingError(_("This availability has not started yet."))
    if booked_in_other_department(enrollment, activity_department):
        raise BookingError(_("This activity is already booked in another department."))

    booking, created = ActivityUserBooking.objects.get_or_create(
        enrollment=enrollment,
        availability=availability,
        defaults={"created_by": user, "updated_by": user},
    )
    if not created and booking.status not in (None, BookingStatus.DELETED):
        raise BookingError(_("This student is already booked for this slot."))
    if availability.free_seats() <= 0:
        raise BookingError(_("No seat is free: a student can be added only in place of an absent one."))
    _check_no_overlap(
        enrollment.user_id, availability, _("This slot overlaps another booking of the student: %(slot)s.")
    )

    _add_status(booking, BookingStatus.CONFIRMED, user, notes or _("Added by the tutor in presence."))
    _add_status(booking, BookingStatus.CERTIFIED, user)
    notifications.attendance_recorded(booking)
    _notify_if_completed(enrollment)
    return booking


# Statuses an attendance can be corrected from and to. CONFIRMED means
# "attendance to be recorded again" by the tutor.
ATTENDANCE_STATUSES = [BookingStatus.CERTIFIED, BookingStatus.ABSENT, BookingStatus.JUSTIFIED_ABSENT]
CORRECTION_STATUSES = [BookingStatus.CONFIRMED, *ATTENDANCE_STATUSES]


@logged
@transaction.atomic
def correct_attendance(booking, user, status, notes):
    """
    Corrects a recorded attendance (staff only), e.g. a wrong "present".

    A certified attendance with diary entries (not deleted) cannot lose
    its certification. A correction that takes a seat again (e.g. absent →
    present) needs a free seat in the slot.

    Args:
        booking: The ActivityUserBooking with a recorded attendance.
        user: A staff user.
        status: The correct BookingStatus, one of CORRECTION_STATUSES.
        notes: Why the attendance is corrected (required).

    Returns:
        The ActivityUserBooking, with the new status.

    Raises:
        PermissionDenied: If the user is not staff.
        BookingError: If the correction is not allowed.
    """
    if not user.is_staff:
        raise PermissionDenied(_("Only staff users can correct attendances."))
    booking = ActivityUserBooking.objects.select_for_update().get(pk=booking.pk)
    if booking.status not in ATTENDANCE_STATUSES:
        raise BookingError(_("Only recorded attendances can be corrected."))
    if status not in CORRECTION_STATUSES:
        raise BookingError(_("Choose a valid attendance status."))
    if status == booking.status:
        raise BookingError(_("The attendance already has this status."))
    if not (notes or "").strip():
        raise BookingError(_("Write why the attendance is corrected."))
    has_diary = booking.log_entries.filter(deleted_at__isnull=True).exists()
    if booking.status == BookingStatus.CERTIFIED and has_diary:
        raise BookingError(
            _("This attendance has diary entries: its certification cannot be removed.")
        )
    if status in SEAT_STATUSES and booking.status not in SEAT_STATUSES:
        availability = _lock_availability(booking.availability)
        if availability.free_seats() <= 0:
            raise BookingError(_("No seat is free in this slot: the attendance cannot take a seat again."))
    if status in OVERLAP_STATUSES and booking.status not in OVERLAP_STATUSES:
        _check_no_overlap(
            booking.enrollment.user_id,
            booking.availability,
            _("This slot overlaps another booking of the student: %(slot)s."),
        )
    _add_status(booking, status, user, _("Correction: %(notes)s") % {"notes": notes.strip()})
    notifications.attendance_recorded(booking, corrected=True)
    _notify_if_completed(booking.enrollment)
    return booking


# --- Slots ----------------------------------------------------------------

# Maximum number of slots created by one generation (protects from typos).
MAX_GENERATED_SLOTS = 500


@logged
@transaction.atomic
def generate_availabilities(
    activity_department, user, date_from, date_to, weekdays, time_start, time_end, max_users, description=""
):
    """
    Creates recurring slots of an activity department: one slot for each
    chosen weekday between date_from and date_to, from time_start to time_end.

    The whole range must be within the apprenticeship period, and every slot
    is validated as when created in the admin. Slots with the same start
    as an existing one are skipped. All or nothing: on any error no slot
    is created.

    Args:
        activity_department: The ActivityDepartment of the slots.
        user: The staff user creating the slots.
        date_from: First day (date).
        date_to: Last day (date).
        weekdays: Iterable of weekday numbers (0 = Monday ... 6 = Sunday).
        time_start: Start time of each slot (time).
        time_end: End time of each slot (time), after time_start.
        max_users: Seats of each slot.
        description: Optional description of each slot (e.g. seminar).

    Returns:
        A tuple (created slots, number of skipped duplicates).

    Raises:
        PermissionDenied: If the user is not staff.
        BookingError: If the parameters are not valid.
    """
    if not user.is_staff:
        raise PermissionDenied(_("Only staff users can generate slots."))
    apprenticeship = activity_department.activity.apprenticeship
    weekdays = sorted({int(day) for day in weekdays})
    if not weekdays or any(day not in range(7) for day in weekdays):
        raise BookingError(_("Choose at least one day of the week."))
    if date_from > date_to:
        raise BookingError(_("The first day must not be after the last day."))
    if time_end <= time_start:
        raise BookingError(_("The end time must be after the start time."))
    if max_users < 1:
        raise BookingError(_("Each slot needs at least one seat."))
    if date_from < apprenticeship.date_start or date_to > apprenticeship.date_end:
        raise BookingError(
            _("The days must be within the apprenticeship period (%(start)s – %(end)s).") % {
                "start": formats.date_format(apprenticeship.date_start, "SHORT_DATE_FORMAT"),
                "end": formats.date_format(apprenticeship.date_end, "SHORT_DATE_FORMAT"),
            }
        )

    days = [
        date_from + datetime.timedelta(days=offset)
        for offset in range((date_to - date_from).days + 1)
        if (date_from + datetime.timedelta(days=offset)).weekday() in weekdays
    ]
    if not days:
        raise BookingError(_("No day of the chosen weekdays falls in the period."))
    if len(days) > MAX_GENERATED_SLOTS:
        raise BookingError(
            _("Too many slots (%(count)s): create at most %(max)s at a time.") % {
                "count": len(days), "max": MAX_GENERATED_SLOTS,
            }
        )

    existing = set(
        ActivityAvailability.objects
        .filter(activity_department=activity_department)
        .values_list("date_start", flat=True)
    )
    created, skipped = [], 0
    for day in days:
        start = timezone.make_aware(datetime.datetime.combine(day, time_start))
        if start in existing:
            skipped += 1
            continue
        slot = ActivityAvailability(
            activity_department=activity_department,
            date_start=start,
            date_end=timezone.make_aware(datetime.datetime.combine(day, time_end)),
            max_users=max_users,
            description=description.strip(),
            created_by=user,
            updated_by=user,
        )
        try:
            # Same validation as the admin (apprenticeship period included).
            slot.full_clean()
        except ValidationError as error:
            raise BookingError(
                _("Slot of %(day)s: %(errors)s") % {
                    "day": formats.date_format(day, "SHORT_DATE_FORMAT"),
                    "errors": " ".join(error.messages),
                }
            )
        slot.save()
        created.append(slot)
    return created, skipped


# --- Log book --------------------------------------------------------------

# Formatting allowed in log book entries: everything else is removed.
LOG_ALLOWED_TAGS = {"p", "br", "strong", "em", "u", "ul", "ol", "li"}
# The editor output always starts with one of these blocks; anything else is plain text.
EDITOR_HTML = re.compile(r"^\s*<(p|ul|ol)[\s>]", re.IGNORECASE)


def sanitize_log(text):
    """
    Keeps only the minimal formatting allowed in log book entries.

    Args:
        text: The HTML sent by the editor (or plain text).

    Returns:
        The sanitized HTML, without attributes, styles, links or scripts.

    Raises:
        BookingError: If no text remains.
    """
    text = text or ""
    if not EDITOR_HTML.match(text):
        # Plain text (editor without JavaScript): one paragraph per line.
        text = "".join(f"<p>{escape(line)}</p>" for line in text.splitlines() if line.strip())
    cleaned = nh3.clean(text, tags=LOG_ALLOWED_TAGS, attributes={}).strip()
    if not nh3.clean(cleaned, tags=set()).strip():
        raise BookingError(_("The text of the log book entry is empty."))
    return cleaned


def _is_manager(user, booking):
    """
    Checks if the user is the manager of the booked activity department.

    Args:
        user: The user to check.
        booking: The ActivityUserBooking.

    Returns:
        True if the user is the manager.
    """
    return booking.availability.activity_department.manager_id == user.pk


def _log_event(entry, action, user, notes=""):
    """
    Appends an event to the history of a log book entry.

    Args:
        entry: The ActivityUserLogBook, with its current text.
        action: The LogBookAction.
        user: The user doing the action; their role (manager or tutor of the
            activity department) is recorded too.
        notes: Optional notes (e.g. why the entry was returned).

    Returns:
        The created ActivityUserLogBookHistory.
    """
    role = ActorRole.MANAGER if _is_manager(user, entry.booking) else ActorRole.TUTOR
    logger.info(
        "%s: %s by %s (%s)",
        describe(entry), LogBookAction(action).name.lower(), describe_user(user), ActorRole(role).name.lower(),
    )
    return ActivityUserLogBookHistory.objects.create(
        entry=entry, action=action, actor_role=role, log=entry.log, notes=notes, created_by=user, updated_by=user
    )


def _lock_log_entry(entry):
    """
    Reloads a log book entry locking its row, and checks it is not deleted.

    Args:
        entry: The ActivityUserLogBook.

    Returns:
        The locked ActivityUserLogBook.

    Raises:
        BookingError: If the entry is deleted.
    """
    entry = ActivityUserLogBook.objects.select_for_update().get(pk=entry.pk)
    if entry.is_deleted:
        raise BookingError(_("This log book entry has been deleted."))
    return entry


def _check_manager(user, booking):
    """
    Raises PermissionDenied if the user is not the manager of the booked
    activity department.

    Args:
        user: The user making the change.
        booking: The ActivityUserBooking.

    Raises:
        PermissionDenied: If the user is not the manager.
    """
    if not _is_manager(user, booking) or not visibility.is_activity_department_usable(
        booking.availability.activity_department
    ):
        raise PermissionDenied(_("Only the manager of the activity department can do this."))
    if not (booking.availability.is_active and visibility.is_enrollment_visible(booking.enrollment)):
        raise BookingError(_("This availability is not active."))


def _check_status(entry, *statuses):
    """
    Raises BookingError if the entry is not in one of the given statuses.

    Args:
        entry: The ActivityUserLogBook.
        *statuses: The allowed LogBookStatus values.

    Raises:
        BookingError: If the status is not allowed.
    """
    if entry.status not in statuses:
        raise BookingError(
            _("This is not allowed while the log book entry is %(status)s.") % {"status": entry.get_status_display()}
        )


def _check_taken_by(entry, user):
    """
    Raises BookingError if the entry is not taken in charge by the user.

    Args:
        entry: The TAKEN ActivityUserLogBook.
        user: The manager acting on it.

    Raises:
        BookingError: If another user took it in charge.
    """
    if entry.taken_by_id != user.pk:
        raise BookingError(_("Take the log book entry in charge first."))


def _take(entry, user):
    """Sets the entry as TAKEN in charge by the user (without saving)."""
    entry.status = LogBookStatus.TAKEN
    entry.taken_by = user
    entry.taken_at = timezone.now()


def _save_entry(entry, user, *fields):
    """Saves the given fields of an entry, with updated_by/updated_at."""
    entry.updated_by = user
    entry.save(update_fields=[*fields, "updated_by", "updated_at"])


@logged
@transaction.atomic
def add_log_entry(booking, user, log, group=None):
    """
    Writes a log book entry for a certified booking, after the end of its slot.

    Entries written by a tutor are DRAFT (see submit_log_entry); entries
    written by the manager of the activity department are VALIDATED at once.

    Args:
        booking: The ActivityUserBooking.
        user: The tutor or manager writing the entry.
        log: The text of the entry (HTML from the editor, sanitized here).
        group: Optional UUID shared by the entries written once for
            several students (see ActivityUserLogBook.group).

    Returns:
        The created ActivityUserLogBook.

    Raises:
        PermissionDenied: If the user is not the manager or a tutor of
            the activity department.
        BookingError: If the booking is not certified, the slot has not
            ended yet or the text is empty.
    """
    # Reload status and slot times: the caller's objects may be stale.
    booking = ActivityUserBooking.objects.select_related("availability__activity_department").get(pk=booking.pk)
    _check_tutor(user, booking)
    if booking.status != BookingStatus.CERTIFIED:
        raise BookingError(_("Log book entries can be written only for certified bookings."))
    if booking.availability.date_end > timezone.now():
        raise BookingError(_("Log book entries can be written only after the end of the slot."))
    entry = ActivityUserLogBook(
        booking=booking, log=sanitize_log(log), group=group, created_by=user, updated_by=user
    )
    by_manager = _is_manager(user, booking)
    if by_manager:
        entry.status = LogBookStatus.VALIDATED
        entry.validated_by = user
        entry.validated_at = timezone.now()
    entry.save()
    _log_event(entry, LogBookAction.CREATED, user)
    if by_manager:
        _log_event(entry, LogBookAction.VALIDATED, user)
    if by_manager:
        notifications.diary_validated(entry)
    return entry


@logged
@transaction.atomic
def edit_log_entry(entry, user, log):
    """
    Changes the text of a log book entry.

    A tutor can change only DRAFT entries; the manager DRAFT entries and the
    entries TAKEN in charge by them (to correct them before validating).

    Args:
        entry: The ActivityUserLogBook.
        user: The tutor or manager making the change.
        log: The new text (HTML from the editor, sanitized here).

    Returns:
        The updated ActivityUserLogBook.

    Raises:
        PermissionDenied: If the user is not the manager or a tutor of
            the activity department.
        BookingError: If the entry is deleted, or its status does not
            allow the change.
    """
    entry = _lock_log_entry(entry)
    _check_tutor(user, entry.booking)
    if _is_manager(user, entry.booking):
        _check_status(entry, LogBookStatus.DRAFT, LogBookStatus.TAKEN)
        if entry.status == LogBookStatus.TAKEN:
            _check_taken_by(entry, user)
    else:
        _check_status(entry, LogBookStatus.DRAFT)
    entry.log = sanitize_log(log)
    _save_entry(entry, user, "log")
    _log_event(entry, LogBookAction.EDITED, user)
    return entry


@logged
@transaction.atomic
def submit_log_entry(entry, user, notify=True):
    """
    Sends a DRAFT entry to the manager for review.

    Args:
        entry: The ActivityUserLogBook.
        user: The tutor (or manager) submitting.
        notify: False to skip the email to the manager (group operations
            send one summary instead).

    Returns:
        The SUBMITTED ActivityUserLogBook.

    Raises:
        PermissionDenied: If the user is not the manager or a tutor of
            the activity department.
        BookingError: If the entry is deleted or not a draft.
    """
    entry = _lock_log_entry(entry)
    _check_tutor(user, entry.booking)
    _check_status(entry, LogBookStatus.DRAFT)
    entry.status = LogBookStatus.SUBMITTED
    entry.submitted_by = user
    entry.submitted_at = timezone.now()
    _save_entry(entry, user, "status", "submitted_by", "submitted_at")
    _log_event(entry, LogBookAction.SUBMITTED, user)
    if notify:
        notifications.diary_submitted(entry)
    return entry


@logged
@transaction.atomic
def withdraw_log_entry(entry, user):
    """
    Withdraws the review request of a SUBMITTED entry, back to DRAFT.

    Not possible once the manager has taken the entry in charge.

    Args:
        entry: The ActivityUserLogBook.
        user: The tutor (or manager) withdrawing.

    Returns:
        The DRAFT ActivityUserLogBook.

    Raises:
        PermissionDenied: If the user is not the manager or a tutor of
            the activity department.
        BookingError: If the entry is deleted or not submitted.
    """
    entry = _lock_log_entry(entry)
    _check_tutor(user, entry.booking)
    if entry.status == LogBookStatus.TAKEN:
        raise BookingError(_("The manager has taken the entry in charge: the review request cannot be withdrawn."))
    _check_status(entry, LogBookStatus.SUBMITTED)
    entry.status = LogBookStatus.DRAFT
    entry.submitted_by = None
    entry.submitted_at = None
    _save_entry(entry, user, "status", "submitted_by", "submitted_at")
    _log_event(entry, LogBookAction.WITHDRAWN, user)
    return entry


@logged
@transaction.atomic
def take_log_entry(entry, user):
    """
    The manager takes a SUBMITTED entry in charge: from now on the tutor
    cannot withdraw, change or delete it, and the manager must validate it
    or return it. A new manager of the department can take over an entry
    taken in charge by a previous one.

    Args:
        entry: The ActivityUserLogBook.
        user: The manager of the activity department.

    Returns:
        The TAKEN ActivityUserLogBook.

    Raises:
        PermissionDenied: If the user is not the manager of the activity department.
        BookingError: If the entry is deleted, not submitted, or already
            taken in charge by the user.
    """
    entry = _lock_log_entry(entry)
    _check_manager(user, entry.booking)
    if entry.status == LogBookStatus.TAKEN and entry.taken_by_id == user.pk:
        raise BookingError(_("You have already taken this log book entry in charge."))
    _check_status(entry, LogBookStatus.SUBMITTED, LogBookStatus.TAKEN)
    _take(entry, user)
    _save_entry(entry, user, "status", "taken_by", "taken_at")
    _log_event(entry, LogBookAction.TAKEN, user)
    return entry


@logged
@transaction.atomic
def validate_log_entry(entry, user, notify_author=True):
    """
    Validates an entry taken in charge by the user.

    Args:
        entry: The ActivityUserLogBook to validate.
        user: The manager who took it in charge.
        notify_author: False to skip the email to the tutor who wrote it
            (group operations send one summary instead). The student is
            always notified.

    Returns:
        The VALIDATED ActivityUserLogBook.

    Raises:
        PermissionDenied: If the user is not the manager of the activity department.
        BookingError: If the entry is deleted or not taken in charge by the user.
    """
    entry = _lock_log_entry(entry)
    _check_manager(user, entry.booking)
    _check_status(entry, LogBookStatus.TAKEN)
    _check_taken_by(entry, user)
    entry.status = LogBookStatus.VALIDATED
    entry.validated_by = user
    entry.validated_at = timezone.now()
    _save_entry(entry, user, "status", "validated_by", "validated_at")
    _log_event(entry, LogBookAction.VALIDATED, user)
    notifications.diary_validated(entry, notify_author=notify_author)
    return entry


@logged
@transaction.atomic
def return_log_entry(entry, user, notes, notify=True):
    """
    Returns an entry taken in charge to the tutor (back to DRAFT), with a note.

    Args:
        entry: The ActivityUserLogBook.
        user: The manager who took it in charge.
        notes: Why the entry is returned (required).
        notify: False to skip the email to the tutor (group operations
            send one summary instead).

    Returns:
        The DRAFT ActivityUserLogBook.

    Raises:
        PermissionDenied: If the user is not the manager of the activity department.
        BookingError: If the entry is deleted, not taken in charge by the
            user, or the note is empty.
    """
    entry = _lock_log_entry(entry)
    _check_manager(user, entry.booking)
    _check_status(entry, LogBookStatus.TAKEN)
    _check_taken_by(entry, user)
    if not (notes or "").strip():
        raise BookingError(_("Write why the log book entry is returned."))
    entry.status = LogBookStatus.DRAFT
    entry.submitted_by = entry.submitted_at = None
    entry.taken_by = entry.taken_at = None
    _save_entry(entry, user, "status", "submitted_by", "submitted_at", "taken_by", "taken_at")
    _log_event(entry, LogBookAction.RETURNED, user, notes.strip())
    if notify:
        notifications.diary_returned(entry, notes.strip())
    return entry


@logged
@transaction.atomic
def cancel_log_validation(entry, user):
    """
    Cancels the validation of an entry: it goes back TAKEN in charge by the
    user, who can then correct it, validate it again or return it.

    Args:
        entry: The VALIDATED ActivityUserLogBook.
        user: The manager of the activity department.

    Returns:
        The TAKEN ActivityUserLogBook.

    Raises:
        PermissionDenied: If the user is not the manager of the activity department.
        BookingError: If the entry is deleted or not validated.
    """
    entry = _lock_log_entry(entry)
    _check_manager(user, entry.booking)
    _check_status(entry, LogBookStatus.VALIDATED)
    entry.validated_by = None
    entry.validated_at = None
    _take(entry, user)
    _save_entry(entry, user, "status", "validated_by", "validated_at", "taken_by", "taken_at")
    _log_event(entry, LogBookAction.VALIDATION_CANCELLED, user)
    return entry


@logged
@transaction.atomic
def delete_log_entry(entry, user):
    """
    Deletes a log book entry, keeping it in the database with its history.

    The manager can always delete; a tutor only DRAFT or SUBMITTED entries
    (not once taken in charge or validated).

    Args:
        entry: The ActivityUserLogBook.
        user: The tutor or manager deleting the entry.

    Returns:
        The deleted ActivityUserLogBook.

    Raises:
        PermissionDenied: If the user is not the manager or a tutor of
            the activity department.
        BookingError: If the entry is already deleted, or the tutor cannot
            delete it in its status.
    """
    entry = _lock_log_entry(entry)
    if not _is_manager(user, entry.booking):
        _check_tutor(user, entry.booking)
        if entry.status == LogBookStatus.VALIDATED:
            raise BookingError(_("A validated log book entry can be deleted only by the manager."))
        if entry.status == LogBookStatus.TAKEN:
            raise BookingError(_("The manager has taken the entry in charge: only the manager can delete it."))
    entry.deleted_by = user
    entry.deleted_at = timezone.now()
    _save_entry(entry, user, "deleted_by", "deleted_at")
    _log_event(entry, LogBookAction.DELETED, user)
    return entry


# --- Operations on several diary entries ----------------------------------


@dataclass
class GroupOutcome:
    """
    Result of an operation run on several items (entries or bookings):
    each one is done or refused on its own (partial execution).

    Attributes:
        done: The results of the items done (e.g. the updated entries).
        refused: (item, reasons) pairs of the items refused, with the
            messages telling why.
    """

    done: list
    refused: list


def _error_reasons(error):
    """Returns the messages of a BookingError or PermissionDenied."""
    if isinstance(error, ValidationError):
        return list(error.messages)
    return [str(error) or str(_("You are not allowed to do this."))]


def run_each(items, operation):
    """
    Runs an operation on each item, each one in its own transaction: a
    refused item does not stop or undo the others.

    Args:
        items: The items (entries or bookings).
        operation: A callable taking one item and returning its result.

    Returns:
        A GroupOutcome.
    """
    outcome = GroupOutcome(done=[], refused=[])
    for item in items:
        try:
            with transaction.atomic():
                outcome.done.append(operation(item))
        except (BookingError, PermissionDenied) as error:
            outcome.refused.append((item, _error_reasons(error)))
    return outcome


def mark_text_changes(entries):
    """
    Finds the common text of entries of the same group (the text written
    for all of them, i.e. the first version of the oldest entry) and sets
    entry.text_changed on the entries whose text is now different.

    Args:
        entries: ActivityUserLogBook entries of one group, with the history
            prefetched.

    Returns:
        The common text.
    """
    first = min(entries, key=lambda entry: (entry.created_at, entry.pk))
    created = [h for h in first.history.all() if h.action == LogBookAction.CREATED]
    common_text = created[0].log if created else first.log
    for entry in entries:
        entry.text_changed = entry.log != common_text
    return common_text


def new_log_group():
    """Returns a new group identifier for entries written for several students."""
    return uuid.uuid4()


def submit_log_entries(entries, user):
    """
    Submits several draft entries for review, with one summary email per manager.

    Args:
        entries: The ActivityUserLogBook entries.
        user: The tutor (or manager) submitting.

    Returns:
        A GroupOutcome with the submitted entries.
    """
    outcome = run_each(entries, lambda entry: submit_log_entry(entry, user, notify=False))
    notifications.diary_submitted_summary(outcome.done)
    return outcome


def withdraw_log_entries(entries, user):
    """Withdraws the review request of several entries (see withdraw_log_entry)."""
    return run_each(entries, lambda entry: withdraw_log_entry(entry, user))


def take_log_entries(entries, user):
    """Takes several entries in charge (see take_log_entry)."""
    return run_each(entries, lambda entry: take_log_entry(entry, user))


def validate_log_entries(entries, user):
    """
    Validates several entries: each student gets their email, each tutor
    who wrote some of them one summary.

    Args:
        entries: The ActivityUserLogBook entries.
        user: The manager who took them in charge.

    Returns:
        A GroupOutcome with the validated entries.
    """
    outcome = run_each(entries, lambda entry: validate_log_entry(entry, user, notify_author=False))
    notifications.diary_validated_summary(outcome.done)
    return outcome


def return_log_entries(entries, user, notes):
    """
    Returns several entries to the tutors with the same note, with one
    summary email per tutor.

    Args:
        entries: The ActivityUserLogBook entries.
        user: The manager who took them in charge.
        notes: Why the entries are returned (required).

    Returns:
        A GroupOutcome with the returned entries.
    """
    outcome = run_each(entries, lambda entry: return_log_entry(entry, user, notes, notify=False))
    notifications.diary_returned_summary(outcome.done, (notes or "").strip())
    return outcome


def cancel_log_validations(entries, user):
    """Cancels the validation of several entries (see cancel_log_validation)."""
    return run_each(entries, lambda entry: cancel_log_validation(entry, user))


def _notify_if_completed(enrollment):
    """
    Tells the student, once, that the apprenticeship requirements are met.

    Args:
        enrollment: The Enrollment whose progress may have changed.
    """
    enrollment = Enrollment.objects.select_for_update().select_related("apprenticeship", "user").get(pk=enrollment.pk)
    if enrollment.completed_notified_at or not enrollment_progress(enrollment).is_completed:
        return
    enrollment.completed_notified_at = timezone.now()
    enrollment.save(update_fields=["completed_notified_at"])
    notifications.apprenticeship_completed(enrollment)


# --- Progress --------------------------------------------------------------


@dataclass
class ActivityProgress:
    """Progress of an enrollment in one activity."""

    activity: ApprenticeshipActivity
    certified_entries: int

    @property
    def is_completed(self):
        """True if the certified entries reach the activity minimum."""
        return self.certified_entries >= self.activity.min_entries


@dataclass
class EnrollmentProgress:
    """Progress of an enrollment in its apprenticeship."""

    enrollment: Enrollment
    activities: list

    @property
    def earned_ects(self):
        """ECTS of the completed activities."""
        return sum((a.activity.ects for a in self.activities if a.is_completed), Decimal("0"))

    @property
    def min_ects(self):
        """ECTS needed to complete the apprenticeship."""
        return self.enrollment.apprenticeship.min_ects

    @property
    def is_completed(self):
        """
        True if the apprenticeship is completed.

        With min_ects = 0 every activity must be completed (an
        apprenticeship without activities is never completed), otherwise
        the earned ECTS must reach min_ects.
        """
        if self.min_ects == 0:
            return bool(self.activities) and all(a.is_completed for a in self.activities)
        return self.earned_ects >= self.min_ects


def enrollment_progress(enrollment):
    """
    Computes the progress of an enrollment.

    An activity is completed when its CERTIFIED bookings reach
    min_entries; its ECTS are then earned. The apprenticeship is
    completed when the earned ECTS reach min_ects.

    Args:
        enrollment: The Enrollment.

    Returns:
        An EnrollmentProgress.
    """
    bookings = "departments__availabilities__bookings"
    certified = Q(**{
        f"{bookings}__enrollment": enrollment,
        f"{bookings}__status": BookingStatus.CERTIFIED,
    })
    activities = (
        enrollment.apprenticeship.activities
        .filter(is_active=True)
        .select_related("sector")
        .annotate(certified_entries=Count(bookings, filter=certified))
    )
    return EnrollmentProgress(
        enrollment=enrollment,
        activities=[ActivityProgress(activity=a, certified_entries=a.certified_entries) for a in activities],
    )
