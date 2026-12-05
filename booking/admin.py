import logging

from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.text import Truncator
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, StackedInline, TabularInline
from unfold.decorators import action
from unfold.widgets import (
    UnfoldAdminFileFieldWidget,
    UnfoldAdminRadioSelectWidget,
    UnfoldAdminSelectWidget,
    UnfoldAdminTextareaWidget,
)

from apprenticeship.models import Apprenticeship
from core.admin import LocalDayRangeFilter, UserStampedAdminMixin

from . import enrollment_import, services

from .models import (
    ActivityAvailability,
    ActivityUserBooking,
    ActivityUserBookingStatus,
    ActivityUserLogBook,
    ActivityUserLogBookHistory,
    BookingStatus,
    Enrollment,
    RosterSummarySchedule,
)

logger = logging.getLogger(__name__)

User = get_user_model()


class AttendanceCorrectionForm(forms.Form):
    """Staff correction of a recorded attendance (see services.correct_attendance)."""

    status = forms.TypedChoiceField(
        label=_("Correct attendance"),
        coerce=int,
        choices=[
            (BookingStatus.CONFIRMED, _("To be recorded again by the tutor")),
            (BookingStatus.CERTIFIED, BookingStatus.CERTIFIED.label),
            (BookingStatus.ABSENT, BookingStatus.ABSENT.label),
            (BookingStatus.JUSTIFIED_ABSENT, BookingStatus.JUSTIFIED_ABSENT.label),
        ],
        widget=UnfoldAdminRadioSelectWidget,
    )
    notes = forms.CharField(
        label=_("Reason"),
        widget=UnfoldAdminTextareaWidget(attrs={"rows": 3}),
        help_text=_("Required: it is recorded in the attendance history."),
    )


class EnrollmentImportForm(forms.Form):
    """Students to enroll: pasted text or CSV file (see booking.enrollment_import)."""

    apprenticeship = forms.ModelChoiceField(
        label=_("Apprenticeship"),
        queryset=Apprenticeship.objects.order_by("-date_start", "name"),
        widget=UnfoldAdminSelectWidget,
    )
    text = forms.CharField(
        label=_("Students"),
        required=False,
        widget=UnfoldAdminTextareaWidget(attrs={"rows": 10, "placeholder": "RSSMRA85T10A562S; Rossi; Mario; mario.rossi@example.org"}),
        help_text=_("One student per row: codice fiscale; last name; first name; email. Last name, first name "
                    "and email are needed only to create users that do not exist yet."),
    )
    file = forms.FileField(
        label=_("CSV file"),
        required=False,
        widget=UnfoldAdminFileFieldWidget,
        help_text=_("Same columns as the text, separated by \";\" or \",\"; a header row is ignored."),
    )

    def __init__(self, *args, apprenticeship=None, **kwargs):
        super().__init__(*args, **kwargs)
        if apprenticeship is not None:
            # Import from the apprenticeship page: the apprenticeship is fixed.
            self.fields["apprenticeship"].queryset = Apprenticeship.objects.filter(pk=apprenticeship.pk)
            self.fields["apprenticeship"].initial = apprenticeship.pk
            self.fields["apprenticeship"].widget = forms.HiddenInput()

    def clean(self):
        data = super().clean()
        text, upload = data.get("text", "").strip(), data.get("file")
        if text and upload:
            raise ValidationError(_("Write the students or upload a file, not both."))
        if upload:
            if upload.size > 2 * 1024 * 1024:
                raise ValidationError(_("The file is too large (at most 2 MB)."))
            text = enrollment_import.read_upload(upload)
        data["content"] = text
        return data


class EnrollmentImportConfirmForm(forms.Form):
    """The previewed input, sent back to confirm the import."""

    apprenticeship = forms.ModelChoiceField(queryset=Apprenticeship.objects.all(), widget=forms.HiddenInput)
    content = forms.CharField(widget=forms.HiddenInput, strip=False)


def import_enrollments_view(model_admin, request, apprenticeship=None, back_url=None):
    """
    Admin page to enroll many students in an apprenticeship: the input,
    then a preview of each row, then the confirmation.

    Args:
        model_admin: The ModelAdmin serving the page.
        request: The current HttpRequest.
        apprenticeship: The Apprenticeship, if fixed (apprenticeship page);
            otherwise it is chosen in the form.
        back_url: The page to go back to.

    Returns:
        The input or preview page, or a redirect to the enrollments of the
        apprenticeship after the import.
    """
    if not (request.user.is_staff and request.user.has_perm("booking.add_enrollment")):
        raise PermissionDenied
    can_create_users = request.user.has_perm(f"{User._meta.app_label}.add_user")
    back_url = back_url or reverse("admin:booking_enrollment_changelist")
    preview = None
    confirm_form = None
    form = EnrollmentImportForm(apprenticeship=apprenticeship)
    if request.method == "POST" and "confirm" in request.POST:
        confirm_form = EnrollmentImportConfirmForm(request.POST)
        if confirm_form.is_valid():
            chosen = confirm_form.cleaned_data["apprenticeship"]
            if apprenticeship is not None and chosen != apprenticeship:
                raise PermissionDenied
            try:
                result = enrollment_import.apply(
                    chosen, confirm_form.cleaned_data["content"], request.user, can_create_users=can_create_users
                )
            except ValidationError as error:
                model_admin.message_user(request, " ".join(error.messages), messages.ERROR)
                return redirect(request.path)
            model_admin.message_user(
                request,
                _("Enrolled: %(enrolled)s (new users: %(created)s). Already enrolled: %(already)s. "
                  "Rows with errors (skipped): %(errors)s.") % {
                    "enrolled": len(result.to_save),
                    "created": result.count(enrollment_import.RowStatus.CREATE),
                    "already": result.count(enrollment_import.RowStatus.ENROLLED)
                    + result.count(enrollment_import.RowStatus.INACTIVE),
                    "errors": result.count(enrollment_import.RowStatus.ERROR),
                },
                messages.SUCCESS,
            )
            return redirect(f"{reverse('admin:booking_enrollment_changelist')}?apprenticeship__id__exact={chosen.pk}")
        raise PermissionDenied
    if request.method == "POST":
        form = EnrollmentImportForm(request.POST, request.FILES, apprenticeship=apprenticeship)
        if form.is_valid():
            chosen = form.cleaned_data["apprenticeship"]
            try:
                preview = enrollment_import.analyse(chosen, form.cleaned_data["content"], can_create_users)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                confirm_form = EnrollmentImportConfirmForm(
                    initial={"apprenticeship": chosen.pk, "content": form.cleaned_data["content"]}
                )
    context = {
        **model_admin.admin_site.each_context(request),
        "opts": model_admin.model._meta,
        "original": apprenticeship,
        "title": _("Import enrollments"),
        "subtitle": str(apprenticeship) if apprenticeship else "",
        "form": form,
        "preview": preview,
        "confirm_form": confirm_form,
        "chosen": form.cleaned_data.get("apprenticeship") if preview else None,
        "can_create_users": can_create_users,
        "back_url": back_url,
        "statuses": enrollment_import.RowStatus,
    }
    return TemplateResponse(request, "admin/booking/enrollment/import.html", context)


@admin.register(Enrollment)
class EnrollmentAdmin(UserStampedAdminMixin, ModelAdmin):
    list_display = ["user", "apprenticeship", "is_active", "created_at"]
    list_filter = ["is_active", "apprenticeship__cohort", "apprenticeship"]
    search_fields = ["user__username", "user__first_name", "user__last_name", "apprenticeship__name"]
    list_select_related = ["user", "apprenticeship"]
    autocomplete_fields = ["user", "apprenticeship"]
    readonly_fields = ["created_at", "updated_at"]
    actions_list = ["import_enrollments"]

    @action(description=_("Import enrollments"), url_path="importa", icon="upload_file", permissions=["add"])
    def import_enrollments(self, request):
        """Bulk enrollment in an apprenticeship chosen in the form."""
        return import_enrollments_view(self, request)


@admin.register(ActivityAvailability)
class ActivityAvailabilityAdmin(UserStampedAdminMixin, ModelAdmin):
    list_display = ["activity_department", "date_start", "date_end", "short_description", "max_users", "free_seats_display", "is_active"]
    list_filter = [
        ("date_start", LocalDayRangeFilter),
        "is_active",
        "activity_department__activity__apprenticeship",
        "activity_department__activity__sector",
        "activity_department__department__site__organization",
    ]
    search_fields = [
        "activity_department__activity__apprenticeship__name",
        "activity_department__activity__sector__code",
        "activity_department__activity__sector__label",
        "activity_department__department__name",
        "description",
    ]
    list_select_related = [
        "activity_department__activity__apprenticeship",
        "activity_department__activity__sector",
        "activity_department__department__site__organization",
    ]
    autocomplete_fields = ["activity_department"]
    readonly_fields = ["created_at", "updated_at"]
    # No date_hierarchy: it needs the time zone tables on MariaDB/MySQL
    # (see core.admin.LocalDayRangeFilter).
    list_filter_submit = True

    @admin.display(description=_("free seats"))
    def free_seats_display(self, obj):
        return obj.free_seats()

    @admin.display(description=_("description"))
    def short_description(self, obj):
        """The description cut to a short line, for the list."""
        return Truncator(obj.description).chars(60) or "—"


class ActivityUserBookingStatusInline(TabularInline):
    """Status history of the booking, read-only: statuses change through booking.services."""

    model = ActivityUserBookingStatus
    extra = 0
    fields = ["status", "notes", "created_at", "created_by"]
    readonly_fields = fields
    ordering = ["created_at", "pk"]

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ReadOnlyInlineMixin:
    """Inline shown for consulting only: changes go through booking.services."""

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ActivityUserLogBookInline(ReadOnlyInlineMixin, StackedInline):
    """
    Log book of the booking, read-only: entries are written, validated and
    deleted through booking.services, which apply the rules and keep the history.
    """

    model = ActivityUserLogBook
    extra = 0
    fields = ["log", "created_at", "created_by", "validated_by", "validated_at", "deleted_by", "deleted_at"]
    readonly_fields = fields
    show_change_link = True


class ActivityUserLogBookHistoryInline(ReadOnlyInlineMixin, TabularInline):
    model = ActivityUserLogBookHistory
    extra = 0
    fields = ["created_at", "action", "created_by", "actor_role", "log"]
    readonly_fields = fields
    ordering = ["created_at", "pk"]


@admin.register(ActivityUserLogBook)
class ActivityUserLogBookAdmin(ModelAdmin):
    """Read-only log book with the history of each entry."""

    list_display = ["booking", "created_at", "created_by", "is_validated_display", "is_deleted_display"]
    list_filter = ["status", "booking__availability__activity_department__activity__apprenticeship"]
    search_fields = [
        "booking__enrollment__user__username",
        "booking__enrollment__user__first_name",
        "booking__enrollment__user__last_name",
        "log",
    ]
    list_select_related = ["booking__enrollment__user", "created_by"]
    fields = [
        "booking", "log", "created_at", "created_by",
        "validated_by", "validated_at", "deleted_by", "deleted_at",
    ]
    readonly_fields = fields
    inlines = [ActivityUserLogBookHistoryInline]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description=_("validated"), boolean=True, ordering="validated_at")
    def is_validated_display(self, obj):
        return obj.is_validated

    @admin.display(description=_("deleted"), boolean=True, ordering="deleted_at")
    def is_deleted_display(self, obj):
        return obj.is_deleted


@admin.register(ActivityUserBooking)
class ActivityUserBookingAdmin(ModelAdmin):
    """Read-only bookings: they are created and changed only by the web frontend."""

    list_display = ["enrollment", "availability", "status", "created_at"]
    list_filter = ["status", "availability__activity_department__activity__apprenticeship"]
    search_fields = [
        "enrollment__user__username",
        "enrollment__user__first_name",
        "enrollment__user__last_name",
    ]
    list_select_related = [
        "enrollment__user",
        "enrollment__apprenticeship",
        "availability__activity_department__activity__apprenticeship",
        "availability__activity_department__activity__sector",
        "availability__activity_department__department__site__organization",
    ]
    fields = ["enrollment", "availability", "status", "created_at", "created_by", "updated_at", "updated_by"]
    readonly_fields = fields
    inlines = [ActivityUserBookingStatusInline, ActivityUserLogBookInline]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        # Bookings are never deleted: use the DELETED status.
        return False

    # Button in the detail page toolbar (Unfold "detail action").
    actions_detail = ["correct_attendance"]

    @action(description=_("Correct attendance"), url_path="correggi-presenza", icon="edit_calendar")
    def correct_attendance(self, request, object_id):
        """
        Staff page to correct a recorded attendance, with a required reason.

        Args:
            request: The current HttpRequest.
            object_id: The ActivityUserBooking primary key.

        Returns:
            The form page, or a redirect to the booking after the correction.
        """
        if not request.user.is_staff:
            raise PermissionDenied
        booking = get_object_or_404(
            ActivityUserBooking.objects.select_related(
                "enrollment__user", "availability__activity_department__department__site__organization"
            ),
            pk=object_id,
        )
        change_url = reverse("admin:booking_activityuserbooking_change", args=[booking.pk])
        if booking.status not in services.ATTENDANCE_STATUSES:
            self.message_user(request, _("Only recorded attendances can be corrected."), messages.WARNING)
            return redirect(change_url)
        form = AttendanceCorrectionForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            try:
                services.correct_attendance(
                    booking, request.user, form.cleaned_data["status"], form.cleaned_data["notes"]
                )
            except services.BookingError as error:
                form.add_error(None, error)
            else:
                self.message_user(request, _("Attendance corrected."), messages.SUCCESS)
                return redirect(change_url)
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "original": booking,
            "title": _("Correct attendance"),
            "subtitle": str(booking),
            "form": form,
            "back_url": change_url,
            "has_diary": booking.log_entries.filter(deleted_at__isnull=True).exists(),
        }
        return TemplateResponse(request, "admin/booking/activityuserbooking/correct_attendance.html", context)


@admin.register(RosterSummarySchedule)
class RosterSummaryScheduleAdmin(UserStampedAdminMixin, ModelAdmin):
    list_display = ["name", "first_period_start", "period_days", "days_before", "last_period_start", "is_active"]
    list_filter = ["is_active"]
    search_fields = ["name"]
    fields = [
        "name", "first_period_start", "period_days", "days_before", "bcc", "is_active",
        "last_period_start", "created_by", "created_at", "updated_by", "updated_at",
    ]
    readonly_fields = ["last_period_start", "created_at", "updated_at"]
