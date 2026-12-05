"""
Tutor frontend (also used by managers, who have the same rights on their
departments): a single "day" page with the slots and attendances, the
diaries to write and the drafts; a dedicated page for the diary editor.

The views only collect data and call booking.services, which apply all the
rules (permissions included).
"""
import datetime
import logging

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Prefetch, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _, gettext_lazy
from django.views.decorators.http import require_POST

from apprenticeship.models import ActivityDepartment
from core.dates import local_day_filter, local_day_range
from core.log_format import describe, describe_user

from . import notifications, services, visibility
from .manager_views import managed_activity_departments
from .views import STATUS_BADGE_CLASSES
from .models import (
    SEAT_STATUSES,
    ActivityAvailability,
    ActivityUserBooking,
    ActivityUserLogBook,
    ActivityUserLogBookHistory,
    ActivityUserBookingStatus,
    BookingStatus,
    Enrollment,
    LogBookAction,
    LogBookStatus,
)

logger = logging.getLogger(__name__)

# Bookings shown in the attendance list of a slot (not cancelled, not queued).
ROSTER_STATUSES = [
    BookingStatus.CONFIRMED,
    BookingStatus.CERTIFIED,
    BookingStatus.ABSENT,
    BookingStatus.JUSTIFIED_ABSENT,
]

# Bootstrap Italia badge class of each diary entry status (the text is always shown too).
LOG_STATUS_BADGE_CLASSES = {
    LogBookStatus.DRAFT: "bg-secondary",
    LogBookStatus.SUBMITTED: "bg-warning text-dark",
    LogBookStatus.TAKEN: "bg-info text-dark",
    LogBookStatus.VALIDATED: "bg-success",
}

# Attendance choices of the form, mapped to the service call.
ATTENDANCE_PRESENT = "present"
ATTENDANCE_ABSENT = "absent"
ATTENDANCE_JUSTIFIED = "justified"


def tutor_activity_departments(user):
    """
    Returns the usable activity departments (see booking.visibility) where
    the user is the manager or an active tutor.

    Args:
        user: The logged user.

    Returns:
        A queryset of ActivityDepartment.
    """
    return ActivityDepartment.objects.filter(
        Q(manager=user) | Q(tutors__user=user, tutors__is_active=True),
        visibility.activity_department_q(),
    ).distinct()


def _usable_bookings_q(prefix=""):
    """Bookings tutors and managers can work on: usable slot, visible enrollment."""
    return visibility.availability_q(f"{prefix}availability__") & visibility.enrollment_q(f"{prefix}enrollment__")


def is_tutor_user(user):
    """
    Checks if the user has the tutor area (manager or tutor of something).

    Args:
        user: The logged user.

    Returns:
        True if the user is the manager or an active tutor of an active
        activity department.
    """
    return user.is_authenticated and tutor_activity_departments(user).exists()


def _require_tutor(request):
    """
    Raises PermissionDenied if the logged user has no tutor area.

    Args:
        request: The current HttpRequest.

    Raises:
        PermissionDenied: If the user is not a tutor or manager.
    """
    if not is_tutor_user(request.user):
        raise PermissionDenied


def _day_url(day, section=""):
    """
    Returns the URL of the day page.

    Args:
        day: A date.
        section: The id of a page section.

    Returns:
        The URL as a string.
    """
    url = f"{reverse('tutor:day')}?data={day.isoformat()}"
    return f"{url}#{section}" if section else url


def _run(request, action, success_message):
    """
    Runs a service, turning booking errors into messages.

    Args:
        request: The current HttpRequest.
        action: A callable running the service.
        success_message: The message to show on success.

    Returns:
        True on success, False if a BookingError was raised.
    """
    try:
        action()
    except services.BookingError as error:
        for message in error.messages:
            messages.error(request, message)
        return False
    if success_message:
        messages.success(request, success_message)
    return True


# Maximum students shown by the walk-in search.
WALK_IN_RESULTS = 20


def _walk_in_candidates(slot, query):
    """
    Searches the students who can be added in presence to a slot: active
    enrollments of the apprenticeship without a booking of the slot, whose
    last name, first name, username or tax code contains every word.

    Args:
        slot: The ActivityAvailability.
        query: The text typed by the tutor.

    Returns:
        A list of at most WALK_IN_RESULTS + 1 Enrollment (the extra one tells
        that there are more results).
    """
    booked = slot.bookings.exclude(status=BookingStatus.DELETED).values("enrollment")
    candidates = (
        Enrollment.objects
        .filter(visibility.enrollment_q(), apprenticeship=slot.activity_department.activity.apprenticeship)
        .exclude(pk__in=booked)
        .select_related("user")
        .order_by("user__last_name", "user__first_name")
    )
    for word in query.split():
        candidates = candidates.filter(
            Q(user__last_name__icontains=word)
            | Q(user__first_name__icontains=word)
            | Q(user__username__icontains=word)
            | Q(user__taxpayer_id__icontains=word)
        )
    return list(candidates[:WALK_IN_RESULTS + 1])


@login_required
def day(request):
    """
    Day page of the tutor: slots of the day with the attendance lists,
    diaries still to write and entries in draft or under review.

    Args:
        request: The current HttpRequest, with an optional ?data=YYYY-MM-DD.

    Returns:
        The rendered page.
    """
    _require_tutor(request)
    today = timezone.localdate()
    selected = parse_date(request.GET.get("data", "") or "") or today
    now = timezone.now()
    departments = tutor_activity_departments(request.user)

    day_start, day_end = local_day_range(selected, selected)
    roster = (
        ActivityUserBooking.objects
        .filter(visibility.enrollment_q("enrollment__"), status__in=ROSTER_STATUSES)
        .select_related("enrollment__user")
        .order_by("enrollment__user__last_name", "enrollment__user__first_name")
    )
    # Cancelled bookings, to show those cancelled by a manager or tutor (services.cancel_on_behalf).
    cancelled = (
        ActivityUserBooking.objects
        .filter(visibility.enrollment_q("enrollment__"), status=BookingStatus.DELETED)
        .select_related("enrollment__user")
        .prefetch_related(Prefetch(
            "status_history",
            queryset=ActivityUserBookingStatus.objects.select_related("created_by").order_by("created_at", "pk"),
            to_attr="statuses",
        ))
        .order_by("enrollment__user__last_name", "enrollment__user__first_name")
    )
    slots = list(
        ActivityAvailability.objects
        .filter(activity_department__in=departments, is_active=True, date_start__gte=day_start, date_start__lt=day_end)
        .select_related(
            "activity_department__activity__apprenticeship",
            "activity_department__activity__sector",
            "activity_department__department__site__organization",
            "activity_department__manager",
        )
        .annotate(seats_taken=Count("bookings", filter=Q(bookings__status__in=SEAT_STATUSES)))
        .prefetch_related(
            Prefetch("bookings", queryset=roster, to_attr="roster"),
            Prefetch("bookings", queryset=cancelled, to_attr="cancelled"),
        )
        .order_by("date_start")
    )
    for slot in slots:
        slot.started = slot.date_start <= now
        slot.ended = slot.date_end <= now
        slot.free = max(slot.max_users - slot.seats_taken, 0)
        for booking in slot.roster:
            booking.can_mark = slot.started and booking.status == BookingStatus.CONFIRMED
            booking.can_justify = slot.started and booking.status == BookingStatus.ABSENT
            booking.can_write_diary = slot.ended and booking.status == BookingStatus.CERTIFIED
            # Cancelled on behalf of the student, until the start (services.cancel_on_behalf).
            booking.can_cancel = not slot.started and booking.status == BookingStatus.CONFIRMED
            booking.badge_class = STATUS_BADGE_CLASSES.get(booking.status, "bg-secondary")
        slot.has_pending = any(b.can_mark or b.can_justify for b in slot.roster)
        slot.cancellable = [b for b in slot.roster if b.can_cancel]
        # Cancelled by someone other than the student: who, when and why.
        slot.cancelled_by_staff = []
        for booking in slot.cancelled:
            last = booking.statuses[-1] if booking.statuses else None
            if last and last.created_by_id and last.created_by_id != booking.enrollment.user_id:
                booking.cancellation = last
                slot.cancelled_by_staff.append(booking)
        # Students to add in presence: searched (cerca-<slot id>), never listed all.
        slot.walk_in_param = f"cerca-{slot.pk}"
        slot.walk_in_query = request.GET.get(slot.walk_in_param, "").strip()
        slot.walk_in_candidates = []
        if slot.started and slot.free and slot.walk_in_query:
            slot.walk_in_candidates = _walk_in_candidates(slot, slot.walk_in_query)

    # Certified attendances of ended slots without any (not deleted) diary entry.
    has_entry = ActivityUserLogBook.objects.filter(booking=OuterRef("pk"), deleted_at__isnull=True)
    to_write = (
        ActivityUserBooking.objects
        .filter(
            _usable_bookings_q(),
            availability__activity_department__in=departments,
            status=BookingStatus.CERTIFIED,
            availability__date_end__lte=now,
        )
        .exclude(Exists(has_entry))
        .select_related(
            "enrollment__user",
            "availability__activity_department__activity__sector",
            "availability__activity_department__department__site__organization",
            "availability__activity_department__manager",
        )
        .order_by("-availability__date_start")
    )

    entries = (
        ActivityUserLogBook.objects
        .filter(
            _usable_bookings_q("booking__"),
            booking__availability__activity_department__in=departments,
            deleted_at__isnull=True,
            status__in=[LogBookStatus.DRAFT, LogBookStatus.SUBMITTED, LogBookStatus.TAKEN],
        )
        .select_related(
            "created_by",
            "booking__enrollment__user",
            "booking__availability__activity_department__activity__sector",
            "booking__availability__activity_department__department__site__organization",
            "booking__availability__activity_department__manager",
        )
        .prefetch_related("history")
        .order_by("-updated_at")
    )
    drafts, under_review = [], []
    for entry in entries:
        if entry.status == LogBookStatus.DRAFT:
            last = max(entry.history.all(), key=lambda h: (h.created_at, h.pk), default=None)
            entry.returned_note = last.notes if last and last.action == LogBookAction.RETURNED else ""
            drafts.append(entry)
        else:
            under_review.append(entry)

    context = {
        "selected": selected,
        "today": today,
        "previous_day": selected - datetime.timedelta(days=1),
        "next_day": selected + datetime.timedelta(days=1),
        "slots": slots,
        "to_write": to_write,
        "drafts": drafts,
        "under_review": under_review,
        "entries_count": len(drafts) + len(under_review),
        "ATTENDANCE_PRESENT": ATTENDANCE_PRESENT,
        "ATTENDANCE_ABSENT": ATTENDANCE_ABSENT,
        "ATTENDANCE_JUSTIFIED": ATTENDANCE_JUSTIFIED,
    }
    return render(request, "booking/tutor/day.html", context)


@login_required
@require_POST
def attendance(request, availability_id):
    """
    Saves the attendances of a slot: for each booking, present, absent or
    justified absent (field "attendance-<booking id>").

    Args:
        request: The current HttpRequest.
        availability_id: The ActivityAvailability primary key.

    Returns:
        A redirect to the day page.
    """
    _require_tutor(request)
    slot = get_object_or_404(ActivityAvailability, pk=availability_id)
    saved = 0
    roster = slot.bookings.filter(visibility.enrollment_q("enrollment__"), status__in=ROSTER_STATUSES)
    for booking in roster.select_related("enrollment__user"):
        choice = request.POST.get(f"attendance-{booking.pk}")
        if choice == ATTENDANCE_PRESENT:
            action = lambda b=booking: services.certify(b, request.user)
        elif choice == ATTENDANCE_ABSENT:
            action = lambda b=booking: services.mark_absent(b, request.user)
        elif choice == ATTENDANCE_JUSTIFIED:
            action = lambda b=booking: services.mark_absent(b, request.user, justified=True)
        else:
            continue
        try:
            action()
            saved += 1
        except services.BookingError as error:
            for message in error.messages:
                messages.error(request, f"{booking.enrollment.user}: {message}")
    if saved:
        messages.success(request, _("Attendances saved: %(count)s.") % {"count": saved})
    return redirect(_day_url(timezone.localtime(slot.date_start).date(), f"slot-{slot.pk}"))


@login_required
@require_POST
def walk_in(request, availability_id):
    """
    Adds as present a student who came to the slot without a booking.

    Args:
        request: The current HttpRequest, with the "enrollment" id.

    Returns:
        A redirect to the day page.
    """
    _require_tutor(request)
    slot = get_object_or_404(
        ActivityAvailability.objects.select_related("activity_department__activity"), pk=availability_id
    )
    enrollment = Enrollment.objects.filter(
        visibility.enrollment_q(),
        pk=request.POST.get("enrollment") or 0,
        apprenticeship=slot.activity_department.activity.apprenticeship,
    ).select_related("user").first()
    if enrollment is None:
        messages.error(request, _("Choose the student to add."))
    else:
        _run(
            request,
            lambda: services.add_walk_in(enrollment, slot, request.user),
            _("%(student)s added as present.") % {"student": enrollment.user},
        )
    return redirect(_day_url(timezone.localtime(slot.date_start).date(), f"slot-{slot.pk}"))


@login_required
@require_POST
def cancel_booking(request, booking_id):
    """
    Cancels a booking on behalf of the student, with the reason in "notes"
    (see services.cancel_on_behalf).

    Args:
        request: The current HttpRequest.
        booking_id: The ActivityUserBooking primary key.

    Returns:
        A redirect to the day page of the slot.
    """
    _require_tutor(request)
    booking = get_object_or_404(
        ActivityUserBooking.objects.select_related("enrollment__user", "availability"), pk=booking_id
    )
    _run(
        request,
        lambda: services.cancel_on_behalf(booking, request.user, request.POST.get("notes", "")),
        _("Booking of %(student)s cancelled: the student has been notified.") % {"student": booking.enrollment.user},
    )
    slot = booking.availability
    return redirect(_day_url(timezone.localtime(slot.date_start).date(), f"slot-{slot.pk}"))


def _diary_area(request):
    """
    Returns the area (URL namespace) the diary page was opened from:
    "manager" for /responsabile/..., otherwise "tutor". Links and redirects
    of the page stay in that area.

    Args:
        request: The current HttpRequest.

    Returns:
        "manager" or "tutor".
    """
    return "manager" if request.resolver_match.namespace == "manager" else "tutor"


def _area_departments(request):
    """
    Returns the activity departments the user can open in the current area:
    the managed ones in the manager area, managed or tutored in the tutor area.

    Args:
        request: The current HttpRequest.

    Returns:
        A queryset of ActivityDepartment.

    Raises:
        PermissionDenied: If the user has no access to the area.
    """
    if _diary_area(request) == "manager":
        departments = managed_activity_departments(request.user)
    else:
        departments = tutor_activity_departments(request.user)
    if not departments.exists():
        raise PermissionDenied
    return departments


def _diary_booking(request, booking_id):
    """
    Returns a booking of a department of the tutor, or 404.

    Args:
        request: The current HttpRequest.
        booking_id: The ActivityUserBooking primary key.

    Returns:
        The ActivityUserBooking.
    """
    return get_object_or_404(
        ActivityUserBooking.objects.select_related(
            "enrollment__user",
            "availability__activity_department__activity__sector",
            "availability__activity_department__department__site__organization",
            "availability__activity_department__manager",
        ),
        _usable_bookings_q(),
        pk=booking_id,
        availability__activity_department__in=_area_departments(request),
    )


def _diary_entry(request, entry_id):
    """
    Returns a not deleted diary entry of a department of the tutor, or 404.

    Args:
        request: The current HttpRequest.
        entry_id: The ActivityUserLogBook primary key.

    Returns:
        The ActivityUserLogBook.
    """
    return get_object_or_404(
        ActivityUserLogBook.objects.select_related("booking"),
        _usable_bookings_q("booking__"),
        pk=entry_id,
        deleted_at__isnull=True,
        booking__availability__activity_department__in=_area_departments(request),
    )


def _slot_mates(booking):
    """
    Returns the other students of the slot of a booking a new diary entry
    can also be written for: certified bookings, once the slot has ended.

    Args:
        booking: The ActivityUserBooking of the diary page.

    Returns:
        A list of ActivityUserBooking, by student name.
    """
    if booking.availability.date_end > timezone.now():
        return []
    return list(
        booking.availability.bookings
        .filter(visibility.enrollment_q("enrollment__"), status=BookingStatus.CERTIFIED)
        .exclude(pk=booking.pk)
        .select_related("enrollment__user")
        .order_by("enrollment__user__last_name", "enrollment__user__first_name")
    )


def _refused_messages(request, outcome, name):
    """
    Shows an error message for each item refused by a group operation,
    telling whose item it is and why it was refused.

    Args:
        request: The current HttpRequest.
        outcome: The services.GroupOutcome.
        name: A callable returning the name to show for an item (the student).
    """
    for item, reasons in outcome.refused:
        messages.error(
            request,
            _("%(student)s: not done. %(reasons)s") % {"student": name(item), "reasons": " ".join(reasons)},
        )


def _diary_url(booking_id, area="tutor"):
    """Returns the URL of the diary page of a booking, in the tutor or manager area."""
    return reverse(f"{area}:diary", args=[booking_id])


@login_required
def diary(request, booking_id, entry_id=None):
    """
    Diary page of a booking: its entries and the editor, to write a new
    entry or (with entry_id) change a draft. The form can save as draft
    or save and submit for review.

    Args:
        request: The current HttpRequest.
        booking_id: The ActivityUserBooking primary key.
        entry_id: The ActivityUserLogBook to change, if any.

    Returns:
        The rendered page, or a redirect after saving.
    """
    area = _diary_area(request)
    booking = _diary_booking(request, booking_id)
    editing = None
    if entry_id is not None:
        editing = _diary_entry(request, entry_id)
        if editing.booking_id != booking.pk:
            raise PermissionDenied

    # Other students of the slot the same new entry can be written for.
    slot_mates = [] if editing else _slot_mates(booking)
    selected_mates = set()
    text = editing.log if editing else ""
    if request.method == "POST":
        text = request.POST.get("log", "")
        # "draft": save; "submit": save and submit for review (tutor);
        # "validate": save and validate (manager only, checked by the services).
        requested = request.POST.get("action", "draft")
        if requested == "validate" and booking.availability.activity_department.manager_id != request.user.pk:
            # Only the manager validates (the services check it too): a forged request.
            raise PermissionDenied
        selected_mates = set(request.POST.getlist("students"))
        targets = [booking] + [mate for mate in slot_mates if str(mate.pk) in selected_mates]
        group = services.new_log_group() if len(targets) > 1 else None
        submitted = []

        @transaction.atomic
        def save(target):
            # All or nothing for each student: a refused step undoes the previous ones.
            if editing:
                entry = services.edit_log_entry(editing, request.user, text)
            else:
                entry = services.add_log_entry(target, request.user, text, group=group)
            if requested in ("submit", "validate") and entry.status == LogBookStatus.DRAFT:
                # A single summary email to the manager, sent below.
                entry = services.submit_log_entry(entry, request.user, notify=False)
                if requested == "submit":
                    submitted.append(entry)
            if requested == "validate":
                if entry.status == LogBookStatus.SUBMITTED:
                    entry = services.take_log_entry(entry, request.user)
                if entry.status == LogBookStatus.TAKEN:
                    entry = services.validate_log_entry(entry, request.user)
            return entry

        outcome = services.run_each(targets, save)
        if len(submitted) == 1:
            notifications.diary_submitted(submitted[0])
        elif submitted:
            notifications.diary_submitted_summary(submitted)
        _refused_messages(request, outcome, lambda target: target.enrollment.user)
        if outcome.done:
            status = outcome.done[0].status
            if status == LogBookStatus.VALIDATED:
                message = _("Diary entry saved and validated.")
            elif status == LogBookStatus.SUBMITTED:
                message = _("Diary entry sent to the manager for review.")
            else:
                message = _("Diary entry saved as draft.")
            if len(targets) > 1:
                message = _("%(message)s Students: %(students)s.") % {
                    "message": message,
                    "students": ", ".join(str(entry.booking.enrollment.user) for entry in outcome.done),
                }
            messages.success(request, message)
        if outcome.done:
            return redirect(_diary_url(booking.pk, area))
        # Everything refused: the page is shown again with the text, to correct it.

    entries = list(
        booking.log_entries
        .filter(deleted_at__isnull=True)
        .select_related("created_by")
        .prefetch_related(Prefetch("history", queryset=ActivityUserLogBookHistory.objects.select_related("created_by")))
        .order_by("created_at")
    )
    is_manager = booking.availability.activity_department.manager_id == request.user.pk
    for entry in entries:
        entry.events = sorted(entry.history.all(), key=lambda h: (h.created_at, h.pk))
        for event in entry.events:
            # The text snapshot is shown for the events that changed it.
            event.shows_text = event.action in (LogBookAction.CREATED, LogBookAction.EDITED)
        last = entry.events[-1] if entry.events else None
        entry.returned_note = (
            last.notes if entry.status == LogBookStatus.DRAFT and last and last.action == LogBookAction.RETURNED else ""
        )
        # Actions shown for the entry; the services check the same rules.
        taken_by_me = entry.status == LogBookStatus.TAKEN and entry.taken_by_id == request.user.pk
        entry.can_edit = entry != editing and (
            entry.status == LogBookStatus.DRAFT or (is_manager and taken_by_me)
        )
        entry.can_submit = entry.status == LogBookStatus.DRAFT
        entry.can_withdraw = entry.status == LogBookStatus.SUBMITTED
        entry.can_delete = is_manager or entry.status in (LogBookStatus.DRAFT, LogBookStatus.SUBMITTED)
        entry.can_take = is_manager and (
            entry.status == LogBookStatus.SUBMITTED or (entry.status == LogBookStatus.TAKEN and not taken_by_me)
        )
        entry.can_review = is_manager and taken_by_me
        entry.can_cancel_validation = is_manager and entry.status == LogBookStatus.VALIDATED
        entry.badge_class = LOG_STATUS_BADGE_CLASSES[entry.status]
    context = {
        "booking": booking,
        "availability": booking.availability,
        "entries": entries,
        "editing": editing,
        "text": text,
        "is_certified": booking.status == BookingStatus.CERTIFIED,
        "can_write": booking.status == BookingStatus.CERTIFIED and booking.availability.date_end <= timezone.now(),
        "is_manager": is_manager,
        "slot_mates": slot_mates,
        "selected_mates": selected_mates,
        "status_history": booking.status_history.select_related("created_by").order_by("created_at", "pk"),
        # Links of the page stay in the area it was opened from.
        "diary_url_name": f"{area}:diary",
        "diary_edit_url_name": f"{area}:diary_edit",
        "group_url_name": f"{area}:diary_group",
        "area_label": _("Manager area") if area == "manager" else _("Tutor area"),
        "area_url": reverse("manager:home") if area == "manager" else _day_url(
            timezone.localtime(booking.availability.date_start).date()
        ),
    }
    logger.debug("Diary page of %s for %s", describe(booking), describe_user(request.user))
    return render(request, "booking/tutor/diary.html", context)


def _entry_action(request, entry_id, service, success_message):
    """
    Runs a POST action on a diary entry and goes back to its diary page.

    Args:
        request: The current HttpRequest.
        entry_id: The ActivityUserLogBook primary key.
        service: The service, called as service(entry, user).
        success_message: The message to show on success.

    Returns:
        A redirect to the diary page of the entry booking.
    """
    entry = _diary_entry(request, entry_id)
    _run(request, lambda: service(entry, request.user), success_message)
    # Back to the page of origin (e.g. the diary in the manager area), if safe.
    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect(_diary_url(entry.booking_id))


@login_required
@require_POST
def entry_submit(request, entry_id):
    """Submits a draft diary entry for review."""
    return _entry_action(request, entry_id, services.submit_log_entry, _("Diary entry sent to the manager for review."))


@login_required
@require_POST
def entry_withdraw(request, entry_id):
    """Withdraws the review request of a diary entry, back to draft."""
    return _entry_action(request, entry_id, services.withdraw_log_entry, _("Review request withdrawn: the entry is a draft again."))


@login_required
@require_POST
def entry_delete(request, entry_id):
    """Deletes a diary entry (kept in the history)."""
    return _entry_action(request, entry_id, services.delete_log_entry, _("Diary entry deleted."))


# --- Entries written for several students ---------------------------------

# Actions of the group page: (service runner, success message) by area.
# Each runner takes (entries, user, notes) and returns a GroupOutcome.
GROUP_ACTIONS = {
    "tutor": {
        "submit": (
            lambda entries, user, notes: services.submit_log_entries(entries, user),
            gettext_lazy("Entries sent to the manager for review: %(count)s."),
        ),
        "withdraw": (
            lambda entries, user, notes: services.withdraw_log_entries(entries, user),
            gettext_lazy("Review requests withdrawn: %(count)s."),
        ),
    },
    "manager": {
        "take": (
            lambda entries, user, notes: services.take_log_entries(entries, user),
            gettext_lazy("Entries taken in charge: %(count)s."),
        ),
        "validate": (
            lambda entries, user, notes: services.validate_log_entries(entries, user),
            gettext_lazy("Entries validated: %(count)s."),
        ),
        "return": (
            lambda entries, user, notes: services.return_log_entries(entries, user, notes),
            gettext_lazy("Entries returned to the tutor: %(count)s."),
        ),
        "cancel_validation": (
            lambda entries, user, notes: services.cancel_log_validations(entries, user),
            gettext_lazy("Validations cancelled: %(count)s."),
        ),
    },
}


@login_required
def diary_group(request, group):
    """
    Page of the entries written once for several students of a slot: the
    common text, each student's entry with its status, and the actions to
    run on the selected entries at once (tutor: submit, withdraw; manager:
    take in charge, validate, return with a note, cancel validation).

    Each entry is processed on its own: the allowed ones are done, the
    others are listed with the reason.

    Args:
        request: The current HttpRequest; on POST, "action", the
            "entries" ids and (to return) "notes".
        group: The UUID of the group.

    Returns:
        The rendered page, or a redirect after an action.
    """
    area = _diary_area(request)
    entries = list(
        ActivityUserLogBook.objects
        .filter(
            _usable_bookings_q("booking__"),
            group=group,
            deleted_at__isnull=True,
            booking__availability__activity_department__in=_area_departments(request),
        )
        .select_related(
            "created_by",
            "taken_by",
            "booking__enrollment__user",
            "booking__availability__activity_department__activity__sector",
            "booking__availability__activity_department__department__site__organization",
            "booking__availability__activity_department__manager",
        )
        .prefetch_related("history")
        .order_by("booking__enrollment__user__last_name", "booking__enrollment__user__first_name")
    )
    if not entries:
        raise Http404
    actions = GROUP_ACTIONS[area]

    if request.method == "POST":
        requested = request.POST.get("action", "")
        selected = set(request.POST.getlist("entries"))
        chosen = [entry for entry in entries if str(entry.pk) in selected]
        if requested not in actions:
            messages.error(request, _("Choose a valid action."))
        elif not chosen:
            messages.error(request, _("Select at least one student."))
        else:
            run, success_message = actions[requested]
            outcome = run(chosen, request.user, request.POST.get("notes", ""))
            _refused_messages(request, outcome, lambda entry: entry.booking.enrollment.user)
            if outcome.done:
                messages.success(request, success_message % {"count": len(outcome.done)})
        return redirect(reverse(f"{area}:diary_group", args=[group]))

    common_text = services.mark_text_changes(entries)
    for entry in entries:
        entry.badge_class = LOG_STATUS_BADGE_CLASSES[entry.status]
    availability = entries[0].booking.availability
    context = {
        "group": group,
        "entries": entries,
        "common_text": common_text,
        "availability": availability,
        "is_manager": area == "manager",
        "notes": request.POST.get("notes", ""),
        "diary_url_name": f"{area}:diary",
        "area_label": _("Manager area") if area == "manager" else _("Tutor area"),
        "area_url": reverse("manager:home") if area == "manager" else _day_url(
            timezone.localtime(availability.date_start).date()
        ),
    }
    return render(request, "booking/tutor/group.html", context)


# --- Diary history -----------------------------------------------------------

# Entries per page in the diary history.
HISTORY_PAGE_SIZE = 25


class DiaryHistoryForm(forms.Form):
    """Filters of the diary history (GET). Choices are limited to the user's departments."""

    q = forms.CharField(label=_("Student"), required=False, max_length=100)
    activity = forms.TypedChoiceField(label=_("Activity"), required=False, coerce=int, empty_value=None)
    department = forms.TypedChoiceField(label=_("Department"), required=False, coerce=int, empty_value=None)
    date_from = forms.DateField(label=_("From"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    date_to = forms.DateField(label=_("To"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    status = forms.TypedChoiceField(label=_("Status"), required=False, coerce=int, empty_value=None)

    def __init__(self, *args, departments, **kwargs):
        """
        Args:
            departments: The ActivityDepartment queryset the user can see.
        """
        super().__init__(*args, **kwargs)
        departments = departments.select_related("activity__apprenticeship", "activity__sector", "department__site__organization")
        activities = {ad.activity_id: ad.activity for ad in departments}
        places = {ad.department_id: ad.department for ad in departments}
        all_label = [("", _("All"))]
        self.fields["activity"].choices = all_label + sorted(
            ((pk, str(activity)) for pk, activity in activities.items()), key=lambda choice: choice[1]
        )
        self.fields["department"].choices = all_label + sorted(
            ((pk, str(department)) for pk, department in places.items()), key=lambda choice: choice[1]
        )
        self.fields["status"].choices = all_label + list(LogBookStatus.choices)
        for field in self.fields.values():
            css = "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            field.widget.attrs["class"] = css


@login_required
def diary_history(request):
    """
    History of the diary entries of the user's activity departments (tutor
    area) or of the managed ones (manager area), with filters and pagination.

    Args:
        request: The current HttpRequest, with the filters in GET.

    Returns:
        The rendered page.
    """
    area = _diary_area(request)
    departments = _area_departments(request)
    form = DiaryHistoryForm(request.GET or None, departments=departments)
    entries = (
        ActivityUserLogBook.objects
        .filter(
            visibility.enrollment_q("booking__enrollment__"),
            booking__availability__activity_department__in=departments,
            deleted_at__isnull=True,
        )
        .select_related(
            "created_by",
            "booking__enrollment__user",
            "booking__availability__activity_department__activity__sector",
            "booking__availability__activity_department__activity__apprenticeship",
            "booking__availability__activity_department__department__site__organization",
        )
        .order_by("-booking__availability__date_start", "-created_at")
    )
    if form.is_valid():
        data = form.cleaned_data
        if data["q"]:
            for word in data["q"].split():
                entries = entries.filter(
                    Q(booking__enrollment__user__last_name__icontains=word)
                    | Q(booking__enrollment__user__first_name__icontains=word)
                    | Q(booking__enrollment__user__username__icontains=word)
                )
        if data["activity"]:
            entries = entries.filter(booking__availability__activity_department__activity_id=data["activity"])
        if data["department"]:
            entries = entries.filter(booking__availability__activity_department__department_id=data["department"])
        # Local days converted to UTC bounds in Python (portable, see core.dates).
        entries = entries.filter(
            **local_day_filter("booking__availability__date_start", data["date_from"], data["date_to"])
        )
        if data["status"]:
            entries = entries.filter(status=data["status"])

    page = Paginator(entries, HISTORY_PAGE_SIZE).get_page(request.GET.get("pagina"))
    for entry in page:
        entry.badge_class = LOG_STATUS_BADGE_CLASSES[entry.status]
    # Filters kept in the pagination links.
    filters = request.GET.copy()
    filters.pop("pagina", None)
    logger.debug("Diary history (%s area) for %s: %s entries", area, describe_user(request.user), page.paginator.count)
    context = {
        "form": form,
        "page": page,
        "filters": filters.urlencode(),
        "diary_url_name": f"{area}:diary",
        "area_label": _("Manager area") if area == "manager" else _("Tutor area"),
        "area_url": reverse("manager:home") if area == "manager" else reverse("tutor:day"),
        "history_url": reverse(f"{area}:history"),
    }
    return render(request, "booking/tutor/history.html", context)
