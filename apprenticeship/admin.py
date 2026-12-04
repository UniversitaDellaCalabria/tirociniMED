import logging

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models
from django.forms.models import BaseInlineFormSet
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import formats, timezone
from django.utils.dates import WEEKDAYS
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline
from unfold.decorators import action
from unfold.widgets import (
    UnfoldAdminCheckboxSelectMultipleWidget,
    UnfoldAdminIntegerFieldWidget,
    UnfoldAdminSingleDateWidget,
    UnfoldAdminSingleTimeWidget,
    UnfoldAdminTextareaWidget,
)

from booking import services as booking_services
from booking.models import ActivityAvailability
from core.admin import UserStampedAdminMixin

from .models import ActivityDepartment, Apprenticeship, ApprenticeshipActivity, ScientificDisciplinarSector, Tutor


logger = logging.getLogger(__name__)


def admin_link(obj):
    """
    Link to the admin change page of an object (to move up in the cascade).

    Args:
        obj: A model instance, or None.

    Returns:
        Safe HTML with the link, or "-".
    """
    if obj is None or obj.pk is None:
        return "-"
    opts = obj._meta
    url = reverse(f"admin:{opts.app_label}_{opts.model_name}_change", args=[obj.pk])
    return format_html('<a href="{}">{}</a>', url, obj)

@admin.register(ScientificDisciplinarSector)
class ScientificDisciplinarSectorAdmin(UserStampedAdminMixin, ModelAdmin):
    list_display = ["code", "label", "updated_at"]
    list_display_links = ["code", "label"]
    search_fields = ["code", "label"]
    readonly_fields = ["created_at", "updated_at"]
    fields = ["code", "label", "created_at", "created_by", "updated_at", "updated_by"]


class ApprenticeshipActivityInlineFormSet(BaseInlineFormSet):
    """Activities of an apprenticeship, edited together with it."""

    def clean(self):
        """
        Prevents an active apprenticeship without active activities.

        The apprenticeship values submitted in the same request are
        already applied to self.instance, so both are checked together.

        Raises:
            ValidationError: If the apprenticeship is active and no
                activity remains active.
        """
        super().clean()
        if not self.instance.is_active:
            return
        has_active_activity = any(
            form.cleaned_data.get("is_active") and not form.cleaned_data.get("DELETE")
            for form in self.forms
            if form.cleaned_data
        )
        if not has_active_activity:
            logger.warning("Apprenticeship#%s: activation without active activities refused", self.instance.pk)
            raise ValidationError(_("An apprenticeship can be active only if it has at least one active activity."))


class ActivityDepartmentInline(TabularInline):
    """Departments of an activity, with their manager (also nested in the apprenticeship page)."""

    model = ActivityDepartment
    extra = 0
    fields = ["department", "manager", "is_active"]
    autocomplete_fields = ["department", "manager"]
    show_change_link = True


class ApprenticeshipActivityInline(TabularInline):
    model = ApprenticeshipActivity
    formset = ApprenticeshipActivityInlineFormSet
    extra = 0
    fields = ["sector", "ects", "min_entries", "is_active"]
    autocomplete_fields = ["sector"]
    show_change_link = True
    # Nested inline (Unfold): the departments of each activity, in the apprenticeship page.
    # Tutors and slots are managed in the activity department page.
    inlines = [ActivityDepartmentInline]


@admin.register(Apprenticeship)
class ApprenticeshipAdmin(UserStampedAdminMixin, ModelAdmin):
    list_display = ["name", "cohort", "year", "semester", "date_start", "date_end", "min_ects", "is_active"]
    list_filter = ["is_active", "cohort", "year", "semester"]
    search_fields = ["name", "activities__sector__code", "activities__sector__label"]
    inlines = [ApprenticeshipActivityInline]
    readonly_fields = ["created_at", "updated_at"]
    fieldsets = [
        (None, {"fields": ["name", "cohort", "year", "semester", "date_start", "date_end", "min_ects", "cancellation_hours", "is_active"]}),
        (_("Other"), {"fields": ["created_at", "created_by", "updated_at", "updated_by"], "classes": ["collapse"]}),
    ]
    actions_detail = ["import_enrollments"]

    @action(description=_("Import enrollments"), url_path="importa-iscrizioni", icon="upload_file")
    def import_enrollments(self, request, object_id):
        """Bulk enrollment of students in this apprenticeship (see booking.admin.import_enrollments_view)."""
        from booking.admin import import_enrollments_view

        apprenticeship = get_object_or_404(Apprenticeship, pk=object_id)
        return import_enrollments_view(
            self, request, apprenticeship=apprenticeship,
            back_url=reverse("admin:apprenticeship_apprenticeship_change", args=[apprenticeship.pk]),
        )



class TutorInline(TabularInline):
    model = Tutor
    extra = 0
    fields = ["user", "is_active"]
    autocomplete_fields = ["user"]


def leaves_apprenticeship_without_active_activities(activities):
    """
    Checks if removing the given activities would leave an active
    apprenticeship without active activities.

    Args:
        activities: The ApprenticeshipActivity objects that would be
            deactivated, moved or deleted.

    Returns:
        The list of apprenticeships that would be left without
        active activities.
    """
    removed = {}
    for activity in activities:
        if activity.is_active and activity.apprenticeship.is_active:
            removed.setdefault(activity.apprenticeship, []).append(activity.pk)
    return [
        apprenticeship
        for apprenticeship, pks in removed.items()
        if not apprenticeship.has_active_activities(exclude=pks)
    ]


class ApprenticeshipActivityForm(forms.ModelForm):
    """Activity form that keeps at least one active activity per active apprenticeship."""

    class Meta:
        model = ApprenticeshipActivity
        fields = "__all__"

    def clean(self):
        """
        Prevents deactivating, or moving to another apprenticeship, the last
        active activity of an active apprenticeship.

        Returns:
            The cleaned data.

        Raises:
            ValidationError: If the apprenticeship would be left without
                active activities.
        """
        cleaned_data = super().clean()
        if not self.instance.pk:
            return cleaned_data
        original = ApprenticeshipActivity.objects.select_related("apprenticeship").get(pk=self.instance.pk)
        deactivated = not cleaned_data.get("is_active")
        moved = cleaned_data.get("apprenticeship") != original.apprenticeship
        if (deactivated or moved) and leaves_apprenticeship_without_active_activities([original]):
            logger.warning("ApprenticeshipActivity#%s: change refused, last active activity", original.pk)
            raise ValidationError(
                _("This is the last active activity of an active apprenticeship: deactivate the apprenticeship first.")
            )
        return cleaned_data


@admin.register(ApprenticeshipActivity)
class ApprenticeshipActivityAdmin(UserStampedAdminMixin, ModelAdmin):
    form = ApprenticeshipActivityForm
    list_display = ["apprenticeship", "sector", "ects", "min_entries", "is_active"]
    list_filter = ["is_active", "apprenticeship__cohort", "sector"]
    search_fields = ["apprenticeship__name", "sector__code", "sector__label"]
    list_select_related = ["apprenticeship", "sector"]
    autocomplete_fields = ["sector"]
    inlines = [ActivityDepartmentInline]
    readonly_fields = ["apprenticeship_link", "created_at", "updated_at"]

    @admin.display(description=_("Go to the apprenticeship"))
    def apprenticeship_link(self, obj):
        return admin_link(obj.apprenticeship if obj else None)

    def get_deleted_objects(self, objs, request):
        """
        Lists as protected the active apprenticeships that would be left
        without active activities, so the deletion is refused (both in the
        delete page and in the "delete selected" action).
        """
        deleted_objects, model_count, perms_needed, protected = super().get_deleted_objects(objs, request)
        activities = [obj for obj in objs if isinstance(obj, ApprenticeshipActivity)]
        for apprenticeship in leaves_apprenticeship_without_active_activities(activities):
            logger.warning("Apprenticeship#%s: deletion of its last active activities refused", apprenticeship.pk)
            protected.append(
                _("%(apprenticeship)s: it is active and would have no active activity")
                % {"apprenticeship": apprenticeship}
            )
        return deleted_objects, model_count, perms_needed, protected


class AvailabilityInline(TabularInline):
    """Upcoming slots of the activity department (past ones are in the Slots section)."""

    model = ActivityAvailability
    extra = 0
    fields = ["date_start", "date_end", "max_users", "description", "is_active"]
    # Short description box, so the row stays compact.
    formfield_overrides = {models.TextField: {"widget": UnfoldAdminTextareaWidget(attrs={"rows": 2})}}
    ordering = ["date_start"]
    show_change_link = True
    verbose_name_plural = _("upcoming slots")

    def get_queryset(self, request):
        return super().get_queryset(request).filter(date_end__gte=timezone.now())


class GenerateSlotsForm(forms.Form):
    """Recurring slots of an activity department (see booking.services.generate_availabilities)."""

    date_from = forms.DateField(label=_("From"), widget=UnfoldAdminSingleDateWidget)
    date_to = forms.DateField(label=_("To"), widget=UnfoldAdminSingleDateWidget)
    weekdays = forms.TypedMultipleChoiceField(
        label=_("Days of the week"),
        coerce=int,
        choices=list(WEEKDAYS.items()),
        widget=UnfoldAdminCheckboxSelectMultipleWidget,
    )
    time_start = forms.TimeField(label=_("Start time"), widget=UnfoldAdminSingleTimeWidget)
    time_end = forms.TimeField(label=_("End time"), widget=UnfoldAdminSingleTimeWidget)
    max_users = forms.IntegerField(label=_("Seats per slot"), min_value=1, initial=5, widget=UnfoldAdminIntegerFieldWidget)
    description = forms.CharField(
        label=_("Description"),
        required=False,
        help_text=_("Optional: the nature of the slots (e.g. seminar), the same for all of them."),
        widget=UnfoldAdminTextareaWidget(attrs={"rows": 2}),
    )


@admin.register(ActivityDepartment)
class ActivityDepartmentAdmin(UserStampedAdminMixin, ModelAdmin):
    list_display = ["activity", "department", "manager", "is_active"]
    list_filter = ["is_active", "activity__apprenticeship", "department__site__organization"]
    search_fields = [
        "activity__apprenticeship__name",
        "activity__sector__code",
        "activity__sector__label",
        "department__name",
        "manager__last_name",
        "manager__first_name",
    ]
    list_select_related = ["activity__apprenticeship", "activity__sector", "department__site__organization", "manager"]
    autocomplete_fields = ["activity", "department", "manager"]
    # Tutors and upcoming slots are edited here; slots created inline get created_by.
    inlines = [TutorInline, AvailabilityInline]
    readonly_fields = ["activity_link", "created_at", "updated_at"]
    actions_detail = ["generate_slots"]

    @admin.display(description=_("Go to the activity"))
    def activity_link(self, obj):
        return admin_link(obj.activity if obj else None)

    @action(description=_("Generate recurring slots"), url_path="genera-turni", icon="event_repeat")
    def generate_slots(self, request, object_id):
        """
        Staff page to create recurring slots of the activity department,
        always within the apprenticeship period.

        Args:
            request: The current HttpRequest.
            object_id: The ActivityDepartment primary key.

        Returns:
            The form page, or a redirect to the activity department after
            creating the slots.
        """
        if not request.user.is_staff:
            raise PermissionDenied
        activity_department = get_object_or_404(
            ActivityDepartment.objects.select_related("activity__apprenticeship", "activity__sector", "department__site__organization"),
            pk=object_id,
        )
        apprenticeship = activity_department.activity.apprenticeship
        change_url = reverse("admin:apprenticeship_activitydepartment_change", args=[activity_department.pk])
        form = GenerateSlotsForm(
            request.POST or None,
            initial={"date_from": max(apprenticeship.date_start, timezone.localdate()), "date_to": apprenticeship.date_end},
        )
        if request.method == "POST" and form.is_valid():
            data = form.cleaned_data
            try:
                created, skipped = booking_services.generate_availabilities(
                    activity_department,
                    request.user,
                    data["date_from"],
                    data["date_to"],
                    data["weekdays"],
                    data["time_start"],
                    data["time_end"],
                    data["max_users"],
                    description=data["description"],
                )
            except booking_services.BookingError as error:
                form.add_error(None, error)
            else:
                self.message_user(
                    request,
                    _("Slots created: %(created)s. Already existing (skipped): %(skipped)s.")
                    % {"created": len(created), "skipped": skipped},
                    messages.SUCCESS,
                )
                return redirect(change_url)
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "original": activity_department,
            "title": _("Generate recurring slots"),
            "subtitle": str(activity_department),
            "form": form,
            "back_url": change_url,
            "period": _("Apprenticeship period: %(start)s – %(end)s. Slots outside it are not allowed.") % {
                "start": formats.date_format(apprenticeship.date_start, "SHORT_DATE_FORMAT"),
                "end": formats.date_format(apprenticeship.date_end, "SHORT_DATE_FORMAT"),
            },
        }
        return TemplateResponse(request, "admin/apprenticeship/activitydepartment/generate_slots.html", context)


@admin.register(Tutor)
class TutorAdmin(UserStampedAdminMixin, ModelAdmin):
    list_display = ["user", "activity_department", "is_active"]
    list_filter = ["is_active", "activity_department__department__site__organization"]
    search_fields = [
        "user__username",
        "user__first_name",
        "user__last_name",
        "activity_department__department__name",
    ]
    list_select_related = [
        "user",
        "activity_department__department__site__organization",
        "activity_department__activity__apprenticeship",
        "activity_department__activity__sector",
    ]
    autocomplete_fields = ["user", "activity_department"]
    readonly_fields = ["created_at", "updated_at"]
