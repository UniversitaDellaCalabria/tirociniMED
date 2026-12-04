from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.models import ActivableModel, TimeStampedModel, UserStampedModel
from structures.models import Department


def current_year():
    """Returns the current local year, used as default cohort."""
    return timezone.localtime().year


class ScientificDisciplinarSector(TimeStampedModel, UserStampedModel):
    """
    Scientific disciplinary sector of the activities: a code (e.g. MED/45)
    and its name (e.g. Scienze infermieristiche generali, cliniche e pediatriche).
    """

    code = models.CharField(_("code"), max_length=20, unique=True, help_text=_("E.g. MED/45."))
    label = models.CharField(_("name"), max_length=255, blank=True)

    class Meta:
        verbose_name = _("scientific disciplinary sector")
        verbose_name_plural = _("scientific disciplinary sectors")
        ordering = ["code"]

    def __str__(self):
        """Code and name (e.g. "MED/45 – Scienze infermieristiche"), or the code only."""
        return f"{self.code} – {self.label}" if self.label else self.code


class Apprenticeship(TimeStampedModel, ActivableModel, UserStampedModel):
    """Training apprenticeship of a cohort in a given year and semester."""

    class Semester(models.IntegerChoices):
        FIRST = 1, _("first")
        SECOND = 2, _("second")

    name = models.CharField(_("name"), max_length=255)
    cohort = models.IntegerField(_("cohort"), default=current_year)
    year = models.PositiveSmallIntegerField(_("year"), default=1)
    semester = models.IntegerField(_("semester"), choices=Semester)
    date_start = models.DateField(_("start date"))
    date_end = models.DateField(_("end date"))
    min_ects = models.DecimalField(
        _("minimum ECTS"),
        max_digits=5,
        decimal_places=2,
        default=Decimal("0"),
        validators=[MinValueValidator(Decimal("0"))],
        help_text=_("ECTS the student must earn to complete the apprenticeship. If 0, all the activities must be completed."),
    )
    cancellation_hours = models.PositiveIntegerField(
        _("cancellation hours"),
        default=0,
        help_text=_("A booking can be cancelled until this many hours before the start of the availability."),
    )

    class Meta:
        verbose_name = _("apprenticeship")
        verbose_name_plural = _("apprenticeships")
        ordering = ["-cohort", "year", "semester", "name"]
        constraints = [
            models.CheckConstraint(
                condition=Q(date_end__gte=F("date_start")),
                name="apprenticeship_apprenticeship_dates_order",
                violation_error_message=_("The end date must not be before the start date."),
            ),
            models.CheckConstraint(
                condition=Q(min_ects__gte=0),
                name="apprenticeship_apprenticeship_min_ects_non_negative",
            ),
        ]

    def __str__(self):
        return _("%(name)s (%(cohort)s, year %(year)s, semester %(semester)s)") % {
            "name": self.name, "cohort": self.cohort, "year": self.year, "semester": self.semester,
        }

    def has_active_activities(self, exclude=()):
        """
        Checks if the apprenticeship has active activities in the database.

        Args:
            exclude: Primary keys of activities to ignore.

        Returns:
            True if at least one active activity, not excluded, exists.
        """
        return self.activities.filter(is_active=True).exclude(pk__in=exclude).exists()


class ApprenticeshipActivity(TimeStampedModel, ActivableModel, UserStampedModel):
    """Activity of an apprenticeship, worth `ects` once completed."""

    apprenticeship = models.ForeignKey(
        Apprenticeship,
        on_delete=models.PROTECT,
        related_name="activities",
        verbose_name=_("apprenticeship"),
    )
    ects = models.DecimalField(
        _("ECTS"),
        max_digits=5,
        decimal_places=2,
        default=Decimal("1"),
        validators=[MinValueValidator(Decimal("0"))],
    )
    sector = models.ForeignKey(
        ScientificDisciplinarSector,
        on_delete=models.PROTECT,
        related_name="activities",
        verbose_name=_("sector"),
    )
    min_entries = models.PositiveIntegerField(
        _("minimum entries"),
        default=3,
        help_text=_("Certified attendances needed to complete the activity."),
    )
    description = models.TextField(
        _("description"),
        blank=True,
        help_text=_("Optional: the nature of the activity (e.g. seminar), shown wherever the activity appears and in the emails."),
    )

    class Meta:
        verbose_name = _("apprenticeship activity")
        verbose_name_plural = _("apprenticeship activities")
        ordering = ["apprenticeship", "sector__code"]
        constraints = [
            models.CheckConstraint(
                condition=Q(ects__gte=0),
                name="apprenticeship_activity_ects_non_negative",
            ),
        ]

    def __str__(self):
        # Credits without useless decimals (e.g. 2.00 -> 2, 1.50 -> 1.5).
        ects = format(self.ects.normalize(), "f") if self.ects is not None else ""
        return f"{self.apprenticeship} - {self.sector} (" + _("%(ects)s ECTS") % {"ects": ects} + ")"


class ActivityDepartment(TimeStampedModel, ActivableModel, UserStampedModel):
    """
    Department where an activity takes place, with its manager.

    An activity can take place in several departments: each one has a
    single manager and its own tutors.
    """

    activity = models.ForeignKey(
        ApprenticeshipActivity,
        on_delete=models.PROTECT,
        related_name="departments",
        verbose_name=_("activity"),
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="activity_departments",
        verbose_name=_("department"),
    )
    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="managed_activity_departments",
        verbose_name=_("manager"),
        help_text=_("Department manager for this activity. Can also be one of its tutors."),
    )

    class Meta:
        verbose_name = _("activity department")
        verbose_name_plural = _("activity departments")
        ordering = ["activity", "department__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["activity", "department"],
                name="apprenticeship_activitydepartment_activity_department_unique",
            ),
        ]

    def __str__(self):
        # The department with its site and organization: equal department
        # names exist in different structures.
        return f"{self.activity} - {self.department}"


class Tutor(TimeStampedModel, ActivableModel, UserStampedModel):
    """Assignment of a user as tutor of an activity in a department."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="tutor_assignments",
        verbose_name=_("user"),
    )
    activity_department = models.ForeignKey(
        ActivityDepartment,
        on_delete=models.PROTECT,
        related_name="tutors",
        verbose_name=_("activity department"),
    )

    class Meta:
        verbose_name = _("tutor")
        verbose_name_plural = _("tutors")
        ordering = ["user__last_name", "user__first_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "activity_department"],
                name="apprenticeship_tutor_user_activity_department_unique",
            ),
        ]

    def __str__(self):
        return f"{self.user} - {self.activity_department}"
