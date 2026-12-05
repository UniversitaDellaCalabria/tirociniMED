"""
Student frontend: a single dashboard page per apprenticeship, plus POST-only
endpoints for the booking actions (Post/Redirect/Get).

The views only collect data and call booking.services, which apply all the
booking rules.
"""
import datetime
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _, pgettext
from django.views.decorators.http import require_POST

from . import services, visibility
from .models import (
    SEAT_STATUSES,
    ActivityAvailability,
    ActivityUserBooking,
    ActivityUserBookingStatus,
    ActivityUserLogBook,
    BookingStatus,
    Enrollment,
    LogBookStatus,
)

logger = logging.getLogger(__name__)

# Statuses of bookings still to come, with actions available to the student.
UPCOMING_STATUSES = [BookingStatus.CONFIRMED, BookingStatus.QUEUED]

# Bootstrap Italia badge class of each booking status (the text is always shown too).
STATUS_BADGE_CLASSES = {
    BookingStatus.CONFIRMED: "bg-success",
    BookingStatus.CERTIFIED: "bg-success",
    BookingStatus.QUEUED: "bg-warning text-dark",
    BookingStatus.DELETED: "bg-secondary",
    BookingStatus.ABSENT: "bg-danger",
    BookingStatus.JUSTIFIED_ABSENT: "bg-danger",
}


def _student_enrollments(user):
    """
    Returns the enrollments a student can see: active, in active
    apprenticeships (see booking.visibility), also ended ones, so the
    student can consult their history. Bookings are allowed only in
    apprenticeships in progress (see services.book).

    Args:
        user: The logged user.

    Returns:
        A queryset of Enrollment, with the apprenticeship, newest first.
    """
    return (
        Enrollment.objects
        .filter(visibility.enrollment_q(), user=user)
        .select_related("apprenticeship")
        .order_by("-apprenticeship__date_start")
    )


# Period of an apprenticeship compared with today.
PERIOD_UPCOMING = "upcoming"
PERIOD_IN_PROGRESS = "in_progress"
PERIOD_ENDED = "ended"


def apprenticeship_period(apprenticeship, today=None):
    """
    Tells if an apprenticeship is upcoming, in progress or ended.

    Args:
        apprenticeship: The Apprenticeship.
        today: The reference date (default: today).

    Returns:
        PERIOD_UPCOMING, PERIOD_IN_PROGRESS or PERIOD_ENDED.
    """
    today = today or timezone.localdate()
    if today < apprenticeship.date_start:
        return PERIOD_UPCOMING
    if today > apprenticeship.date_end:
        return PERIOD_ENDED
    return PERIOD_IN_PROGRESS


def _dashboard_url(apprenticeship_id, section=""):
    """
    Returns the dashboard URL, optionally pointing to a section.

    Args:
        apprenticeship_id: The Apprenticeship primary key.
        section: The id of a page section (e.g. "bookings").

    Returns:
        The URL as a string.
    """
    url = reverse("booking:student_dashboard", args=[apprenticeship_id])
    return f"{url}#{section}" if section else url


def _run_action(request, action, success_message):
    """
    Runs a booking service, turning its errors into messages.

    Args:
        request: The current HttpRequest.
        action: A callable running the service.
        success_message: The message to show on success.

    Returns:
        None.

    Raises:
        PermissionDenied: Propagated, as a 403 response.
    """
    try:
        action()
    except services.BookingError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.success(request, success_message)


@login_required
def student_home(request):
    """
    Opens the dashboard of the current apprenticeship.

    The current one is the only active apprenticeship in progress today;
    otherwise (or with ?all=1) the list of all the enrollments is shown,
    grouped in progress / upcoming / ended.

    Args:
        request: The current HttpRequest.

    Returns:
        A redirect to the dashboard, or the list of the enrollments.
    """
    enrollments = list(_student_enrollments(request.user))
    groups = {PERIOD_IN_PROGRESS: [], PERIOD_UPCOMING: [], PERIOD_ENDED: []}
    for enrollment in enrollments:
        groups[apprenticeship_period(enrollment.apprenticeship)].append(enrollment)
    current = groups[PERIOD_IN_PROGRESS]
    if len(current) == 1 and not request.GET.get("all"):
        return redirect("booking:student_dashboard", apprenticeship_id=current[0].apprenticeship_id)
    ended = sorted(groups[PERIOD_ENDED], key=lambda e: e.apprenticeship.date_end, reverse=True)
    upcoming_bookings = list(
        ActivityUserBooking.objects
        .filter(
            visibility.availability_q("availability__"),
            enrollment__in=enrollments,
            status__in=UPCOMING_STATUSES,
            availability__date_end__gt=timezone.now(),
        )
        .select_related(
            "availability__activity_department__activity__apprenticeship",
            "availability__activity_department__activity__sector",
            "availability__activity_department__department__site__organization",
        )
        .order_by("availability__date_start")
    )
    for booking in upcoming_bookings:
        booking.badge_class = STATUS_BADGE_CLASSES.get(booking.status, "bg-secondary")
    context = {
        "enrollments": enrollments,
        # Bookings not yet ended, of all the apprenticeships.
        "upcoming_bookings": upcoming_bookings,
        # (title, enrollments, period) for each group of the list.
        "groups": [
            (pgettext("apprenticeships group", "In progress"), groups[PERIOD_IN_PROGRESS], PERIOD_IN_PROGRESS),
            (pgettext("apprenticeships group", "Upcoming"), groups[PERIOD_UPCOMING], PERIOD_UPCOMING),
            (pgettext("apprenticeships group", "Ended"), ended, PERIOD_ENDED),
        ],
    }
    return render(request, "booking/student/enrollment_list.html", context)


@login_required
def student_dashboard(request, apprenticeship_id):
    """
    Single page of the student for an apprenticeship: summary, activities,
    bookings, bookable availabilities and log book.

    Args:
        request: The current HttpRequest.
        apprenticeship_id: The Apprenticeship primary key.

    Returns:
        The rendered dashboard (404 if the user is not enrolled).
    """
    enrollment = get_object_or_404(_student_enrollments(request.user), apprenticeship_id=apprenticeship_id)
    apprenticeship = enrollment.apprenticeship
    now = timezone.now()
    period = apprenticeship_period(apprenticeship)

    bookings = list(
        enrollment.bookings
        .filter(availability__activity_department__activity__is_active=True)
        .select_related(
            "availability__activity_department__activity__apprenticeship",
            "availability__activity_department__activity__sector",
            "availability__activity_department__department__site__organization",
            "availability__activity_department__manager",
        )
        .prefetch_related(
            Prefetch(
                "status_history",
                queryset=ActivityUserBookingStatus.objects.select_related("created_by").order_by("created_at", "pk"),
                to_attr="statuses",
            ),
            Prefetch(
                "log_entries",
                # Students see only the entries validated by the manager.
                queryset=ActivityUserLogBook.objects.filter(
                    deleted_at__isnull=True, status=LogBookStatus.VALIDATED
                ).order_by("created_at"),
                to_attr="visible_log_entries",
            )
        )
        .order_by("availability__date_start")
    )
    # Bookings still to come in a slot no longer usable (inactive slot,
    # activity department or structure) are not shown; what was done
    # there stays in the history (booking.visibility).
    bookings = [
        b for b in bookings
        if b.status not in UPCOMING_STATUSES or visibility.is_availability_usable(b.availability)
    ]
    for booking in bookings:
        if booking.status in UPCOMING_STATUSES:
            # Queued bookings until the start of the slot (services.booking_cancel_until).
            booking.cancel_until = services.booking_cancel_until(booking)
            booking.can_cancel = now < booking.cancel_until
        else:
            booking.can_cancel = False
        booking.is_queued = booking.status == BookingStatus.QUEUED
        booking.badge_class = STATUS_BADGE_CLASSES.get(booking.status, "bg-secondary")
        # Cancelled by a manager or tutor on behalf of the student: who and why.
        last = booking.statuses[-1] if booking.statuses else None
        booking.cancelled_on_behalf = (
            last if booking.status == BookingStatus.DELETED and last and last.created_by_id != request.user.pk else None
        )
    upcoming = [b for b in bookings if b.status in UPCOMING_STATUSES]
    history = [b for b in bookings if b.status not in UPCOMING_STATUSES]

    # Department chosen for each activity: the one of the bookings not
    # cancelled, if still usable (see services.booked_in_other_department).
    chosen_department = {
        b.availability.activity_department.activity_id: b.availability.activity_department
        for b in bookings
        if b.status != BookingStatus.DELETED
        and visibility.is_activity_department_usable(b.availability.activity_department)
    }

    progress = services.enrollment_progress(enrollment)
    for activity_progress in progress.activities:
        activity = activity_progress.activity
        activity_progress.department = chosen_department.get(activity.pk)
        activity_progress.percent = (
            min(100, round(100 * activity_progress.certified_entries / activity.min_entries))
            if activity.min_entries
            else 100
        )
    completed_activities = sum(1 for a in progress.activities if a.is_completed)
    activities_percent = (
        round(100 * completed_activities / len(progress.activities)) if progress.activities else 0
    )
    ects_percent = (
        min(100, round(100 * progress.earned_ects / progress.min_ects)) if progress.min_ects else None
    )

    # Bookable availabilities: future, active, not already booked, and in the
    # chosen department when the activity has one.
    booked_availabilities = {b.availability_id for b in bookings if b.status != BookingStatus.DELETED}
    # Bookable only while the apprenticeship is not ended.
    apprenticeship_over = period == PERIOD_ENDED
    # Slots must be within the apprenticeship period.
    apprenticeship_from = timezone.make_aware(datetime.datetime.combine(apprenticeship.date_start, datetime.time.min))
    apprenticeship_limit = timezone.make_aware(
        datetime.datetime.combine(apprenticeship.date_end + datetime.timedelta(days=1), datetime.time.min)
    )
    availabilities = (
        ActivityAvailability.objects
        .filter(
            visibility.availability_q(),
            activity_department__activity__apprenticeship=apprenticeship,
            date_start__gt=now,
            date_start__gte=apprenticeship_from,
            date_end__lt=apprenticeship_limit,
        )
        .exclude(pk__in=booked_availabilities)
        .select_related(
            "activity_department__activity__sector",
            "activity_department__department__site__organization",
            "activity_department__manager",
        )
        .annotate(seats_taken=Count("bookings", filter=Q(bookings__status__in=SEAT_STATUSES)))
        .order_by("activity_department__activity__sector__code", "date_start")
    )
    # Bookings counting towards the per-activity limit (services.LIMITED_STATUSES).
    active_counts = {}
    for b in bookings:
        if b.status in services.LIMITED_STATUSES and (
            b.status == BookingStatus.CERTIFIED or visibility.is_availability_usable(b.availability)
        ):
            activity_id = b.availability.activity_department.activity_id
            active_counts[activity_id] = active_counts.get(activity_id, 0) + 1

    bookable = {}
    for availability in [] if apprenticeship_over else availabilities:
        activity_department = availability.activity_department
        chosen = chosen_department.get(activity_department.activity_id)
        if chosen and chosen.pk != activity_department.pk:
            continue
        availability.free = max(availability.max_users - availability.seats_taken, 0)
        activity = activity_department.activity
        active = active_counts.get(activity.pk, 0)
        group = bookable.setdefault(
            activity.pk,
            {
                "activity": activity,
                "department": chosen,
                "availabilities": [],
                "active_bookings": active,
                "remaining": max(activity.min_entries - active, 0),
                "limit_reached": active >= activity.min_entries,
            },
        )
        group["availabilities"].append(availability)

    # Everything an activity card shows: progress (above), bookable slots,
    # booking limit and diary of that activity.
    logged_bookings = [b for b in bookings if b.visible_log_entries]
    for item in progress.activities:
        activity = item.activity
        group = bookable.get(activity.pk)
        item.slots = group["availabilities"] if group else []
        item.active_bookings = active_counts.get(activity.pk, 0)
        item.remaining = max(activity.min_entries - item.active_bookings, 0)
        item.limit_reached = item.active_bookings >= activity.min_entries
        item.diary = [b for b in logged_bookings if b.availability.activity_department.activity_id == activity.pk]
        item.diary_entries = sum(len(b.visible_log_entries) for b in item.diary)
    bookable_slots = sum(len(item.slots) for item in progress.activities)

    context = {
        "enrollment": enrollment,
        "apprenticeship": apprenticeship,
        "progress": progress,
        "bookable_slots": bookable_slots,
        "completed_activities": completed_activities,
        "activities_percent": activities_percent,
        "ects_percent": ects_percent,
        "upcoming": upcoming,
        "history": history,
        "bookable": list(bookable.values()),
        "apprenticeship_over": apprenticeship_over,
        "period": period,
        "PERIOD_UPCOMING": PERIOD_UPCOMING,
        "PERIOD_IN_PROGRESS": PERIOD_IN_PROGRESS,
        "PERIOD_ENDED": PERIOD_ENDED,
        "logged_bookings": logged_bookings,
    }
    logger.debug(
        "Student dashboard of Enrollment#%s: %s bookings, %s bookable activities",
        enrollment.pk, len(bookings), len(bookable),
    )
    return render(request, "booking/student/dashboard.html", context)


@login_required
@require_POST
def student_book(request, availability_id):
    """
    Books an availability for the logged student.

    Args:
        request: The current HttpRequest.
        availability_id: The ActivityAvailability primary key.

    Returns:
        A redirect to the dashboard.
    """
    availability = get_object_or_404(
        ActivityAvailability.objects.select_related("activity_department__activity"), pk=availability_id
    )
    apprenticeship_id = availability.activity_department.activity.apprenticeship_id
    enrollment = get_object_or_404(_student_enrollments(request.user), apprenticeship_id=apprenticeship_id)
    result = {}

    def action():
        result["booking"] = services.book(enrollment, availability, request.user)

    _run_action(request, action, _("Booking saved."))
    booking = result.get("booking")
    if booking and booking.status == BookingStatus.QUEUED:
        messages.info(request, _("No seat is free: you are in the waiting list. You will get an email if a seat becomes free."))
    return redirect(_dashboard_url(apprenticeship_id, "bookings"))


def _own_booking(request, booking_id):
    """
    Returns a booking of the logged user, or 404.

    Args:
        request: The current HttpRequest.
        booking_id: The ActivityUserBooking primary key.

    Returns:
        The ActivityUserBooking.
    """
    return get_object_or_404(
        ActivityUserBooking.objects.filter(visibility.visible_booking_q()).select_related("enrollment", "availability"),
        pk=booking_id,
        enrollment__user=request.user,
    )


@login_required
@require_POST
def student_cancel(request, booking_id):
    """
    Cancels a booking of the logged student.

    Args:
        request: The current HttpRequest.
        booking_id: The ActivityUserBooking primary key.

    Returns:
        A redirect to the dashboard.
    """
    booking = _own_booking(request, booking_id)
    _run_action(request, lambda: services.cancel(booking, request.user), _("Booking cancelled."))
    return redirect(_dashboard_url(booking.enrollment.apprenticeship_id, "bookings"))


@login_required
@require_POST
def student_confirm(request, booking_id):
    """
    Confirms a queued booking of the logged student, if a seat is free.

    Args:
        request: The current HttpRequest.
        booking_id: The ActivityUserBooking primary key.

    Returns:
        A redirect to the dashboard.
    """
    booking = _own_booking(request, booking_id)
    _run_action(request, lambda: services.confirm_from_queue(booking, request.user), _("Booking confirmed."))
    return redirect(_dashboard_url(booking.enrollment.apprenticeship_id, "bookings"))
