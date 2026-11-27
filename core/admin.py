from django.contrib import admin
from unfold.contrib.filters.admin import RangeDateFilter
from unfold.utils import parse_date_str

from .dates import local_day_filter
from .models import UserStampedModel


class UserStampedAdminMixin:
    """
    Shows created_by/updated_by as read-only fields and stamps the object
    saved in the admin. Inline objects (nested ones included) are stamped by
    UserStampedModel.save itself, with the user of the request: the inline
    saving of the admin (and of Unfold, for nested inlines) is not overridden.
    """

    user_stamped_readonly_fields = ["created_by", "updated_by"]

    def get_readonly_fields(self, request, obj=None):
        """
        Adds the user stamp fields to the read-only fields.

        Args:
            request: The current HttpRequest.
            obj: The edited object, or None when adding.

        Returns:
            The list of read-only field names.
        """
        fields = list(super().get_readonly_fields(request, obj))
        if issubclass(self.model, UserStampedModel):
            fields += [f for f in self.user_stamped_readonly_fields if f not in fields]
        return fields

    @staticmethod
    def _stamp(obj, user):
        """
        Sets created_by (only on new objects) and updated_by.

        Args:
            obj: The model instance being saved.
            user: The user making the change.

        Returns:
            None.
        """
        if not isinstance(obj, UserStampedModel):
            return
        if obj._state.adding and not obj.created_by_id:
            obj.created_by = user
        obj.updated_by = user

    def save_model(self, request, obj, form, change):
        """Stamps the object before saving it."""
        self._stamp(obj, request.user)
        super().save_model(request, obj, form, change)


class UserStampedInlineMixin:
    """Shows created_by/updated_by as read-only fields in an inline."""

    def get_readonly_fields(self, request, obj=None):
        """
        Adds the user stamp fields to the read-only fields.

        Args:
            request: The current HttpRequest.
            obj: The parent object, or None when adding.

        Returns:
            The list of read-only field names.
        """
        fields = list(super().get_readonly_fields(request, obj))
        return fields + [f for f in ["created_by", "updated_by"] if f not in fields]


class LocalDayRangeFilter(RangeDateFilter):
    """
    "From / to" date filter for a DateTimeField, by local calendar day.

    Replaces date_hierarchy, which groups dates in the database in the local
    time zone (needs the time zone tables on MariaDB/MySQL): here the chosen
    days become UTC bounds in Python (core.dates), portable on every database.
    The "to" day is included. URL parameters: <field>_from, <field>_to
    (YYYY-MM-DD or a format of DATE_INPUT_FORMATS).
    """

    def queryset(self, request, queryset):
        """
        Filters the queryset by the chosen local days.

        Args:
            request: The current HttpRequest.
            queryset: The changelist queryset.

        Returns:
            The filtered queryset.
        """
        values = []
        for suffix in ("_from", "_to"):
            value = self.used_parameters.get(f"{self.parameter_name}{suffix}")
            values.append(parse_date_str(value) if isinstance(value, str) and value else None)
        return queryset.filter(**local_day_filter(self.field_path, *values))
