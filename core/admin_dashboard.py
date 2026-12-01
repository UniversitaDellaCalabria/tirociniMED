"""
Admin dashboard (django-unfold DASHBOARD_CALLBACK): counters for the
operators, each linked to the admin section to act on, and today's slots.
"""
import logging

from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apprenticeship.models import Apprenticeship
from core.dates import local_day_range
from core.log_format import describe_user
from booking.models import (
    SEAT_STATUSES,
    ActivityAvailability,
    ActivityUserLogBook,
    BookingStatus,
    Enrollment,
    LogBookStatus,
)

logger = logging.getLogger(__name__)


def dashboard_callback(request, context):
    """
    Adds the dashboard data to the admin index context.

    Args:
        request: The current HttpRequest.
        context: The admin index context.

    Returns:
        The context with "kpis" (title, value, link, description) and
        "today_slots" (rows for the table of today's slots).
    """
    today = timezone.localdate()
    now = timezone.now()
    # Also correct on the days the clock changes (23 or 25 hours).
    day_start, day_end = local_day_range(today, today)
    # Parameters of core.admin.LocalDayRangeFilter on the slot changelist.
    today_filter = f"date_start_from={today.isoformat()}&date_start_to={today.isoformat()}"

    today_slots = list(
        ActivityAvailability.objects
        .filter(date_start__gte=day_start, date_start__lt=day_end, is_active=True)
        .select_related(
            "activity_department__activity__sector",
            "activity_department__activity__apprenticeship",
            "activity_department__department__site__organization",
        )
        .annotate(
            seats_taken=Count("bookings", filter=Q(bookings__status__in=SEAT_STATUSES)),
            to_record=Count("bookings", filter=Q(bookings__status=BookingStatus.CONFIRMED)),
        )
        .order_by("date_start")
    )
    to_record = sum(slot.to_record for slot in today_slots if slot.date_start <= now)
    waiting_entries = ActivityUserLogBook.objects.filter(
        deleted_at__isnull=True, status__in=[LogBookStatus.SUBMITTED, LogBookStatus.TAKEN]
    ).count()

    context["kpis"] = [
        {
            "title": _("Apprenticeships in progress"),
            "value": Apprenticeship.objects.filter(
                is_active=True, date_start__lte=today, date_end__gte=today
            ).count(),
            "link": reverse("admin:apprenticeship_apprenticeship_changelist") + "?is_active__exact=1",
        },
        {
            "title": _("Slots today"),
            "value": len(today_slots),
            "link": reverse("admin:booking_activityavailability_changelist") + "?" + today_filter,
        },
        {
            "title": _("Attendances to record today"),
            "value": to_record,
            "description": _("Confirmed bookings of slots already started."),
            "link": reverse("admin:booking_activityavailability_changelist") + "?" + today_filter,
        },
        {
            "title": _("Diary entries waiting for the managers"),
            "value": waiting_entries,
            "link": reverse("admin:booking_activityuserlogbook_changelist") + "?status__in=2,4",
        },
        {
            "title": _("Active enrollments"),
            "value": Enrollment.objects.filter(is_active=True, apprenticeship__is_active=True).count(),
            "link": reverse("admin:booking_enrollment_changelist") + "?is_active__exact=1",
        },
    ]
    context["today_slots"] = {
        "headers": [_("Time"), _("Activity"), _("Department"), _("Seats"), _("To record")],
        "rows": [
            [
                f"{timezone.localtime(slot.date_start):%H:%M}–{timezone.localtime(slot.date_end):%H:%M}",
                f"{slot.activity_department.activity.apprenticeship.name} · {slot.activity_department.activity.sector}",
                str(slot.activity_department.department),
                f"{slot.seats_taken}/{slot.max_users}",
                slot.to_record if slot.date_start <= now else "—",
            ]
            for slot in today_slots
        ],
    }
    logger.debug("Admin dashboard for %s", describe_user(request.user))
    return context
