"""
Manager frontend: review of the diary entries written by the tutors of the
departments the user manages (validate, return with a note, cancel a
validation). Editing goes through the shared diary page (tutor_views.diary).

The views only collect data and call booking.services, which apply all the
rules and record every action in the entry history.
"""
import datetime
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apprenticeship.models import ActivityDepartment

from core.log_format import describe_user
from . import services, visibility
from .models import ActivityUserLogBook, LogBookStatus

logger = logging.getLogger(__name__)

# Validated entries shown in the "recently validated" section.
RECENT_VALIDATIONS_DAYS = 30


def managed_activity_departments(user):
    """
    Returns the usable activity departments managed by the user (see
    booking.visibility).

    Args:
        user: The logged user.

    Returns:
        A queryset of ActivityDepartment.
    """
    return ActivityDepartment.objects.filter(visibility.activity_department_q(), manager=user)


def is_manager_user(user):
    """
    Checks if the user has the manager area.

    Args:
        user: The logged user.

    Returns:
        True if the user manages at least one active activity department.
    """
    return user.is_authenticated and managed_activity_departments(user).exists()


def _require_manager(request):
    """
    Raises PermissionDenied if the logged user manages no department.

    Args:
        request: The current HttpRequest.

    Raises:
        PermissionDenied: If the user is not a manager.
    """
    if not is_manager_user(request.user):
        logger.warning("%s denied access to the manager area", describe_user(request.user))
        raise PermissionDenied


def _entries(user):
    """
    Returns the not deleted diary entries of the departments managed by the user.

    Args:
        user: The logged user.

    Returns:
        A queryset of ActivityUserLogBook, with the related data for the page.
    """
    return (
        ActivityUserLogBook.objects
        .filter(
            visibility.availability_q("booking__availability__"),
            visibility.enrollment_q("booking__enrollment__"),
            booking__availability__activity_department__in=managed_activity_departments(user),
            deleted_at__isnull=True,
        )
        .select_related(
            "created_by",
            "submitted_by",
            "validated_by",
            "booking__enrollment__user",
            "booking__availability__activity_department__activity__sector",
            "booking__availability__activity_department__department__site__organization",
        )
        .prefetch_related("history")
    )


def _collapse_groups(entries):
    """
    Shows the entries of the same group (written once for several students)
    as one item: the first entry of the group, with `group_entries` set to
    all of them. Entries without a group, or alone in the list, are kept.

    Args:
        entries: A list of ActivityUserLogBook, with the history prefetched.

    Returns:
        The list of the items to show, in the original order.
    """
    groups = {}
    for entry in entries:
        if entry.group:
            groups.setdefault(entry.group, []).append(entry)
    items = []
    for entry in entries:
        members = groups.get(entry.group) if entry.group else None
        if not members or len(members) == 1:
            entry.group_entries = None
            items.append(entry)
        elif members[0] is entry:
            services.mark_text_changes(members)
            entry.group_entries = members
            items.append(entry)
    return items


@login_required
def home(request):
    """
    Manager page: entries to take in charge (submitted, or taken by a
    previous manager), entries taken in charge by the user (to validate or
    return) and entries validated in the last RECENT_VALIDATIONS_DAYS days.

    Args:
        request: The current HttpRequest.

    Returns:
        The rendered page.
    """
    _require_manager(request)
    since = timezone.now() - datetime.timedelta(days=RECENT_VALIDATIONS_DAYS)
    entries = _entries(request.user)
    to_take = list(
        entries.filter(
            Q(status=LogBookStatus.SUBMITTED) | (Q(status=LogBookStatus.TAKEN) & ~Q(taken_by=request.user))
        ).order_by("submitted_at")
    )
    taken = list(entries.filter(status=LogBookStatus.TAKEN, taken_by=request.user).order_by("taken_at"))
    for entry in to_take + taken:
        entry.can_take = entry in to_take
        entry.can_review = entry in taken
    validated = list(
        entries
        .filter(status=LogBookStatus.VALIDATED, validated_at__gte=since)
        .order_by("-validated_at")
    )
    counts = {"to_take_count": len(to_take), "taken_count": len(taken), "validated_count": len(validated)}
    to_take, taken, validated = _collapse_groups(to_take), _collapse_groups(taken), _collapse_groups(validated)
    logger.debug(
        "Manager page for %s: %s to take, %s taken, %s recently validated",
        describe_user(request.user), len(to_take), len(taken), len(validated),
    )
    context = {
        "to_take": to_take,
        "taken": taken,
        "validated": validated,
        "recent_days": RECENT_VALIDATIONS_DAYS,
        **counts,
    }
    return render(request, "booking/manager/home.html", context)


def _back(request, entry):
    """
    Returns the page to go back to after an action: the "next" parameter
    if it is a safe local URL, otherwise the manager page.

    Args:
        request: The current HttpRequest.
        entry: The ActivityUserLogBook acted on.

    Returns:
        A redirect response.
    """
    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect(reverse("manager:home"))


def _entry_action(request, entry_id, action, success_message):
    """
    Runs a manager action on an entry of a managed department.

    Args:
        request: The current HttpRequest.
        entry_id: The ActivityUserLogBook primary key.
        action: A callable taking the entry and running the service.
        success_message: The message to show on success.

    Returns:
        A redirect to the "next" page or to the manager page.
    """
    _require_manager(request)
    entry = get_object_or_404(_entries(request.user), pk=entry_id)
    try:
        action(entry)
    except services.BookingError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.success(request, success_message)
    return _back(request, entry)


@login_required
@require_POST
def take(request, entry_id):
    """Takes a diary entry under review in charge (locking it for the tutor)."""
    return _entry_action(
        request,
        entry_id,
        lambda entry: services.take_log_entry(entry, request.user),
        _("Diary entry taken in charge: you can now validate it or return it to the tutor."),
    )


@login_required
@require_POST
def validate(request, entry_id):
    """Validates a diary entry under review."""
    return _entry_action(
        request, entry_id, lambda entry: services.validate_log_entry(entry, request.user), _("Diary entry validated.")
    )


@login_required
@require_POST
def return_entry(request, entry_id):
    """Returns a diary entry under review to the tutor, with a note (field "notes")."""
    notes = request.POST.get("notes", "")
    return _entry_action(
        request,
        entry_id,
        lambda entry: services.return_log_entry(entry, request.user, notes),
        _("Diary entry returned to the tutor."),
    )


@login_required
@require_POST
def cancel_validation(request, entry_id):
    """Cancels the validation of a diary entry (back under review)."""
    return _entry_action(
        request,
        entry_id,
        lambda entry: services.cancel_log_validation(entry, request.user),
        _("Validation cancelled: the entry is under review again."),
    )
