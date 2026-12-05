import datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import models, transaction
from django.db.models import F, Q
from django.utils import formats, timezone
from django.utils.translation import gettext_lazy as _

from apprenticeship.models import ActivityDepartment, Apprenticeship
from core.models import ActivableModel, TimeStampedModel, UserStampedModel


class BookingStatus(models.IntegerChoices):
    """Statuses of a booking. The history is in ActivityUserBookingStatus."""

    CONFIRMED = 1, _("confirmed")  # booked by the user
    CERTIFIED = 2, _("certified")  # attendance certified by the tutor
    ABSENT = 3, _("absent")
    JUSTIFIED_ABSENT = 4, _("justified absent")
    QUEUED = 5, _("queued")  # waiting for a free seat
    DELETED = 6, _("deleted")  # cancelled by the user


# Statuses that take a seat of the availability.
SEAT_STATUSES = [BookingStatus.CONFIRMED, BookingStatus.CERTIFIED]

# Statuses that commit the user to the time of the slot: two of these
# bookings of the same user cannot overlap (queued ones too, since they
# can become confirmed).
OVERLAP_STATUSES = [BookingStatus.CONFIRMED, BookingStatus.CERTIFIED, BookingStatus.QUEUED]


def overlapping_bookings(user_id, date_start, date_end, exclude_availability_id=None):
    """
    Returns the bookings of a user, in any apprenticeship, whose slot
    overlaps the given time range. Contiguous slots do not overlap.

    Args:
        user_id: The primary key of the user.
        date_start: Start of the range.
        date_end: End of the range.
        exclude_availability_id: An availability to ignore (the one being
            booked or edited), or None.

    Returns:
        A queryset of ActivityUserBooking with status in OVERLAP_STATUSES.
    """
    bookings = ActivityUserBooking.objects.filter(
        enrollment__user_id=user_id,
        status__in=OVERLAP_STATUSES,
        availability__date_start__lt=date_end,
        availability__date_end__gt=date_start,
    )
    if exclude_availability_id is not None:
        bookings = bookings.exclude(availability_id=exclude_availability_id)
    return bookings


class LogBookStatus(models.IntegerChoices):
    """Review workflow of a log book entry."""

    DRAFT = 1, _("draft")  # written or returned: the tutor can change it
    SUBMITTED = 2, _("under review")  # waiting for the manager to take it in charge
    VALIDATED = 3, _("validated")
    TAKEN = 4, _("taken in charge")  # the manager is reviewing it: locked for the tutor


class ActorRole(models.IntegerChoices):
    """Role of the user acting on a log book entry, recorded in its history."""

    TUTOR = 1, _("tutor")
    MANAGER = 2, _("manager")


class LogBookAction(models.IntegerChoices):
    """Events of a log book entry, kept in ActivityUserLogBookHistory."""

    CREATED = 1, _("created")
    EDITED = 2, _("edited")
    VALIDATED = 3, _("validated")
    VALIDATION_CANCELLED = 4, _("validation cancelled")
    DELETED = 5, _("deleted")
    SUBMITTED = 6, _("submitted for review")
    WITHDRAWN = 7, _("review request withdrawn")
    RETURNED = 8, _("returned to the tutor")
    TAKEN = 9, _("taken in charge")


class Enrollment(ActivableModel, TimeStampedModel, UserStampedModel):
    """Enrollment of a user (student) in an apprenticeship."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="enrollments",
        verbose_name=_("user"),
    )
    apprenticeship = models.ForeignKey(
        Apprenticeship,
        on_delete=models.PROTECT,
        related_name="enrollments",
        verbose_name=_("apprenticeship"),
    )
    completed_notified_at = models.DateTimeField(
        _("completion notified at"), null=True, blank=True, editable=False,
        help_text=_("When the student was told the apprenticeship requirements are met (sent only once)."),
    )

    class Meta:
        verbose_name = _("enrollment")
        verbose_name_plural = _("enrollments")
        ordering = ["apprenticeship", "user__last_name", "user__first_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "apprenticeship"],
                name="booking_enrollment_user_apprenticeship_unique",
            ),
        ]

    def __str__(self):
        return f"{self.user} - {self.apprenticeship}"


class ActivityAvailability(ActivableModel, TimeStampedModel, UserStampedModel):
    """Time slot of an activity in a department that users can book, up to max_users."""

    activity_department = models.ForeignKey(
        ActivityDepartment,
        on_delete=models.PROTECT,
        related_name="availabilities",
        verbose_name=_("activity department"),
    )
    date_start = models.DateTimeField(_("start"))
    date_end = models.DateTimeField(_("end"))
    max_users = models.PositiveIntegerField(_("maximum users"), default=5)
    description = models.TextField(
        _("description"),
        blank=True,
        help_text=_("Optional: the nature of the slot (e.g. seminar), shown wherever the slot appears and in the emails."),
    )

    class Meta:
        verbose_name = _("activity availability")
        verbose_name_plural = _("activity availabilities")
        ordering = ["date_start"]
        constraints = [
            models.CheckConstraint(
                condition=Q(date_end__gt=F("date_start")),
                name="booking_activityavailability_dates_order",
                violation_error_message=_("The end must be after the start."),
            ),
        ]

    def __str__(self):
        return f"{self.activity_department} ({self.date_start:%Y-%m-%d %H:%M})"

    def ends_after_apprenticeship(self):
        """
        Checks if the slot ends after the end date of its apprenticeship.

        Returns:
            True if the local end date is after Apprenticeship.date_end.
        """
        apprenticeship = self.activity_department.activity.apprenticeship
        return timezone.localtime(self.date_end).date() > apprenticeship.date_end

    def starts_before_apprenticeship(self):
        """
        Checks if the slot starts before the start date of its apprenticeship.

        Returns:
            True if the local start date is before Apprenticeship.date_start.
        """
        apprenticeship = self.activity_department.activity.apprenticeship
        return timezone.localtime(self.date_start).date() < apprenticeship.date_start

    def clean(self):
        """
        Checks that the slot is within the apprenticeship period and, when
        an existing slot is moved, that no booked user gets two
        overlapping bookings.

        Raises:
            ValidationError: If the slot starts before the apprenticeship
                start date, ends after its end date, or the new times
                overlap other bookings of its users.
        """
        super().clean()
        if not self.activity_department_id:
            return
        if self.date_start and self.starts_before_apprenticeship():
            apprenticeship = self.activity_department.activity.apprenticeship
            raise ValidationError({
                "date_start": _("The slot starts before the start of the apprenticeship (%(date)s).")
                % {"date": formats.date_format(apprenticeship.date_start, "SHORT_DATE_FORMAT")}
            })
        if self.date_end and self.ends_after_apprenticeship():
            apprenticeship = self.activity_department.activity.apprenticeship
            raise ValidationError({
                "date_end": _("The slot ends after the end of the apprenticeship (%(date)s).")
                % {"date": formats.date_format(apprenticeship.date_end, "SHORT_DATE_FORMAT")}
            })
        conflicts = self.overlap_conflicts()
        if conflicts:
            raise ValidationError(
                _("With these times some booked students would have overlapping slots: %(conflicts)s. "
                  "Move the other slots or ask the students to cancel one of the bookings first.")
                % {"conflicts": "; ".join(conflicts)}
            )

    def overlap_conflicts(self):
        """
        Lists the conflicts the current (unsaved) times would create with
        other bookings of the users booked on this slot.

        Returns:
            A list of strings "user: other slot", empty for a new slot or
            when nothing overlaps.
        """
        if not (self.pk and self.date_start and self.date_end):
            return []
        conflicts = []
        bookings = self.bookings.filter(status__in=OVERLAP_STATUSES).select_related("enrollment__user")
        for booking in bookings:
            others = overlapping_bookings(
                booking.enrollment.user_id, self.date_start, self.date_end, exclude_availability_id=self.pk
            ).select_related("availability__activity_department")
            for other in others:
                conflicts.append(f"{booking.enrollment.user}: {other.availability}")
        return conflicts

    @property
    def activity(self):
        """The ApprenticeshipActivity of the availability."""
        return self.activity_department.activity

    def cancellation_deadline(self):
        """
        Returns the last moment a booking of this availability can be cancelled.

        Returns:
            date_start minus the cancellation_hours of the apprenticeship.
        """
        hours = self.activity.apprenticeship.cancellation_hours
        return self.date_start - datetime.timedelta(hours=hours)

    def booked_count(self):
        """
        Counts the bookings that take a seat.

        Returns:
            The number of bookings whose current status is in SEAT_STATUSES.
        """
        return self.bookings.filter(status__in=SEAT_STATUSES).count()

    def free_seats(self):
        """
        Returns the number of seats still free (never negative).

        Returns:
            max_users minus the bookings that take a seat.
        """
        return max(self.max_users - self.booked_count(), 0)

    def is_available(self):
        """
        Checks if the availability can accept a new booking.

        Returns:
            True if it is active and has at least one free seat.
        """
        return self.is_active and self.free_seats() > 0


class ActivityUserBooking(TimeStampedModel, UserStampedModel):
    """
    Booking of an availability by an enrolled user.

    `status` is a copy of the latest entry of the status history,
    kept in sync by ActivityUserBookingStatus.save().
    """

    enrollment = models.ForeignKey(
        Enrollment,
        on_delete=models.PROTECT,
        related_name="bookings",
        verbose_name=_("enrollment"),
    )
    availability = models.ForeignKey(
        ActivityAvailability,
        on_delete=models.PROTECT,
        related_name="bookings",
        verbose_name=_("availability"),
    )
    status = models.IntegerField(
        _("current status"), choices=BookingStatus, null=True, blank=True, editable=False
    )
    reminder_sent_at = models.DateTimeField(
        _("reminder sent at"), null=True, blank=True, editable=False,
        help_text=_("When the reminder email before the slot was sent (sent only once)."),
    )

    class Meta:
        verbose_name = _("booking")
        verbose_name_plural = _("bookings")
        ordering = ["availability__date_start", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["enrollment", "availability"],
                name="booking_activityuserbooking_enrollment_availability_unique",
            ),
        ]

    def __str__(self):
        return f"{self.enrollment.user} - {self.availability}"

    def latest_status_entry(self):
        """
        Returns the most recent entry of the status history.

        Returns:
            The latest ActivityUserBookingStatus, or None if there is none.
        """
        return self.status_history.order_by("-created_at", "-pk").first()

    def sync_status(self):
        """
        Copies the latest status of the history into `status`.

        Returns:
            None.
        """
        latest = self.latest_status_entry()
        self.status = latest.status if latest else None
        type(self).objects.filter(pk=self.pk).update(status=self.status)

    def clean(self):
        """
        Checks that the availability belongs to the apprenticeship
        of the enrollment.

        Raises:
            ValidationError: If the apprenticeships do not match.
        """
        super().clean()
        if not (self.enrollment_id and self.availability_id):
            return
        if self.enrollment.apprenticeship_id != self.availability.activity.apprenticeship_id:
            raise ValidationError(
                {"availability": _("This availability does not belong to the apprenticeship of the enrollment.")}
            )


class ActivityUserBookingStatus(TimeStampedModel, UserStampedModel):
    """
    Status history of a booking. The most recent entry is the current
    status, copied in ActivityUserBooking.status on every save.
    """

    booking = models.ForeignKey(
        ActivityUserBooking,
        on_delete=models.PROTECT,
        related_name="status_history",
        verbose_name=_("booking"),
    )
    status = models.IntegerField(_("status"), choices=BookingStatus)
    notes = models.TextField(_("notes"), default="", blank=True)

    class Meta:
        verbose_name = _("booking status")
        verbose_name_plural = _("booking statuses")
        ordering = ["booking", "created_at", "pk"]

    def __str__(self):
        return f"{self.booking} - {self.get_status_display()}"

    def save(self, *args, **kwargs):
        """Saves the entry and updates the current status of the booking."""
        with transaction.atomic():
            super().save(*args, **kwargs)
            self.booking.sync_status()


class ActivityUserLogBook(TimeStampedModel, UserStampedModel):
    """
    Activity done by the user in a booking, written by a tutor or by the
    manager of the activity department.

    Entries written by a tutor start as DRAFT and are SUBMITTED for review;
    the manager takes them in charge (TAKEN: locked for the tutor), then
    VALIDATES them or returns them to DRAFT with a note. Entries
    written by the manager are validated when created. Entries are never
    removed from the database: deletion sets deleted_by/deleted_at.
    Every change is recorded in ActivityUserLogBookHistory.

    A tutor can write the same text for several students of a slot: one
    entry per student is created, all with the same `group`. The entries
    stay independent (each one can be changed, returned or validated on
    its own); the group lets the manager review them together.
    """

    booking = models.ForeignKey(
        ActivityUserBooking,
        on_delete=models.PROTECT,
        related_name="log_entries",
        verbose_name=_("booking"),
    )
    log = models.TextField(_("log"), help_text=_("Text with minimal formatting (sanitized HTML)."))
    status = models.IntegerField(_("status"), choices=LogBookStatus, default=LogBookStatus.DRAFT, editable=False)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        editable=False,
        related_name="submitted_log_entries",
        verbose_name=_("submitted by"),
    )
    submitted_at = models.DateTimeField(_("submitted at"), null=True, blank=True, editable=False)
    taken_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        editable=False,
        related_name="taken_log_entries",
        verbose_name=_("taken in charge by"),
    )
    taken_at = models.DateTimeField(_("taken in charge at"), null=True, blank=True, editable=False)
    validated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        editable=False,
        related_name="validated_log_entries",
        verbose_name=_("validated by"),
    )
    validated_at = models.DateTimeField(_("validated at"), null=True, blank=True, editable=False)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        editable=False,
        related_name="deleted_log_entries",
        verbose_name=_("deleted by"),
    )
    deleted_at = models.DateTimeField(_("deleted at"), null=True, blank=True, editable=False)
    group = models.UUIDField(
        _("group"), null=True, blank=True, editable=False, db_index=True,
        help_text=_("Entries written once for several students of the same slot share the same group."),
    )

    class Meta:
        verbose_name = _("log book entry")
        verbose_name_plural = _("log book entries")
        ordering = ["booking", "created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(validated_by__isnull=True, validated_at__isnull=True)
                    | Q(validated_by__isnull=False, validated_at__isnull=False)
                ),
                name="booking_activityuserlogbook_validation_complete",
            ),
            models.CheckConstraint(
                condition=(
                    Q(deleted_by__isnull=True, deleted_at__isnull=True)
                    | Q(deleted_by__isnull=False, deleted_at__isnull=False)
                ),
                name="booking_activityuserlogbook_deletion_complete",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=LogBookStatus.VALIDATED, validated_at__isnull=False)
                    | (~Q(status=LogBookStatus.VALIDATED) & Q(validated_at__isnull=True))
                ),
                name="booking_activityuserlogbook_status_validation",
            ),
        ]

    def __str__(self):
        return f"{self.booking} - {self.created_at:%Y-%m-%d %H:%M}"

    @property
    def is_validated(self):
        """True if the entry has been validated by the manager."""
        return self.status == LogBookStatus.VALIDATED

    @property
    def is_deleted(self):
        """True if the entry has been deleted."""
        return self.deleted_at is not None


class ActivityUserLogBookHistory(TimeStampedModel, UserStampedModel):
    """
    Append-only history of a log book entry: one row per event, with the
    text of the entry at that moment. created_by is who did the action.
    """

    entry = models.ForeignKey(
        ActivityUserLogBook,
        on_delete=models.PROTECT,
        related_name="history",
        verbose_name=_("log book entry"),
    )
    action = models.IntegerField(_("action"), choices=LogBookAction)
    actor_role = models.IntegerField(
        _("role"),
        choices=ActorRole,
        null=True,
        blank=True,
        help_text=_("Role of the user who did the action (manager or tutor of the activity department)."),
    )
    log = models.TextField(_("log"))
    notes = models.TextField(_("notes"), default="", blank=True, help_text=_("E.g. why the entry was returned."))

    class Meta:
        verbose_name = _("log book history")
        verbose_name_plural = _("log book history")
        ordering = ["entry", "created_at", "pk"]

    def __str__(self):
        return f"{self.entry} - {self.get_action_display()}"


class RosterSummarySchedule(ActivableModel, TimeStampedModel, UserStampedModel):
    """
    Scheduled email to tutors and managers with the students booked in
    their departments over a period, to plan the activities.

    Periods follow one another: the first starts on first_period_start and
    each lasts period_days (e.g. first period on a Monday and 7 days = one
    email per calendar week). The email of a period is sent days_before
    days before its start, by the daily command send_daily_notifications.
    """

    name = models.CharField(_("name"), max_length=255, help_text=_("E.g. Weekly plan."))
    first_period_start = models.DateField(
        _("start of the first period"),
        help_text=_("The next periods follow one another. For weekly periods choose a Monday."),
    )
    period_days = models.PositiveIntegerField(
        _("days in the period"), default=7, help_text=_("E.g. 7 for one week.")
    )
    days_before = models.PositiveIntegerField(
        _("days before the start"), default=2,
        help_text=_("How many days before the start of each period the email is sent (0 = on the first day)."),
    )
    last_period_start = models.DateField(
        _("last period sent"), null=True, blank=True, editable=False,
        help_text=_("Start of the last period whose email was sent (sent only once)."),
    )
    bcc = models.TextField(
        _("blind copy (BCC)"), blank=True,
        help_text=_(
            "Optional email addresses, separated by commas or new lines, that receive a hidden copy "
            "of every email of this summary (one copy per recipient), e.g. to check the sending in the first periods."
        ),
    )

    class Meta:
        verbose_name = _("booked students summary")
        verbose_name_plural = _("booked students summaries")
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=Q(period_days__gte=1),
                name="booking_rostersummaryschedule_period_days_min",
                violation_error_message=_("The period must last at least one day."),
            ),
        ]

    def __str__(self):
        return self.name

    def bcc_addresses(self):
        """
        Returns the addresses of the blind copy.

        Returns:
            The list of the addresses in bcc, without empty items and
            duplicates, in their order.
        """
        addresses = (item.strip() for item in self.bcc.replace(",", "\n").splitlines())
        return list(dict.fromkeys(address for address in addresses if address))

    def clean(self):
        """
        Checks the addresses of the blind copy.

        Raises:
            ValidationError: If an address is not a valid email address.
        """
        super().clean()
        invalid = []
        for address in self.bcc_addresses():
            try:
                validate_email(address)
            except ValidationError:
                invalid.append(address)
        if invalid:
            raise ValidationError({
                "bcc": _("Not valid email addresses: %(addresses)s") % {"addresses": ", ".join(invalid)}
            })

    def period_to_send(self, today):
        """
        Returns the period whose email is due on a day, if any.

        Args:
            today: The local date of the sending.

        Returns:
            A (start, end) pair of dates, end excluded, or None if no
            period starts days_before days after today.
        """
        start = today + datetime.timedelta(days=self.days_before)
        offset = (start - self.first_period_start).days
        if offset < 0 or offset % self.period_days:
            return None
        return start, start + datetime.timedelta(days=self.period_days)
