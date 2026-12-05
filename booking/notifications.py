"""
Email notifications.

Every notification uses the same email (HTML with the Università della
Calabria identity + plain text): templates emails/notification.html and
emails/notification.txt. Each event below only composes its content.

Emails are sent after the database transaction is committed (so nothing is
sent if the operation fails), one per recipient (addresses are never shared),
in the language of the site. Users without an email address are skipped.
Sending errors are logged, never raised: a failed email does not undo the
operation that triggered it.
"""
import datetime
import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import formats, timezone, translation
from django.utils.translation import gettext as _, ngettext

from core.log_format import describe_user
from . import visibility

logger = logging.getLogger(__name__)


def absolute_url(path):
    """
    Returns the absolute URL of a path of the site (SITE_URL + path).

    Args:
        path: A path starting with "/".

    Returns:
        The absolute URL.
    """
    return f"{settings.SITE_URL}{path}"


def _when(availability):
    """Date and time of a slot, in the local time zone (e.g. "12/12/2026, 08:00–14:00")."""
    start = timezone.localtime(availability.date_start)
    end = timezone.localtime(availability.date_end)
    return f"{formats.date_format(start, 'SHORT_DATE_FORMAT')}, {start:%H:%M}–{end:%H:%M}"


def _one_line(text):
    """A text on one line: line breaks and repeated spaces become single spaces."""
    return " ".join(text.split())


def _slot_details(availability):
    """Label/value pairs describing a slot (its description only if set)."""
    activity_department = availability.activity_department
    activity = activity_department.activity
    details = [
        (_("Apprenticeship"), activity.apprenticeship.name),
        (_("Activity"), str(activity.sector)),
    ]
    if availability.description:
        details.append((_("Description"), _one_line(availability.description)))
    return details + [
        (_("Department"), f"{activity_department.department.name} · {activity_department.department.site}"),
        (_("Manager"), str(activity_department.manager)),
        (_("When"), _when(availability)),
    ]


def send(user, subject, heading, paragraphs=(), details=(), action=None, event="notification", bcc=()):
    """
    Sends a notification email to a user, after the current transaction commits.

    The content is built inside the site language, so lazy texts are
    translated even outside a request (scheduled commands).

    Args:
        user: The recipient User (skipped if without email).
        subject: The subject (a translatable text).
        heading: The title of the email.
        paragraphs: Texts of the body.
        details: Label/value pairs shown as a list.
        action: Optional (label, absolute URL) of the main button.
        event: Short name of the event, for the logs.
        bcc: Optional addresses that receive a hidden copy.

    Returns:
        None.
    """
    if not user or not user.email:
        logger.debug("Email %s to %s skipped: no address", event, describe_user(user))
        return

    def deliver():
        with translation.override(settings.LANGUAGE_CODE):
            context = {
                "heading": str(heading),
                "paragraphs": [str(text) for text in paragraphs],
                "details": [(str(label), str(value)) for label, value in details],
                "action_label": str(action[0]) if action else "",
                "action_url": action[1] if action else "",
                "recipient": user,
                "site_url": settings.SITE_URL,
            }
            message = EmailMultiAlternatives(
                subject=f"[{_('Apprenticeship management')}] {subject}",
                body=render_to_string("emails/notification.txt", context),
                to=[user.email],
                bcc=list(bcc),
            )
            message.attach_alternative(render_to_string("emails/notification.html", context), "text/html")
        try:
            message.send()
        except Exception:
            logger.exception("Email %s to %s failed", event, describe_user(user))
        else:
            if bcc:
                logger.info("Email %s sent to %s (blind copy to %s)", event, describe_user(user), ", ".join(bcc))
            else:
                logger.info("Email %s sent to %s", event, describe_user(user))

    transaction.on_commit(deliver)


def _student_link(booking):
    """Button to the student page of the apprenticeship of a booking."""
    url = reverse("booking:student_dashboard", args=[booking.enrollment.apprenticeship_id])
    return (_("Open my apprenticeship"), absolute_url(url))


# --- Bookings (student) ------------------------------------------------------


def booking_saved(booking):
    """The student booked a slot: confirmed, or in the waiting list."""
    from .models import BookingStatus

    availability = booking.availability
    if booking.status == BookingStatus.QUEUED:
        send(
            booking.enrollment.user, _("You are in the waiting list"), _("You are in the waiting list"),
            [_("No seat was free: you will get an email if one becomes free, and the first one confirming takes it.")],
            _slot_details(availability), _student_link(booking), event="booking_queued",
        )
    else:
        send(
            booking.enrollment.user, _("Booking confirmed"), _("Your booking is confirmed"),
            [_("You can cancel it from your page until the cancellation deadline.")],
            _slot_details(availability), _student_link(booking), event="booking_confirmed",
        )


def booking_cancelled(booking):
    """The student cancelled a booking."""
    send(
        booking.enrollment.user, _("Booking cancelled"), _("Your booking has been cancelled"),
        [], _slot_details(booking.availability), _student_link(booking), event="booking_cancelled",
    )


def booking_cancelled_on_behalf(booking, user, notes):
    """A manager or tutor cancelled a booking on behalf of the student, with a reason."""
    send(
        booking.enrollment.user, _("Booking cancelled"), _("Your booking has been cancelled"),
        [
            _("%(user)s cancelled your booking. Reason: %(notes)s") % {"user": user, "notes": notes},
            _("You can book another slot from your apprenticeship page."),
        ],
        _slot_details(booking.availability), _student_link(booking), event="booking_cancelled_on_behalf",
    )


def seat_freed(availability):
    """
    A confirmed booking was cancelled: tells the users in the waiting list.

    Args:
        availability: The ActivityAvailability with a free seat.

    Returns:
        The number of users notified (with an email address).
    """
    from .models import BookingStatus

    queued = availability.bookings.filter(
        visibility.enrollment_q("enrollment__"), status=BookingStatus.QUEUED
    ).select_related("enrollment__user")
    notified = 0
    for booking in queued:
        if booking.enrollment.user.email:
            notified += 1
        send(
            booking.enrollment.user, _("A seat is free"), _("A seat is free"),
            [_("You are in the waiting list: the first user who confirms the booking takes the seat.")],
            _slot_details(availability), _student_link(booking), event="seat_freed",
        )
    return notified


def slot_changed(availability, cancelled):
    """
    Staff changed or deactivated a slot: tells the students booked on it.

    Args:
        availability: The ActivityAvailability, with the new values.
        cancelled: True if the slot was deactivated.
    """
    from .models import BookingStatus

    bookings = availability.bookings.filter(
        status__in=[BookingStatus.CONFIRMED, BookingStatus.QUEUED]
    ).select_related("enrollment__user")
    for booking in bookings:
        if cancelled:
            subject, heading = _("Slot cancelled"), _("A slot you booked has been cancelled")
            text = [_("Book another slot from your page.")]
        else:
            subject, heading = _("Slot changed"), _("A slot you booked has changed")
            text = [_("Check the new date and time below.")]
        send(
            booking.enrollment.user, subject, heading, text, _slot_details(availability),
            _student_link(booking), event="slot_cancelled" if cancelled else "slot_changed",
        )


def reminder(booking):
    """Reminder sent the day before a confirmed slot (scheduled command)."""
    send(
        booking.enrollment.user, _("Reminder: slot tomorrow"), _("Your slot is tomorrow"),
        [_("If you cannot attend, cancel the booking from your page if the deadline allows it.")],
        _slot_details(booking.availability), _student_link(booking), event="reminder",
    )


# --- Attendances (student) ---------------------------------------------------


def attendance_recorded(booking, corrected=False):
    """
    The attendance of a booking was recorded (or corrected by staff).

    Args:
        booking: The ActivityUserBooking, with its new status.
        corrected: True for a staff correction.
    """
    subject = _("Attendance corrected") if corrected else _("Attendance recorded")
    send(
        booking.enrollment.user, subject, subject,
        [_("Status: %(status)s.") % {"status": booking.get_status_display()}],
        _slot_details(booking.availability), _student_link(booking),
        event="attendance_corrected" if corrected else "attendance_recorded",
    )


def apprenticeship_completed(enrollment):
    """The student met the requirements of the apprenticeship."""
    url = reverse("booking:student_dashboard", args=[enrollment.apprenticeship_id])
    send(
        enrollment.user, _("Apprenticeship completed"), _("You met the requirements of the apprenticeship"),
        [_("Congratulations! %(apprenticeship)s is completed.") % {"apprenticeship": enrollment.apprenticeship.name}],
        [], (_("Open my apprenticeship"), absolute_url(url)), event="apprenticeship_completed",
    )


# --- Diary (tutors, managers, students) --------------------------------------


def _entry_details(entry):
    """Label/value pairs describing a diary entry."""
    booking = entry.booking
    return [(_("Student"), str(booking.enrollment.user)), *_slot_details(booking.availability)]


def diary_submitted(entry):
    """A tutor submitted a diary entry: tells the manager of the department."""
    activity_department = entry.booking.availability.activity_department
    url = reverse("manager:home")
    send(
        activity_department.manager, _("Diary entry to review"), _("A diary entry is waiting for your review"),
        [_("Take it in charge to validate it or return it to the tutor.")],
        _entry_details(entry), (_("Open the manager area"), absolute_url(url)), event="diary_submitted",
    )


def diary_returned(entry, notes):
    """The manager returned a diary entry: tells its author (tutor)."""
    url = reverse("tutor:diary", args=[entry.booking_id])
    send(
        entry.created_by, _("Diary entry returned"), _("A diary entry has been returned to you"),
        [_("Note of the manager: %(notes)s") % {"notes": notes}],
        _entry_details(entry), (_("Open the diary"), absolute_url(url)), event="diary_returned",
    )


def diary_validated(entry, notify_author=True):
    """
    A diary entry was validated: tells the student and (unless
    notify_author is False) the author, if a tutor.
    """
    booking = entry.booking
    send(
        booking.enrollment.user, _("Diary entry validated"), _("A new entry of your diary has been validated"),
        [], _slot_details(booking.availability), _student_link(booking), event="diary_validated_student",
    )
    if notify_author and entry.created_by_id and entry.created_by_id != entry.validated_by_id:
        url = reverse("tutor:diary", args=[entry.booking_id])
        send(
            entry.created_by, _("Diary entry validated"), _("Your diary entry has been validated"),
            [], _entry_details(entry), (_("Open the diary"), absolute_url(url)), event="diary_validated_author",
        )


# --- Summaries of operations on several diary entries ------------------------


def _group_by(entries, key):
    """Groups entries by a key (e.g. the recipient), keeping the order."""
    groups = {}
    for entry in entries:
        groups.setdefault(key(entry), []).append(entry)
    return groups


def _students_details(entries):
    """Label/value pairs: the slot of the first entry and the list of the students."""
    booking = entries[0].booking
    students = ", ".join(sorted(str(entry.booking.enrollment.user) for entry in entries))
    return [(_("Students"), students), *_slot_details(booking.availability)]


def _by_slot(entries):
    """Groups entries by slot: a summary lists the students of each slot."""
    return _group_by(entries, lambda entry: entry.booking.availability_id).values()


def diary_submitted_summary(entries):
    """
    Several diary entries were submitted: one email to each manager, with
    the students of each slot.

    Args:
        entries: The submitted ActivityUserLogBook entries.
    """
    by_manager = _group_by(entries, lambda entry: entry.booking.availability.activity_department.manager)
    for manager, manager_entries in by_manager.items():
        for slot_entries in _by_slot(manager_entries):
            send(
                manager, _("Diary entries to review"),
                ngettext(
                    "%(count)s diary entry is waiting for your review",
                    "%(count)s diary entries are waiting for your review",
                    len(slot_entries),
                ) % {"count": len(slot_entries)},
                [_("Take them in charge to validate them or return them to the tutor.")],
                _students_details(slot_entries), (_("Open the manager area"), absolute_url(reverse("manager:home"))),
                event="diary_submitted_summary",
            )


def diary_returned_summary(entries, notes):
    """
    Several diary entries were returned with the same note: one email to
    each tutor who wrote them.

    Args:
        entries: The returned ActivityUserLogBook entries.
        notes: The note of the manager.
    """
    for author, author_entries in _group_by(entries, lambda entry: entry.created_by).items():
        for slot_entries in _by_slot(author_entries):
            send(
                author, _("Diary entries returned"),
                ngettext(
                    "%(count)s diary entry has been returned to you",
                    "%(count)s diary entries have been returned to you",
                    len(slot_entries),
                ) % {"count": len(slot_entries)},
                [_("Note of the manager: %(notes)s") % {"notes": notes}],
                _students_details(slot_entries), (_("Open the tutor area"), absolute_url(reverse("tutor:day"))),
                event="diary_returned_summary",
            )


def diary_validated_summary(entries):
    """
    Several diary entries were validated: one email to each tutor who
    wrote them (the students get their own email from diary_validated).

    Args:
        entries: The validated ActivityUserLogBook entries.
    """
    by_author = _group_by(
        [entry for entry in entries if entry.created_by_id != entry.validated_by_id],
        lambda entry: entry.created_by,
    )
    for author, author_entries in by_author.items():
        for slot_entries in _by_slot(author_entries):
            send(
                author, _("Diary entries validated"),
                ngettext(
                    "%(count)s of your diary entries has been validated",
                    "%(count)s of your diary entries have been validated",
                    len(slot_entries),
                ) % {"count": len(slot_entries)},
                [], _students_details(slot_entries), (_("Open the tutor area"), absolute_url(reverse("tutor:day"))),
                event="diary_validated_summary",
            )


def roster_summary(user, schedule, start, end, slots):
    """
    Scheduled summary of the students booked in the departments of a tutor
    or manager over a period, to plan the activities.

    Args:
        user: The tutor or manager.
        schedule: The RosterSummarySchedule.
        start: First day of the period.
        end: Day after the last one.
        slots: (ActivityAvailability, list of student names) pairs, by date.
    """
    last = end - datetime.timedelta(days=1)
    period = _("from %(start)s to %(end)s") % {
        "start": formats.date_format(start, "SHORT_DATE_FORMAT"),
        "end": formats.date_format(last, "SHORT_DATE_FORMAT"),
    }
    paragraphs = []
    for availability, students in slots:
        activity_department = availability.activity_department
        label = str(activity_department.activity.sector)
        if availability.description:
            label = f"{label} ({_one_line(availability.description)})"
        paragraphs.append(
            _("%(when)s · %(department)s, %(activity)s: %(students)s") % {
                "when": _when(availability),
                "department": str(activity_department.department),
                "activity": label,
                "students": ", ".join(students),
            }
        )
    send(
        user, _("%(name)s: booked students %(period)s") % {"name": schedule.name, "period": period},
        _("Students booked %(period)s") % {"period": period}, paragraphs,
        [(_("Slots"), len(slots)), (_("Bookings"), sum(len(students) for _slot, students in slots))],
        (_("Open the tutor area"), absolute_url(reverse("tutor:day"))), event="roster_summary",
        bcc=schedule.bcc_addresses(),
    )


def daily_digest(user, to_write, waiting):
    """
    Daily summary for tutors and managers (scheduled command).

    Args:
        user: The tutor or manager.
        to_write: Certified attendances of ended slots without a diary entry.
        waiting: Diary entries waiting for the user as manager.
    """
    paragraphs = []
    if to_write:
        paragraphs.append(_("Diaries to write: %(count)s.") % {"count": to_write})
    if waiting:
        paragraphs.append(_("Diary entries waiting for your review: %(count)s.") % {"count": waiting})
    send(
        user, _("Diaries to complete"), _("Your diaries to complete"), paragraphs, [],
        (_("Open the tutor area"), absolute_url(reverse("tutor:day"))), event="daily_digest",
    )


def tomorrow(today=None):
    """Returns the day after today (local date)."""
    return (today or timezone.localdate()) + datetime.timedelta(days=1)
