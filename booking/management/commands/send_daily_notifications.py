"""
Daily notification emails, to run once a day with cron (e.g. at 18:00):

    python manage.py send_daily_notifications

- reminders to the students booked (confirmed) on a slot of tomorrow; each
  booking gets one reminder only, even if the command runs more than once;
- a summary for tutors and managers with pending diaries: certified
  attendances of ended slots without a diary entry, and (managers) entries
  waiting for their review;
- the scheduled summaries of the booked students (RosterSummarySchedule)
  due today, to tutors and managers, once per period.
"""
import datetime
import logging

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone, translation

from apprenticeship.models import ActivityDepartment, Tutor
from booking import notifications, visibility
from core.dates import local_day_range
from core.log_format import describe_user
from booking.manager_views import managed_activity_departments
from booking.tutor_views import tutor_activity_departments
from booking.models import (
    ActivityUserBooking,
    ActivityUserLogBook,
    BookingStatus,
    LogBookStatus,
    RosterSummarySchedule,
)
from accounts.models import User

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Sends the daily emails: reminders of tomorrow's slots, the diary summary and the scheduled "
        "summaries of the booked students for tutors and managers."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Show what would be sent, without sending or saving anything."
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        with translation.override(settings.LANGUAGE_CODE):
            reminders = self.send_reminders(dry_run)
            digests = self.send_digests(dry_run)
            rosters = self.send_roster_summaries(dry_run)
        prefix = "[dry run] " if dry_run else ""
        self.stdout.write(
            f"{prefix}Reminders: {reminders}. Diary summaries: {digests}. Booked students summaries: {rosters}."
        )
        logger.info("Daily notifications%s: %s reminders, %s diary summaries, %s booked students summaries",
                    " (dry run)" if dry_run else "", reminders, digests, rosters)

    def send_reminders(self, dry_run):
        """Reminds the confirmed bookings of tomorrow's slots, once per booking."""
        start, end = local_day_range(notifications.tomorrow(), notifications.tomorrow())
        bookings = (
            ActivityUserBooking.objects
            .filter(
                visibility.availability_q("availability__"),
                visibility.enrollment_q("enrollment__"),
                status=BookingStatus.CONFIRMED,
                reminder_sent_at__isnull=True,
                availability__date_start__gte=start,
                availability__date_start__lt=end,
            )
            .select_related(
                "enrollment__user",
                "availability__activity_department__activity__apprenticeship",
                "availability__activity_department__activity__sector",
                "availability__activity_department__department__site__organization",
                "availability__activity_department__manager",
            )
        )
        count = 0
        for booking in bookings:
            count += 1
            if dry_run:
                self.stdout.write(f"Reminder to {describe_user(booking.enrollment.user)} for ActivityUserBooking#{booking.pk}")
                continue
            notifications.reminder(booking)
            booking.reminder_sent_at = timezone.now()
            booking.save(update_fields=["reminder_sent_at"])
        return count

    def send_digests(self, dry_run):
        """Sends the diary summary to tutors and managers with something pending."""
        now = timezone.now()
        has_entry = ActivityUserLogBook.objects.filter(booking=OuterRef("pk"), deleted_at__isnull=True)
        users = User.objects.filter(
            Q(pk__in=ActivityDepartment.objects.filter(visibility.activity_department_q()).values("manager"))
            | Q(tutor_assignments__in=Tutor.objects.filter(visibility.tutor_q()))
        ).distinct()
        count = 0
        for user in users:
            departments = tutor_activity_departments(user)
            to_write = (
                ActivityUserBooking.objects
                .filter(
                    visibility.availability_q("availability__"),
                    visibility.enrollment_q("enrollment__"),
                    availability__activity_department__in=departments,
                    status=BookingStatus.CERTIFIED,
                    availability__date_end__lte=now,
                )
                .exclude(Exists(has_entry))
                .count()
            )
            waiting = ActivityUserLogBook.objects.filter(
                visibility.availability_q("booking__availability__"),
                visibility.enrollment_q("booking__enrollment__"),
                booking__availability__activity_department__in=managed_activity_departments(user),
                deleted_at__isnull=True,
                status__in=[LogBookStatus.SUBMITTED, LogBookStatus.TAKEN],
            ).count()
            if not (to_write or waiting):
                continue
            count += 1
            if dry_run:
                self.stdout.write(f"Diary summary to {describe_user(user)}: {to_write} to write, {waiting} to review")
                continue
            notifications.daily_digest(user, to_write, waiting)
        return count

    def send_roster_summaries(self, dry_run):
        """
        Sends the summaries of the booked students whose period is due today:
        to each manager and active tutor of the active departments, the
        confirmed bookings of the period (users with none get no email).
        Each period is sent once, even if the command runs more than once.
        """
        today = timezone.localdate()
        count = 0
        for schedule in RosterSummarySchedule.objects.filter(is_active=True):
            period = schedule.period_to_send(today)
            if period is None or schedule.last_period_start == period[0]:
                continue
            start, end = period
            count += self.send_roster_period(schedule, start, end, dry_run)
            if not dry_run:
                schedule.last_period_start = start
                schedule.save(update_fields=["last_period_start", "updated_at"])
        return count

    def send_roster_period(self, schedule, start, end, dry_run):
        """Sends the summaries of one period; returns the number of emails."""
        def aware(day):
            return timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))

        bookings = (
            ActivityUserBooking.objects
            .filter(
                visibility.availability_q("availability__"),
                visibility.enrollment_q("enrollment__"),
                status=BookingStatus.CONFIRMED,
                availability__date_start__gte=aware(start),
                availability__date_start__lt=aware(end),
            )
            .select_related(
                "enrollment__user",
                "availability__activity_department__activity__sector",
                "availability__activity_department__department__site__organization",
            )
            .order_by("availability__date_start", "enrollment__user__last_name", "enrollment__user__first_name")
        )
        # Students of each slot, and the slots of each department.
        slots = {}
        for booking in bookings:
            slots.setdefault(booking.availability, []).append(str(booking.enrollment.user))
        by_department = {}
        for availability, students in slots.items():
            by_department.setdefault(availability.activity_department_id, []).append((availability, students))
        # Recipients: managers and active tutors of the departments.
        by_user = {}
        departments = ActivityDepartment.objects.filter(pk__in=by_department).select_related("manager")
        for department in departments.prefetch_related("tutors__user"):
            users = [department.manager] + [t.user for t in department.tutors.all() if t.is_active]
            for user in users:
                if user is not None:
                    # A set: a manager can also be a tutor of the department.
                    by_user.setdefault(user, set()).add(department.pk)
        for user, department_ids in by_user.items():
            user_slots = sorted(
                (item for pk in department_ids for item in by_department[pk]), key=lambda item: item[0].date_start
            )
            if dry_run:
                bcc = schedule.bcc_addresses()
                self.stdout.write(
                    f"Booked students summary '{schedule}' to {describe_user(user)}: {len(user_slots)} slots"
                    + (f" (blind copy to {', '.join(bcc)})" if bcc else "")
                )
                continue
            notifications.roster_summary(user, schedule, start, end, user_slots)
        return len(by_user)
