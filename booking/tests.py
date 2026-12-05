import datetime
from io import StringIO
from decimal import Decimal

from django.contrib.admin.sites import AdminSite
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.core import mail
from django.core.management import call_command
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from accounts.models import User
from apprenticeship.models import (
    ActivityDepartment,
    Apprenticeship,
    ApprenticeshipActivity,
    ScientificDisciplinarSector,
    Tutor,
)
from structures.models import Department, Organization, OrganizationType, Site

from . import services
from .admin import ActivityAvailabilityAdmin
from .models import (
    ActivityAvailability,
    ActivityUserBooking,
    ActivityUserBookingStatus,
    ActivityUserLogBook,
    BookingStatus,
    Enrollment,
    ActorRole,
    LogBookAction,
    LogBookStatus,
    RosterSummarySchedule,
)
from .services import BookingError


def create_apprenticeship(name, **kwargs):
    """Creates an Apprenticeship in progress today, with valid default values."""
    today = timezone.localdate()
    values = {
        "name": name,
        "semester": Apprenticeship.Semester.FIRST,
        "date_start": today - datetime.timedelta(days=30),
        "date_end": today + datetime.timedelta(days=60),
    }
    values.update(kwargs)
    return Apprenticeship.objects.create(**values)


# Messages are checked in English, the language of the source strings.
@override_settings(LANGUAGE_CODE="en-us")
class BookingTestCase(TestCase):
    """
    Common data: an apprenticeship with one activity in one department
    (with its manager) and a future availability.
    """

    @classmethod
    def setUpTestData(cls):
        cls.sector = ScientificDisciplinarSector.objects.create(code="MED/45")
        cls.apprenticeship = create_apprenticeship("First", min_ects=Decimal("2"))
        cls.activity = ApprenticeshipActivity.objects.create(
            apprenticeship=cls.apprenticeship, sector=cls.sector, ects=Decimal("2"), min_entries=2
        )
        org_type = OrganizationType.objects.create(name="Hospital")
        organization = Organization.objects.create(name="AO Cosenza", organization_type=org_type)
        cls.site = Site.objects.create(organization=organization, name="Main", address="Via X", city="Cosenza")
        cls.department = Department.objects.create(site=cls.site, name="Cardiologia")
        cls.manager = User.objects.create_user(username="manager")
        cls.activity_department = ActivityDepartment.objects.create(
            activity=cls.activity, department=cls.department, manager=cls.manager
        )
        cls.availability = cls.create_availability(days=1, max_users=2)
        cls.operator = User.objects.create_user(username="operator")

    @classmethod
    def create_availability(cls, days, max_users=2, activity_department=None):
        """Creates an availability starting `days` from now (negative = past)."""
        start = timezone.now() + datetime.timedelta(days=days)
        return ActivityAvailability.objects.create(
            activity_department=activity_department or cls.activity_department,
            date_start=start,
            date_end=start + datetime.timedelta(hours=4),
            max_users=max_users,
        )

    def enroll(self, username, apprenticeship=None):
        """Creates a user enrolled in the given (or default) apprenticeship."""
        user = User.objects.create_user(username=username)
        return Enrollment.objects.create(user=user, apprenticeship=apprenticeship or self.apprenticeship)

    def book(self, enrollment, availability):
        """Books an availability as the enrolled user (the only one allowed)."""
        return services.book(enrollment, availability, enrollment.user)

    def cancel(self, booking):
        """Cancels a booking as its user (the only one allowed)."""
        return services.cancel(booking, booking.enrollment.user)

    def book_with_history(self, username, *statuses, availability=None):
        """Creates a booking with the given status history, bypassing the services."""
        booking = ActivityUserBooking.objects.create(
            enrollment=self.enroll(username), availability=availability or self.availability
        )
        for status in statuses:
            ActivityUserBookingStatus.objects.create(booking=booking, status=status)
        return booking

    def make_ended(self, availability):
        """Moves an availability to the past, ended one hour ago."""
        end = timezone.now() - datetime.timedelta(hours=1)
        ActivityAvailability.objects.filter(pk=availability.pk).update(
            date_start=end - datetime.timedelta(hours=4), date_end=end
        )
        availability.refresh_from_db()

    def make_started(self, availability):
        """Moves an availability to the past, so it can be certified."""
        start = timezone.now() - datetime.timedelta(hours=1)
        ActivityAvailability.objects.filter(pk=availability.pk).update(
            date_start=start, date_end=start + datetime.timedelta(hours=4)
        )


class BookingModelTests(BookingTestCase):
    def test_status_is_the_latest_history_entry(self):
        booking = self.book_with_history("user", BookingStatus.CONFIRMED, BookingStatus.ABSENT)
        booking.refresh_from_db()
        self.assertEqual(booking.status, BookingStatus.ABSENT)

    def test_only_latest_seat_statuses_take_a_seat(self):
        self.book_with_history("confirmed", BookingStatus.CONFIRMED)
        self.book_with_history("queued", BookingStatus.QUEUED)
        self.book_with_history("deleted", BookingStatus.CONFIRMED, BookingStatus.DELETED)
        self.book_with_history("no_status")
        self.assertEqual(self.availability.booked_count(), 1)
        self.assertEqual(self.availability.free_seats(), 1)
        self.assertTrue(self.availability.is_available())

    def test_full_availability(self):
        self.book_with_history("a", BookingStatus.CONFIRMED)
        self.book_with_history("b", BookingStatus.CONFIRMED, BookingStatus.CERTIFIED)
        self.assertEqual(self.availability.free_seats(), 0)
        self.assertFalse(self.availability.is_available())

    def test_end_before_start_is_rejected(self):
        with self.assertRaises(IntegrityError):
            ActivityAvailability.objects.create(
                activity_department=self.activity_department,
                date_start=self.availability.date_end,
                date_end=self.availability.date_start,
            )

    def test_user_enrolled_once(self):
        enrollment = self.enroll("user")
        with self.assertRaises(IntegrityError):
            Enrollment.objects.create(user=enrollment.user, apprenticeship=self.apprenticeship)

    def test_booking_of_another_apprenticeship_is_invalid(self):
        enrollment = self.enroll("other", apprenticeship=create_apprenticeship("Second"))
        booking = ActivityUserBooking(enrollment=enrollment, availability=self.availability)
        with self.assertRaises(ValidationError):
            booking.full_clean()

    def test_admin_stamps_user(self):
        admin_user = User.objects.create_superuser(username="admin", password="x")
        request = RequestFactory().post("/")
        request.user = admin_user
        model_admin = ActivityAvailabilityAdmin(ActivityAvailability, AdminSite())
        availability = ActivityAvailability(
            activity_department=self.activity_department,
            date_start=self.availability.date_start,
            date_end=self.availability.date_end,
        )
        model_admin.save_model(request, availability, form=None, change=False)
        self.assertEqual(availability.created_by, admin_user)
        self.assertEqual(availability.updated_by, admin_user)
        self.assertIn("created_by", model_admin.get_readonly_fields(request))


class ServiceTestCase(BookingTestCase):
    """Adds a tutor, and the same activity in a second department with its own manager and tutor."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.tutor_user = User.objects.create_user(username="tutor")
        Tutor.objects.create(user=cls.tutor_user, activity_department=cls.activity_department)
        # Same activity in a second department, with its own manager and tutor.
        cls.other_department = Department.objects.create(site=cls.site, name="Pediatria")
        cls.other_tutor = User.objects.create_user(username="other_tutor")
        cls.other_activity_department = ActivityDepartment.objects.create(
            activity=cls.activity, department=cls.other_department, manager=User.objects.create_user("other_manager")
        )
        Tutor.objects.create(user=cls.other_tutor, activity_department=cls.other_activity_department)


class BookingServiceTests(ServiceTestCase):

    def test_book_confirms_then_queues(self):
        first = self.book(self.enroll("a"), self.availability)
        second = self.book(self.enroll("b"), self.availability)
        third = self.book(self.enroll("c"), self.availability)
        self.assertEqual(first.status, BookingStatus.CONFIRMED)
        self.assertEqual(second.status, BookingStatus.CONFIRMED)
        self.assertEqual(third.status, BookingStatus.QUEUED)
        self.assertEqual(first.created_by, first.enrollment.user)
        self.assertEqual(first.status_history.get().created_by, first.enrollment.user)

    def test_book_twice_is_rejected(self):
        enrollment = self.enroll("a")
        self.book(enrollment, self.availability)
        with self.assertRaises(BookingError):
            self.book(enrollment, self.availability)

    def test_book_after_cancel_reuses_the_booking(self):
        enrollment = self.enroll("a")
        booking = self.book(enrollment, self.availability)
        self.cancel(booking)
        again = self.book(enrollment, self.availability)
        self.assertEqual(again.pk, booking.pk)
        self.assertEqual(again.status, BookingStatus.CONFIRMED)
        self.assertEqual(
            list(again.status_history.values_list("status", flat=True)),
            [BookingStatus.CONFIRMED, BookingStatus.DELETED, BookingStatus.CONFIRMED],
        )

    def test_book_rejects_started_inactive_or_other_apprenticeship(self):
        with self.assertRaises(BookingError):
            self.book(self.enroll("past"), self.create_availability(days=-1))
        inactive = self.create_availability(days=1)
        inactive.is_active = False
        inactive.save()
        with self.assertRaises(BookingError):
            self.book(self.enroll("inactive"), inactive)
        other = self.enroll("other", apprenticeship=create_apprenticeship("Second"))
        with self.assertRaises(BookingError):
            self.book(other, self.availability)

    def test_cancel_does_not_change_other_bookings(self):
        first = self.book(self.enroll("a"), self.availability)
        self.book(self.enroll("b"), self.availability)
        queued = self.book(self.enroll("c"), self.availability)
        self.cancel(first)
        queued.refresh_from_db()
        self.assertEqual(queued.status, BookingStatus.QUEUED)
        self.assertEqual(self.availability.free_seats(), 1)

    def test_certify_requires_tutor_and_started_availability(self):
        booking = self.book(self.enroll("a"), self.availability)
        with self.assertRaises(BookingError):
            services.certify(booking, self.tutor_user)
        self.make_started(self.availability)
        with self.assertRaises(PermissionDenied):
            services.certify(booking, self.operator)
        booking = services.certify(booking, self.tutor_user)
        self.assertEqual(booking.status, BookingStatus.CERTIFIED)
        with self.assertRaises(BookingError):
            self.cancel(booking)

    def test_mark_absent_then_justify(self):
        booking = self.book(self.enroll("a"), self.availability)
        self.make_started(self.availability)
        booking = services.mark_absent(booking, self.tutor_user)
        self.assertEqual(booking.status, BookingStatus.ABSENT)
        booking = services.mark_absent(booking, self.tutor_user, justified=True, notes="Sick")
        self.assertEqual(booking.status, BookingStatus.JUSTIFIED_ABSENT)
        with self.assertRaises(BookingError):
            services.certify(booking, self.tutor_user)

    def test_enrollment_progress(self):
        enrollment = self.enroll("student")
        progress = services.enrollment_progress(enrollment)
        self.assertEqual(progress.earned_ects, Decimal("0"))
        self.assertFalse(progress.is_completed)

        for days in (1, 2):
            availability = self.create_availability(days=days)
            booking = self.book(enrollment, availability)
            self.make_started(availability)
            services.certify(booking, self.tutor_user)

        progress = services.enrollment_progress(enrollment)
        self.assertEqual(progress.activities[0].certified_entries, 2)
        self.assertTrue(progress.activities[0].is_completed)
        self.assertEqual(progress.earned_ects, Decimal("2"))
        self.assertTrue(progress.is_completed)

    def test_zero_min_ects_requires_all_activities(self):
        apprenticeship = create_apprenticeship("All activities", min_ects=Decimal("0"))
        activities = [
            ApprenticeshipActivity.objects.create(apprenticeship=apprenticeship, sector=self.sector, min_entries=1)
            for _ in range(2)
        ]
        activity_departments = [
            ActivityDepartment.objects.create(activity=activity, department=self.department, manager=self.manager)
            for activity in activities
        ]
        enrollment = self.enroll("student", apprenticeship=apprenticeship)
        self.assertFalse(services.enrollment_progress(enrollment).is_completed)

        for index, activity_department in enumerate(activity_departments):
            availability = self.create_availability(days=1, activity_department=activity_department)
            booking = self.book(enrollment, availability)
            self.make_started(availability)
            services.certify(booking, self.manager)
            progress = services.enrollment_progress(enrollment)
            # Completed only after the last activity, although ECTS > 0 earlier.
            self.assertEqual(progress.is_completed, index == len(activities) - 1)

    def test_cancel_until_deadline(self):
        Apprenticeship.objects.filter(pk=self.apprenticeship.pk).update(cancellation_hours=48)
        # Starts in 24 hours: the 48 hours deadline has passed.
        late = self.book(self.enroll("late"), self.availability)
        with self.assertRaisesMessage(BookingError, "deadline"):
            self.cancel(late)
        # Starts in 3 days: still before the deadline.
        early = self.book(self.enroll("early"), self.create_availability(days=3))
        self.assertEqual(self.cancel(early).status, BookingStatus.DELETED)

    def test_queued_booking_cancelled_until_the_start(self):
        Apprenticeship.objects.filter(pk=self.apprenticeship.pk).update(cancellation_hours=48)
        self.availability.refresh_from_db()
        self.book(self.enroll("a"), self.availability)
        self.book(self.enroll("b"), self.availability)
        queued = self.book(self.enroll("queued"), self.availability)
        self.assertEqual(queued.status, BookingStatus.QUEUED)
        # The 48 hours deadline has passed, but a queued booking takes no seat.
        self.assertEqual(services.booking_cancel_until(queued), self.availability.date_start)
        self.client.force_login(queued.enrollment.user)
        page = self.client.get(f"/studente/tirocinio/{self.apprenticeship.pk}/")
        self.assertContains(page, f'data-bs-target="#cancel-booking-{queued.pk}"')
        self.assertEqual(self.cancel(queued).status, BookingStatus.DELETED)
        # Not after the start.
        again = self.book(queued.enrollment, self.availability)
        self.make_started(self.availability)
        with self.assertRaisesMessage(BookingError, "deadline"):
            self.cancel(again)

    def test_manager_can_certify(self):
        booking = self.book(self.enroll("a"), self.availability)
        self.make_started(self.availability)
        self.assertEqual(services.certify(booking, self.manager).status, BookingStatus.CERTIFIED)

    def test_tutor_of_another_department_cannot_certify(self):
        booking = self.book(self.enroll("a"), self.availability)
        self.make_started(self.availability)
        with self.assertRaises(PermissionDenied):
            services.certify(booking, self.other_tutor)
        with self.assertRaises(PermissionDenied):
            services.mark_absent(booking, self.other_activity_department.manager)

    def test_activity_bound_to_the_first_booked_department(self):
        enrollment = self.enroll("student")
        booking = self.book(enrollment, self.availability)
        other_availability = self.create_availability(days=2, activity_department=self.other_activity_department)
        with self.assertRaisesMessage(BookingError, "another department"):
            self.book(enrollment, other_availability)
        # Same department: allowed.
        self.book(enrollment, self.create_availability(days=2))
        self.assertEqual(booking.status, BookingStatus.CONFIRMED)

    def test_department_free_again_after_cancelling_all_bookings(self):
        enrollment = self.enroll("student")
        booking = self.book(enrollment, self.availability)
        self.cancel(booking)
        other_availability = self.create_availability(days=2, activity_department=self.other_activity_department)
        self.assertEqual(
            self.book(enrollment, other_availability).status, BookingStatus.CONFIRMED
        )

    def test_inactive_activity_department_cannot_be_booked(self):
        ActivityDepartment.objects.filter(pk=self.activity_department.pk).update(is_active=False)
        with self.assertRaises(BookingError):
            self.book(self.enroll("a"), self.availability)


class LogBookServiceTests(ServiceTestCase):
    """
    Log book entries: written after the slot; draft → under review → taken in
    charge by the manager → validated (or returned); full history.
    """

    def setUp(self):
        # Log book entries can be written only for certified bookings, after the end of the slot.
        self.booking = self.book(self.enroll("student"), self.availability)
        self.make_started(self.availability)
        self.booking = services.certify(self.booking, self.tutor_user)
        self.make_ended(self.availability)

    def history(self, entry):
        """Returns the list of actions of an entry, oldest first."""
        return list(entry.history.order_by("created_at", "pk").values_list("action", flat=True))

    def submitted(self, text="Text"):
        """Returns a tutor entry submitted for review."""
        return services.submit_log_entry(services.add_log_entry(self.booking, self.tutor_user, text), self.tutor_user)

    def taken(self, text="Text"):
        """Returns a tutor entry taken in charge by the manager."""
        return services.take_log_entry(self.submitted(text), self.manager)

    def test_tutor_entry_is_a_draft(self):
        entry = services.add_log_entry(self.booking, self.tutor_user, "<p>Blood pressure</p>")
        self.assertEqual(entry.status, LogBookStatus.DRAFT)
        self.assertEqual(entry.created_by, self.tutor_user)
        with self.assertRaises(BookingError):
            services.take_log_entry(entry, self.manager)

    def test_manager_entry_is_validated(self):
        entry = services.add_log_entry(self.booking, self.manager, "Wound dressing")
        self.assertEqual(entry.status, LogBookStatus.VALIDATED)
        self.assertEqual(entry.validated_by, self.manager)
        self.assertEqual(self.history(entry), [LogBookAction.CREATED, LogBookAction.VALIDATED])

    def test_only_after_the_end_of_the_slot(self):
        self.make_started(self.availability)
        with self.assertRaisesMessage(BookingError, "after the end of the slot"):
            services.add_log_entry(self.booking, self.tutor_user, "Too early")

    def test_only_for_certified_bookings(self):
        availability = self.create_availability(days=1)
        booking = self.book(self.enroll("absent"), availability)
        self.make_started(availability)
        booking = services.mark_absent(booking, self.tutor_user)
        self.make_ended(availability)
        with self.assertRaisesMessage(BookingError, "certified"):
            services.add_log_entry(booking, self.manager, "Text")

    def test_only_manager_or_tutor_of_the_department(self):
        for user in (self.operator, self.other_tutor, User.objects.create_superuser("root", password="x")):
            with self.assertRaises(PermissionDenied):
                services.add_log_entry(self.booking, user, "Not allowed")

    def test_text_is_sanitized(self):
        entry = services.add_log_entry(
            self.booking,
            self.tutor_user,
            '<p onclick="x()">A <strong>b</strong> <a href="http://x">link</a>'
            '<span style="color:red">c</span><script>alert(1)</script></p><ul><li>d</li></ul><img src="x">',
        )
        self.assertEqual(entry.log, "<p>A <strong>b</strong> linkc</p><ul><li>d</li></ul>")
        with self.assertRaisesMessage(BookingError, "empty"):
            services.add_log_entry(self.booking, self.tutor_user, "<p> </p><script>x</script>")

    def test_full_workflow(self):
        entry = services.add_log_entry(self.booking, self.tutor_user, "Draft")
        entry = services.edit_log_entry(entry, self.tutor_user, "Final")
        entry = services.submit_log_entry(entry, self.tutor_user)
        self.assertEqual(entry.status, LogBookStatus.SUBMITTED)
        # Under review, not taken: the manager must take it in charge first.
        for action in (services.validate_log_entry, services.cancel_log_validation):
            with self.assertRaises(BookingError):
                action(entry, self.manager)
        with self.assertRaises(PermissionDenied):
            services.take_log_entry(entry, self.tutor_user)
        entry = services.take_log_entry(entry, self.manager)
        self.assertEqual((entry.status, entry.taken_by), (LogBookStatus.TAKEN, self.manager))
        with self.assertRaisesMessage(BookingError, "already taken"):
            services.take_log_entry(entry, self.manager)
        entry = services.validate_log_entry(entry, self.manager)
        self.assertTrue(entry.is_validated)
        self.assertEqual(
            self.history(entry),
            [LogBookAction.CREATED, LogBookAction.EDITED, LogBookAction.SUBMITTED, LogBookAction.TAKEN,
             LogBookAction.VALIDATED],
        )

    def test_taken_entry_is_locked_for_the_tutor(self):
        entry = self.taken()
        with self.assertRaisesMessage(BookingError, "cannot be withdrawn"):
            services.withdraw_log_entry(entry, self.tutor_user)
        with self.assertRaisesMessage(BookingError, "not allowed"):
            services.edit_log_entry(entry, self.tutor_user, "Changed")
        with self.assertRaisesMessage(BookingError, "only the manager"):
            services.delete_log_entry(entry, self.tutor_user)

    def test_withdraw_before_it_is_taken(self):
        entry = services.withdraw_log_entry(self.submitted("First"), self.tutor_user)
        self.assertEqual(entry.status, LogBookStatus.DRAFT)
        self.assertIsNone(entry.submitted_at)
        entry = services.submit_log_entry(services.edit_log_entry(entry, self.tutor_user, "Second"), self.tutor_user)
        self.assertEqual((entry.status, entry.log), (LogBookStatus.SUBMITTED, "<p>Second</p>"))

    def test_manager_corrects_and_validates(self):
        entry = services.edit_log_entry(self.taken("Typo"), self.manager, "Fixed")
        entry = services.validate_log_entry(entry, self.manager)
        self.assertEqual(entry.log, "<p>Fixed</p>")

    def test_manager_cannot_edit_without_taking_in_charge(self):
        with self.assertRaisesMessage(BookingError, "not allowed"):
            services.edit_log_entry(self.submitted(), self.manager, "Changed")

    def test_manager_returns_with_a_note(self):
        entry = self.taken()
        with self.assertRaisesMessage(BookingError, "why"):
            services.return_log_entry(entry, self.manager, "  ")
        with self.assertRaises(PermissionDenied):
            services.return_log_entry(entry, self.tutor_user, "No")
        entry = services.return_log_entry(entry, self.manager, "Add the procedures done")
        self.assertEqual(entry.status, LogBookStatus.DRAFT)
        self.assertIsNone(entry.taken_by)
        returned = entry.history.order_by("created_at", "pk").last()
        self.assertEqual((returned.action, returned.notes), (LogBookAction.RETURNED, "Add the procedures done"))
        # Back to draft: the tutor can change it.
        self.assertEqual(services.edit_log_entry(entry, self.tutor_user, "Better").log, "<p>Better</p>")

    def test_cancel_validation_goes_back_taken_in_charge(self):
        entry = services.validate_log_entry(self.taken(), self.manager)
        with self.assertRaises(PermissionDenied):
            services.cancel_log_validation(entry, self.tutor_user)
        entry = services.cancel_log_validation(entry, self.manager)
        self.assertEqual((entry.status, entry.taken_by), (LogBookStatus.TAKEN, self.manager))
        self.assertIsNone(entry.validated_at)
        # Still locked for the tutor.
        with self.assertRaises(BookingError):
            services.withdraw_log_entry(entry, self.tutor_user)

    def test_new_manager_takes_over(self):
        entry = self.taken()
        new_manager = User.objects.create_user("new_manager")
        ActivityDepartment.objects.filter(pk=self.activity_department.pk).update(manager=new_manager)
        # The new manager must take the entry over before acting on it.
        with self.assertRaisesMessage(BookingError, "in charge first"):
            services.validate_log_entry(entry, new_manager)
        entry = services.take_log_entry(entry, new_manager)
        self.assertEqual(entry.taken_by, new_manager)
        self.assertTrue(services.validate_log_entry(entry, new_manager).is_validated)

    def test_tutor_deletes_only_drafts_and_submitted(self):
        self.assertTrue(services.delete_log_entry(self.submitted("S"), self.tutor_user).is_deleted)
        validated = services.validate_log_entry(self.taken(), self.manager)
        with self.assertRaisesMessage(BookingError, "only by the manager"):
            services.delete_log_entry(validated, self.tutor_user)
        self.assertTrue(services.delete_log_entry(validated, self.manager).is_deleted)

    def test_deleted_entry_is_kept_and_frozen(self):
        entry = services.delete_log_entry(services.add_log_entry(self.booking, self.tutor_user, "Text"), self.tutor_user)
        self.assertTrue(self.booking.log_entries.filter(pk=entry.pk).exists())
        self.assertEqual(self.history(entry)[-1], LogBookAction.DELETED)
        for action in (
            lambda: services.edit_log_entry(entry, self.tutor_user, "New"),
            lambda: services.submit_log_entry(entry, self.tutor_user),
            lambda: services.delete_log_entry(entry, self.manager),
        ):
            with self.assertRaisesMessage(BookingError, "deleted"):
                action()


class QueueServiceTests(ServiceTestCase):
    """Only the student acts on their bookings; freed seats are offered to the queue by email."""

    def fill_and_queue(self):
        """Fills the 2 seats and queues 2 users (one without email)."""
        self.first = self.book(self.enroll("first"), self.availability)
        self.book(self.enroll("second"), self.availability)
        queued_user = self.enroll("queued")
        User.objects.filter(pk=queued_user.user_id).update(email="queued@example.org")
        queued_user.user.refresh_from_db()
        self.queued = self.book(queued_user, self.availability)
        self.queued_no_email = self.book(self.enroll("no_email"), self.availability)

    def test_only_the_student_can_book_and_cancel(self):
        enrollment = self.enroll("student")
        with self.assertRaises(PermissionDenied):
            services.book(enrollment, self.availability, self.operator)
        booking = self.book(enrollment, self.availability)
        with self.assertRaises(PermissionDenied):
            services.cancel(booking, self.operator)
        with self.assertRaises(PermissionDenied):
            services.cancel(booking, self.manager)

    def test_cancel_notifies_the_queue(self):
        self.fill_and_queue()
        with self.captureOnCommitCallbacks(execute=True):
            self.cancel(self.first)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["queued@example.org"])
        self.assertIn("first user who confirms", mail.outbox[0].body)
        # The queued bookings are not changed automatically.
        self.queued.refresh_from_db()
        self.assertEqual(self.queued.status, BookingStatus.QUEUED)

    def test_cancel_of_a_queued_booking_notifies_nobody(self):
        self.fill_and_queue()
        with self.captureOnCommitCallbacks(execute=True):
            self.cancel(self.queued_no_email)
        self.assertEqual(len(mail.outbox), 0)

    def test_first_confirming_takes_the_seat(self):
        self.fill_and_queue()
        with self.assertRaisesMessage(BookingError, "No seat"):
            services.confirm_from_queue(self.queued, self.queued.enrollment.user)
        self.cancel(self.first)
        with self.assertRaises(PermissionDenied):
            services.confirm_from_queue(self.queued, self.operator)
        confirmed = services.confirm_from_queue(self.queued, self.queued.enrollment.user)
        self.assertEqual(confirmed.status, BookingStatus.CONFIRMED)
        with self.assertRaisesMessage(BookingError, "No seat"):
            services.confirm_from_queue(self.queued_no_email, self.queued_no_email.enrollment.user)
        with self.assertRaisesMessage(BookingError, "Only queued"):
            services.confirm_from_queue(confirmed, confirmed.enrollment.user)



class StudentViewTests(ServiceTestCase):
    """Student dashboard and booking actions from the frontend."""

    def setUp(self):
        # The apprenticeship is in progress today.
        today = timezone.localdate()
        Apprenticeship.objects.filter(pk=self.apprenticeship.pk).update(
            date_start=today - datetime.timedelta(days=30), date_end=today + datetime.timedelta(days=60)
        )
        self.enrollment = self.enroll("student")
        User.objects.filter(pk=self.enrollment.user_id).update(email="student@example.org")
        self.client.force_login(self.enrollment.user)
        self.dashboard_url = f"/studente/tirocinio/{self.apprenticeship.pk}/"

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(self.dashboard_url)
        self.assertRedirects(response, f"/login/?next={self.dashboard_url}", fetch_redirect_response=False)

    def test_home_opens_the_current_apprenticeship(self):
        response = self.client.get("/", follow=True)
        self.assertEqual(response.redirect_chain[-1][0], self.dashboard_url)
        self.assertContains(response, 'id="main-content"')
        for section in ("summary", "activities", "bookings"):
            self.assertContains(response, f'id="{section}"')

    def test_user_without_enrollment(self):
        other = User.objects.create_user(username="nobody", email="nobody@example.org")
        self.client.force_login(other)
        response = self.client.get("/")
        self.assertTemplateUsed(response, "core/no_role.html")
        self.assertEqual(self.client.get(self.dashboard_url).status_code, 404)

    def test_book_from_the_dashboard(self):
        response = self.client.get(self.dashboard_url)
        self.assertContains(response, f"/studente/disponibilita/{self.availability.pk}/prenota/")
        response = self.client.post(f"/studente/disponibilita/{self.availability.pk}/prenota/")
        self.assertRedirects(response, f"{self.dashboard_url}#bookings", fetch_redirect_response=False)
        booking = self.enrollment.bookings.get()
        self.assertEqual(booking.status, BookingStatus.CONFIRMED)
        response = self.client.get(self.dashboard_url)
        # Booked: now in "My bookings", no longer among the available slots.
        self.assertContains(response, f"/studente/prenotazioni/{booking.pk}/annulla/")
        self.assertNotContains(response, f"/studente/disponibilita/{self.availability.pk}/prenota/")

    def test_booking_error_is_shown_as_message(self):
        self.book(self.enrollment, self.availability)
        other = self.create_availability(days=2, activity_department=self.other_activity_department)
        response = self.client.post(f"/studente/disponibilita/{other.pk}/prenota/", follow=True)
        self.assertContains(response, 'role="alert"')
        self.assertEqual(self.enrollment.bookings.count(), 1)

    def test_other_department_slots_hidden_once_chosen(self):
        other = self.create_availability(days=2, activity_department=self.other_activity_department)
        self.assertContains(self.client.get(self.dashboard_url), f"/studente/disponibilita/{other.pk}/prenota/")
        self.book(self.enrollment, self.availability)
        self.assertNotContains(self.client.get(self.dashboard_url), f"/studente/disponibilita/{other.pk}/prenota/")

    def test_cancel_and_confirm_only_own_bookings(self):
        booking = self.book(self.enrollment, self.availability)
        other_booking = self.book(self.enroll("other"), self.availability)
        self.assertEqual(self.client.post(f"/studente/prenotazioni/{other_booking.pk}/annulla/").status_code, 404)
        self.client.post(f"/studente/prenotazioni/{booking.pk}/annulla/")
        booking.refresh_from_db()
        self.assertEqual(booking.status, BookingStatus.DELETED)

    def test_confirm_from_queue(self):
        full = self.create_availability(days=3, max_users=1)
        first = self.book(self.enroll("first"), full)
        queued = self.book(self.enrollment, full)
        self.assertEqual(queued.status, BookingStatus.QUEUED)
        self.cancel(first)
        self.client.post(f"/studente/prenotazioni/{queued.pk}/conferma/")
        queued.refresh_from_db()
        self.assertEqual(queued.status, BookingStatus.CONFIRMED)

    def test_actions_accept_only_post(self):
        self.assertEqual(self.client.get(f"/studente/disponibilita/{self.availability.pk}/prenota/").status_code, 405)

    def test_logbook_shows_only_validated_entries(self):
        booking = self.book(self.enrollment, self.availability)
        self.make_started(self.availability)
        services.certify(booking, self.tutor_user)
        self.make_ended(self.availability)
        services.add_log_entry(booking, self.tutor_user, "Draft entry")
        submitted = services.add_log_entry(booking, self.tutor_user, "Submitted entry")
        services.submit_log_entry(submitted, self.tutor_user)
        taken = services.submit_log_entry(services.add_log_entry(booking, self.tutor_user, "Taken entry"), self.tutor_user)
        services.take_log_entry(taken, self.manager)
        services.add_log_entry(booking, self.manager, "<p>Validated <strong>entry</strong></p>")
        deleted = services.add_log_entry(booking, self.tutor_user, "Deleted entry")
        services.delete_log_entry(deleted, self.tutor_user)
        response = self.client.get(self.dashboard_url)
        self.assertContains(response, "Validated <strong>entry</strong>", html=False)
        for hidden in ("Draft entry", "Submitted entry", "Taken entry", "Deleted entry"):
            self.assertNotContains(response, hidden)

    @override_settings(LANGUAGE_CODE="it-it")
    def test_dashboard_in_italian(self):
        response = self.client.get(self.dashboard_url)
        self.assertContains(response, "Le mie prenotazioni")
        self.assertContains(response, "Turni disponibili")
        self.assertContains(response, "Vai al contenuto")



class WalkInServiceTests(ServiceTestCase):
    """A tutor adds as present a student without booking, only in place of an absent one."""

    def setUp(self):
        self.full = self.create_availability(days=1, max_users=1)
        self.booked = self.book(self.enroll("booked"), self.full)
        self.make_started(self.full)
        self.walk_in = self.enroll("walk_in")

    def test_only_in_place_of_an_absent_student(self):
        with self.assertRaisesMessage(BookingError, "in place of an absent"):
            services.add_walk_in(self.walk_in, self.full, self.tutor_user)
        services.mark_absent(self.booked, self.tutor_user)
        booking = services.add_walk_in(self.walk_in, self.full, self.tutor_user)
        self.assertEqual(booking.status, BookingStatus.CERTIFIED)
        self.assertEqual(booking.created_by, self.tutor_user)
        self.assertEqual(
            list(booking.status_history.values_list("status", flat=True)),
            [BookingStatus.CONFIRMED, BookingStatus.CERTIFIED],
        )

    def test_rules(self):
        services.mark_absent(self.booked, self.tutor_user)
        # Only tutors or the manager of the department.
        with self.assertRaises(PermissionDenied):
            services.add_walk_in(self.walk_in, self.full, self.other_tutor)
        # Not before the start of the slot.
        future = self.create_availability(days=2)
        with self.assertRaisesMessage(BookingError, "not started"):
            services.add_walk_in(self.walk_in, future, self.tutor_user)
        # Department rule.
        other = self.create_availability(days=3, activity_department=self.other_activity_department)
        self.book(self.walk_in, other)
        with self.assertRaisesMessage(BookingError, "another department"):
            services.add_walk_in(self.walk_in, self.full, self.tutor_user)
        # Already booked student.
        with self.assertRaisesMessage(BookingError, "already booked"):
            services.add_walk_in(self.booked.enrollment, self.full, self.tutor_user)


class TutorViewTests(ServiceTestCase):
    """Tutor day page, attendances, walk-in and diary editor."""

    def setUp(self):
        User.objects.filter(pk__in=[self.tutor_user.pk, self.manager.pk]).update(email="staff@example.org")
        self.client.force_login(self.tutor_user)
        self.make_started(self.availability)
        self.availability.refresh_from_db()
        self.day_url = f"/tutor/?data={timezone.localtime(self.availability.date_start).date():%Y-%m-%d}"
        self.first = self.book_started("first")
        self.second = self.book_started("second")

    def book_started(self, username):
        """Books the (already started) default slot, bypassing the start check."""
        booking = ActivityUserBooking.objects.create(enrollment=self.enroll(username), availability=self.availability)
        ActivityUserBookingStatus.objects.create(booking=booking, status=BookingStatus.CONFIRMED)
        booking.refresh_from_db()
        return booking

    def test_only_tutors_and_managers(self):
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get("/tutor/").status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get("/tutor/").status_code, 200)

    def test_home_sends_tutors_to_the_day_page(self):
        self.assertRedirects(self.client.get("/"), "/tutor/", fetch_redirect_response=False)

    def test_day_page_lists_the_slot_and_its_students(self):
        response = self.client.get(self.day_url)
        self.assertContains(response, f'id="slot-{self.availability.pk}"')
        self.assertContains(response, f'name="attendance-{self.first.pk}"')
        # Slots of other departments are not shown.
        other = self.create_availability(days=0, activity_department=self.other_activity_department)
        self.assertNotContains(self.client.get(self.day_url), f'id="slot-{other.pk}"')

    def test_save_attendances(self):
        response = self.client.post(
            f"/tutor/turni/{self.availability.pk}/presenze/",
            {f"attendance-{self.first.pk}": "present", f"attendance-{self.second.pk}": "justified"},
        )
        self.assertEqual(response.status_code, 302)
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual(self.first.status, BookingStatus.CERTIFIED)
        self.assertEqual(self.second.status, BookingStatus.JUSTIFIED_ABSENT)

    def test_other_department_tutor_cannot_save_attendances(self):
        self.client.force_login(self.other_tutor)
        response = self.client.post(
            f"/tutor/turni/{self.availability.pk}/presenze/", {f"attendance-{self.first.pk}": "present"}
        )
        self.assertEqual(response.status_code, 403)

    def test_walk_in_from_the_day_page(self):
        ActivityAvailability.objects.filter(pk=self.availability.pk).update(max_users=2)
        self.client.post(f"/tutor/turni/{self.availability.pk}/presenze/", {f"attendance-{self.first.pk}": "absent"})
        walk_in = self.enroll("walk_in")
        # No list of all the students: they are searched.
        self.assertNotContains(self.client.get(self.day_url), f'value="{walk_in.pk}"')
        response = self.client.get(self.day_url, {f"cerca-{self.availability.pk}": "walk"})
        self.assertContains(response, f'id="walk-in-{self.availability.pk}-{walk_in.pk}"')
        self.client.post(f"/tutor/turni/{self.availability.pk}/aggiungi/", {"enrollment": walk_in.pk})
        self.assertEqual(walk_in.bookings.get().status, BookingStatus.CERTIFIED)

    def test_diary_draft_submit_and_withdraw(self):
        booking = services.certify(self.first, self.tutor_user)
        diary_url = f"/tutor/prenotazioni/{booking.pk}/diario/"
        self.assertContains(self.client.get(diary_url), "after the end of the slot")
        self.make_ended(self.availability)
        self.assertContains(self.client.get(self.day_url), diary_url)

        response = self.client.post(diary_url, {"log": "<p>Took <strong>blood</strong> samples</p>", "action": "draft"})
        self.assertRedirects(response, diary_url, fetch_redirect_response=False)
        entry = booking.log_entries.get()
        self.assertEqual(entry.status, LogBookStatus.DRAFT)

        response = self.client.post(f"/tutor/prenotazioni/{booking.pk}/diario/{entry.pk}/modifica/", {"log": "Changed", "action": "submit"})
        entry.refresh_from_db()
        self.assertEqual((entry.status, entry.log), (LogBookStatus.SUBMITTED, "<p>Changed</p>"))

        self.client.post(f"/tutor/diario/{entry.pk}/ritira/")
        entry.refresh_from_db()
        self.assertEqual(entry.status, LogBookStatus.DRAFT)
        page = self.client.get(diary_url)
        self.assertContains(page, "data-log-editor")
        self.assertContains(page, "vendor/quill/quill.js")

    def test_diary_of_other_department_is_not_found(self):
        self.client.force_login(self.other_tutor)
        self.assertEqual(self.client.get(f"/tutor/prenotazioni/{self.first.pk}/diario/").status_code, 404)


class ApprenticeshipEndTests(ServiceTestCase):
    """No bookings after the end of the apprenticeship; slots must end within it."""

    def end_apprenticeship(self, days_from_today):
        """Moves the apprenticeship end date."""
        Apprenticeship.objects.filter(pk=self.apprenticeship.pk).update(
            date_end=timezone.localdate() + datetime.timedelta(days=days_from_today)
        )

    def test_no_booking_after_the_end_of_the_apprenticeship(self):
        self.end_apprenticeship(-1)
        with self.assertRaisesMessage(BookingError, "apprenticeship is over"):
            self.book(self.enroll("late"), self.availability)

    def test_no_booking_of_a_slot_ending_after_the_apprenticeship(self):
        beyond = self.create_availability(days=10)
        self.end_apprenticeship(5)
        with self.assertRaisesMessage(BookingError, "ends after the end of the apprenticeship"):
            self.book(self.enroll("student"), beyond)

    def test_no_confirmation_from_queue_after_the_end(self):
        first = self.book(self.enroll("first"), self.availability)
        self.book(self.enroll("second"), self.availability)
        queued = self.book(self.enroll("queued"), self.availability)
        self.cancel(first)
        self.end_apprenticeship(-1)
        with self.assertRaisesMessage(BookingError, "apprenticeship is over"):
            services.confirm_from_queue(queued, queued.enrollment.user)

    def test_slot_must_end_within_the_apprenticeship(self):
        self.end_apprenticeship(5)
        start = timezone.now() + datetime.timedelta(days=10)
        slot = ActivityAvailability(
            activity_department=ActivityDepartment.objects.get(pk=self.activity_department.pk),
            date_start=start,
            date_end=start + datetime.timedelta(hours=4),
        )
        with self.assertRaises(ValidationError) as raised:
            slot.full_clean()
        self.assertIn("date_end", raised.exception.message_dict)
        # A slot ending on the last day is valid.
        end = timezone.make_aware(
            datetime.datetime.combine(timezone.localdate() + datetime.timedelta(days=5), datetime.time(18))
        )
        slot.date_start, slot.date_end = end - datetime.timedelta(hours=4), end
        slot.full_clean()

    def test_admin_rejects_a_slot_beyond_the_end(self):
        self.end_apprenticeship(5)
        admin_user = User.objects.create_superuser("root", password="x", email="root@example.org")
        self.client.force_login(admin_user)
        start = timezone.localtime(timezone.now() + datetime.timedelta(days=10))
        response = self.client.post("/admin/booking/activityavailability/add/", {
            "activity_department": self.activity_department.pk,
            "date_start_0": start.strftime("%Y-%m-%d"), "date_start_1": "08:00:00",
            "date_end_0": start.strftime("%Y-%m-%d"), "date_end_1": "12:00:00",
            "max_users": 5,
            "is_active": "on",
        })
        self.assertContains(response, "ends after the end of the apprenticeship")
        self.assertEqual(ActivityAvailability.objects.filter(date_start__date__gt=timezone.localdate() + datetime.timedelta(days=5)).count(), 0)

    def test_dashboard_without_bookable_slots_after_the_end(self):
        enrollment = self.enroll("student")
        User.objects.filter(pk=enrollment.user_id).update(email="student@example.org")
        self.client.force_login(enrollment.user)
        url = f"/studente/tirocinio/{self.apprenticeship.pk}/"
        self.assertContains(self.client.get(url), f"/studente/disponibilita/{self.availability.pk}/prenota/")
        self.end_apprenticeship(-1)
        response = self.client.get(url)
        self.assertNotContains(response, f"/studente/disponibilita/{self.availability.pk}/prenota/")
        self.assertContains(response, "apprenticeship is over")

    def test_slot_must_start_within_the_apprenticeship(self):
        Apprenticeship.objects.filter(pk=self.apprenticeship.pk).update(
            date_start=timezone.localdate() + datetime.timedelta(days=5)
        )
        early = self.create_availability(days=2)
        slot = ActivityAvailability.objects.select_related("activity_department__activity__apprenticeship").get(pk=early.pk)
        with self.assertRaises(ValidationError) as raised:
            slot.full_clean()
        self.assertIn("date_start", raised.exception.message_dict)
        with self.assertRaisesMessage(BookingError, "starts before the start of the apprenticeship"):
            self.book(self.enroll("early"), early)



class StudentHistoryTests(ServiceTestCase):
    """A student can consult every visible apprenticeship, also ended ones."""

    def setUp(self):
        today = timezone.localdate()
        self.enrollment = self.enroll("student")
        User.objects.filter(pk=self.enrollment.user_id).update(email="student@example.org")
        self.client.force_login(self.enrollment.user)
        self.past = create_apprenticeship(
            "Past", date_start=today - datetime.timedelta(days=400), date_end=today - datetime.timedelta(days=200)
        )
        Enrollment.objects.create(user=self.enrollment.user, apprenticeship=self.past)

    def test_list_groups_in_progress_and_ended(self):
        response = self.client.get("/studente/?all=1")
        self.assertContains(response, 'id="group-in_progress"')
        self.assertContains(response, 'id="group-ended"')
        self.assertContains(response, f"/studente/tirocinio/{self.past.pk}/")

    def test_ended_apprenticeship_dashboard(self):
        response = self.client.get(f"/studente/tirocinio/{self.past.pk}/")
        self.assertContains(response, "Ended")
        self.assertContains(response, "Requirements not met")
        self.assertNotContains(response, "Apprenticeship in progress")
        self.assertNotContains(response, "Change apprenticeship")
        self.assertNotContains(response, 'href="#availabilities">See the available slots')

    def test_deactivated_apprenticeship_is_hidden(self):
        Apprenticeship.objects.filter(pk=self.apprenticeship.pk).update(is_active=False)
        response = self.client.get(f"/studente/tirocinio/{self.apprenticeship.pk}/")
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(self.client.get("/studente/?all=1"), f"/studente/tirocinio/{self.apprenticeship.pk}/")

    def test_current_apprenticeship_opens_directly(self):
        self.assertRedirects(
            self.client.get("/studente/"), f"/studente/tirocinio/{self.apprenticeship.pk}/", fetch_redirect_response=False
        )


class ManagerViewTests(ServiceTestCase):
    """Manager area: validate, return, cancel validation, save and validate; histories shown."""

    def setUp(self):
        User.objects.filter(pk__in=[self.tutor_user.pk, self.manager.pk]).update(email="staff@example.org")
        self.booking = self.book(self.enroll("student"), self.availability)
        self.make_started(self.availability)
        self.booking = services.certify(self.booking, self.tutor_user)
        self.make_ended(self.availability)
        self.entry = services.submit_log_entry(
            services.add_log_entry(self.booking, self.tutor_user, "<p>Wound <em>dressing</em></p>"), self.tutor_user
        )
        self.client.force_login(self.manager)

    def test_only_managers(self):
        self.client.force_login(self.tutor_user)
        self.assertEqual(self.client.get("/responsabile/").status_code, 403)
        self.assertEqual(self.client.post(f"/responsabile/diario/{self.entry.pk}/valida/").status_code, 403)

    def test_page_lists_entries_to_take_then_taken(self):
        response = self.client.get("/responsabile/")
        self.assertContains(response, "Wound <em>dressing</em>", html=False)
        self.assertContains(response, f"/responsabile/diario/{self.entry.pk}/prendi-in-carico/")
        self.assertNotContains(response, f"/responsabile/diario/{self.entry.pk}/valida/")
        self.client.post(f"/responsabile/diario/{self.entry.pk}/prendi-in-carico/")
        response = self.client.get("/responsabile/")
        self.assertContains(response, f"/responsabile/diario/{self.entry.pk}/valida/")
        self.assertContains(response, f"/responsabile/diario/{self.entry.pk}/restituisci/")
        self.assertContains(response, 'href="/responsabile/"')  # menu entry

    def test_other_department_manager_does_not_see_the_entry(self):
        self.client.force_login(self.other_activity_department.manager)
        self.assertNotContains(self.client.get("/responsabile/"), "Wound")
        self.assertEqual(self.client.post(f"/responsabile/diario/{self.entry.pk}/valida/").status_code, 404)

    def test_validate_then_cancel(self):
        self.client.post(f"/responsabile/diario/{self.entry.pk}/prendi-in-carico/")
        response = self.client.post(f"/responsabile/diario/{self.entry.pk}/valida/", {"next": "/responsabile/"})
        self.assertRedirects(response, "/responsabile/", fetch_redirect_response=False)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.status, LogBookStatus.VALIDATED)
        self.assertContains(self.client.get("/responsabile/"), f"/responsabile/diario/{self.entry.pk}/annulla-validazione/")
        self.client.post(f"/responsabile/diario/{self.entry.pk}/annulla-validazione/")
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.status, LogBookStatus.TAKEN)

    def test_return_requires_a_note(self):
        self.client.post(f"/responsabile/diario/{self.entry.pk}/prendi-in-carico/")
        self.client.post(f"/responsabile/diario/{self.entry.pk}/restituisci/", {"notes": ""})
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.status, LogBookStatus.TAKEN)
        self.client.post(f"/responsabile/diario/{self.entry.pk}/restituisci/", {"notes": "Add the times"})
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.status, LogBookStatus.DRAFT)
        # The tutor sees the note.
        self.client.force_login(self.tutor_user)
        self.assertContains(self.client.get(f"/tutor/prenotazioni/{self.booking.pk}/diario/"), "Add the times")

    def test_unsafe_next_is_ignored(self):
        response = self.client.post(f"/responsabile/diario/{self.entry.pk}/valida/", {"next": "https://evil.example/"})
        self.assertRedirects(response, "/responsabile/", fetch_redirect_response=False)

    def test_manager_corrects_and_validates_a_tutor_entry(self):
        self.client.post(f"/responsabile/diario/{self.entry.pk}/prendi-in-carico/")
        response = self.client.get(f"/tutor/prenotazioni/{self.booking.pk}/diario/{self.entry.pk}/modifica/")
        self.assertContains(response, 'value="validate"')
        self.client.post(
            f"/tutor/prenotazioni/{self.booking.pk}/diario/{self.entry.pk}/modifica/",
            {"log": "<p>Fixed</p>", "action": "validate"},
        )
        self.entry.refresh_from_db()
        self.assertEqual((self.entry.status, self.entry.log), (LogBookStatus.VALIDATED, "<p>Fixed</p>"))

    def test_manager_writes_with_save_and_validate(self):
        diary_url = f"/tutor/prenotazioni/{self.booking.pk}/diario/"
        page = self.client.get(diary_url)
        self.assertContains(page, "Save and validate")
        self.assertNotContains(page, 'value="submit"')
        self.client.post(diary_url, {"log": "Manager entry", "action": "validate"})
        self.assertEqual(self.booking.log_entries.get(log="<p>Manager entry</p>").status, LogBookStatus.VALIDATED)

    def test_tutor_cannot_save_and_validate(self):
        self.client.force_login(self.tutor_user)
        diary_url = f"/tutor/prenotazioni/{self.booking.pk}/diario/"
        self.assertNotContains(self.client.get(diary_url), "Save and validate")
        response = self.client.post(diary_url, {"log": "Tutor entry", "action": "validate"})
        self.assertEqual(response.status_code, 403)
        # Nothing saved: the refused validation undoes the creation.
        self.assertFalse(self.booking.log_entries.filter(log="<p>Tutor entry</p>").exists())

    def test_histories_are_shown(self):
        services.validate_log_entry(services.take_log_entry(self.entry, self.manager), self.manager)
        response = self.client.get(f"/tutor/prenotazioni/{self.booking.pk}/diario/")
        self.assertContains(response, "History (4 events)")
        self.assertContains(response, "Attendance history")
        self.assertContains(response, "Validated", count=None)

    def test_tutor_cannot_withdraw_once_taken(self):
        self.client.post(f"/responsabile/diario/{self.entry.pk}/prendi-in-carico/")
        self.client.force_login(self.tutor_user)
        page = self.client.get(f"/tutor/prenotazioni/{self.booking.pk}/diario/")
        self.assertNotContains(page, f"/tutor/diario/{self.entry.pk}/ritira/")
        self.client.post(f"/tutor/diario/{self.entry.pk}/ritira/")
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.status, LogBookStatus.TAKEN)



class AttendanceCorrectionTests(ServiceTestCase):
    """Staff users correct recorded attendances; certified ones with diary entries keep the certification."""

    def setUp(self):
        self.staff = User.objects.create_user("staff", email="staff@example.org", is_staff=True, is_superuser=True)
        self.booking = self.book(self.enroll("student"), self.availability)
        self.make_started(self.availability)
        self.booking = services.certify(self.booking, self.tutor_user)

    def test_only_staff(self):
        with self.assertRaises(PermissionDenied):
            services.correct_attendance(self.booking, self.tutor_user, BookingStatus.ABSENT, "Wrong student")

    def test_correct_present_to_absent_with_reason(self):
        with self.assertRaisesMessage(BookingError, "why"):
            services.correct_attendance(self.booking, self.staff, BookingStatus.ABSENT, " ")
        booking = services.correct_attendance(self.booking, self.staff, BookingStatus.ABSENT, "Wrong student")
        self.assertEqual(booking.status, BookingStatus.ABSENT)
        last = booking.status_history.order_by("created_at", "pk").last()
        self.assertEqual((last.created_by, last.notes), (self.staff, "Correction: Wrong student"))

    def test_back_to_be_recorded_again(self):
        booking = services.correct_attendance(self.booking, self.staff, BookingStatus.CONFIRMED, "Recorded by mistake")
        self.assertEqual(booking.status, BookingStatus.CONFIRMED)
        # The tutor can record it again.
        self.assertEqual(services.mark_absent(booking, self.tutor_user).status, BookingStatus.ABSENT)

    def test_certified_with_diary_keeps_the_certification(self):
        self.make_ended(self.availability)
        services.add_log_entry(self.booking, self.tutor_user, "Text")
        with self.assertRaisesMessage(BookingError, "diary entries"):
            services.correct_attendance(self.booking, self.staff, BookingStatus.ABSENT, "Wrong")

    def test_only_recorded_attendances(self):
        confirmed = self.book(self.enroll("other"), self.create_availability(days=2))
        with self.assertRaisesMessage(BookingError, "Only recorded"):
            services.correct_attendance(confirmed, self.staff, BookingStatus.ABSENT, "Why")

    def test_no_seat_back_without_a_free_seat(self):
        ActivityAvailability.objects.filter(pk=self.availability.pk).update(max_users=1)
        booking = services.correct_attendance(self.booking, self.staff, BookingStatus.ABSENT, "Wrong student")
        # The freed seat is taken by a student added in presence.
        services.add_walk_in(self.enroll("walk_in"), self.availability, self.tutor_user)
        for status in (BookingStatus.CERTIFIED, BookingStatus.CONFIRMED):
            with self.assertRaisesMessage(BookingError, "No seat is free"):
                services.correct_attendance(booking, self.staff, status, "Was present")
        # Justified absent does not take a seat: allowed.
        self.assertEqual(
            services.correct_attendance(booking, self.staff, BookingStatus.JUSTIFIED_ABSENT, "Sick").status,
            BookingStatus.JUSTIFIED_ABSENT,
        )

    def test_admin_page(self):
        self.client.force_login(self.staff)
        change_url = f"/admin/booking/activityuserbooking/{self.booking.pk}/change/"
        correct_url = f"/admin/booking/activityuserbooking/{self.booking.pk}/correggi-presenza/"
        self.assertContains(self.client.get(change_url), correct_url)
        response = self.client.post(correct_url, {"status": BookingStatus.ABSENT, "notes": "Wrong student"})
        self.assertRedirects(response, change_url, fetch_redirect_response=False)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, BookingStatus.ABSENT)
        # Errors are shown in the form.
        response = self.client.post(correct_url, {"status": BookingStatus.ABSENT, "notes": "Again"})
        self.assertContains(response, "already has this status")


class ConfirmationMarkupTests(ServiceTestCase):
    """Irreversible actions are confirmed in a modal before submitting."""

    # Same data as ManagerViewTests (an entry under review), without its tests.
    setUp = ManagerViewTests.setUp

    def test_take_in_charge_is_confirmed(self):
        response = self.client.get("/responsabile/")
        self.assertContains(response, f'data-confirm="confirm-take-{self.entry.pk}"')
        self.assertContains(response, f'id="confirm-take-{self.entry.pk}"')
        self.assertContains(response, "js/confirm-submit.js")

    def test_attendances_and_walk_in_are_confirmed(self):
        slot = self.create_availability(days=1, max_users=3)
        booking = self.book(self.enroll("pending"), slot)
        self.make_started(slot)
        slot.refresh_from_db()
        self.client.force_login(self.tutor_user)
        response = self.client.get(f"/tutor/?data={timezone.localtime(slot.date_start).date():%Y-%m-%d}")
        self.assertContains(response, f'data-confirm="confirm-attendance-{slot.pk}"')
        self.assertContains(response, f'id="confirm-attendance-{slot.pk}"')
        self.assertContains(response, f'data-summary="{booking.enrollment.user}: Present"')
        self.enroll("candidate")
        response = self.client.get(
            f"/tutor/?data={timezone.localtime(slot.date_start).date():%Y-%m-%d}", {f"cerca-{slot.pk}": "candidate"}
        )
        self.assertContains(response, f'data-confirm="confirm-walk-in-{slot.pk}"')
        self.assertContains(response, f'id="confirm-walk-in-{slot.pk}"')


class ManagerNameTests(ServiceTestCase):
    """The manager of the activity department is shown next to the department."""

    def setUp(self):
        User.objects.filter(pk=self.manager.pk).update(first_name="Maria", last_name="Verdi")
        self.enrollment = self.enroll("student")
        User.objects.filter(pk__in=[self.enrollment.user_id, self.tutor_user.pk]).update(email="x@example.org")

    def test_student_pages(self):
        self.client.force_login(self.enrollment.user)
        url = f"/studente/tirocinio/{self.apprenticeship.pk}/"
        # Available slots (before booking).
        self.assertContains(self.client.get(url), "Manager: Verdi Maria")
        # Bookings and activities (after booking).
        self.book(self.enrollment, self.availability)
        self.assertContains(self.client.get(url), "Manager: Verdi Maria", count=None)

    def test_tutor_pages(self):
        booking = self.book(self.enrollment, self.availability)
        self.make_started(self.availability)
        services.certify(booking, self.tutor_user)
        self.make_ended(self.availability)
        self.client.force_login(self.tutor_user)
        self.assertContains(self.client.get("/tutor/"), "Manager: Verdi Maria")
        self.assertContains(self.client.get(f"/tutor/prenotazioni/{booking.pk}/diario/"), "Manager: Verdi Maria")


class GenerateSlotsTests(ServiceTestCase):
    """Recurring slots: always within the apprenticeship period, all or nothing, no duplicates."""

    def setUp(self):
        self.staff = User.objects.create_superuser("staff", password="x", email="staff@example.org")
        self.today = timezone.localdate()
        # Apprenticeship from today to today + 27 days (4 whole weeks).
        Apprenticeship.objects.filter(pk=self.apprenticeship.pk).update(
            date_start=self.today, date_end=self.today + datetime.timedelta(days=27)
        )
        self.activity_department = ActivityDepartment.objects.select_related("activity__apprenticeship").get(
            pk=self.activity_department.pk
        )

    def generate(self, date_from=None, date_to=None, weekdays=(0, 2), start=(8, 0), end=(14, 0), user=None):
        """Calls the service with sensible defaults."""
        return services.generate_availabilities(
            self.activity_department,
            user or self.staff,
            date_from or self.today,
            date_to or self.today + datetime.timedelta(days=27),
            weekdays,
            datetime.time(*start),
            datetime.time(*end),
            4,
        )

    def test_generated_slots_share_the_description(self):
        created, _skipped = services.generate_availabilities(
            self.activity_department, self.staff, self.today, self.today + datetime.timedelta(days=6),
            range(7), datetime.time(8), datetime.time(14), 4, description="  Seminar  ",
        )
        self.assertTrue(created)
        self.assertEqual({slot.description for slot in created}, {"Seminar"})

    def test_creates_one_slot_per_chosen_weekday(self):
        created, skipped = self.generate()
        self.assertEqual((len(created), skipped), (8, 0))  # Mondays and Wednesdays of 4 weeks
        for slot in created:
            local = timezone.localtime(slot.date_start)
            self.assertIn(local.weekday(), (0, 2))
            self.assertEqual((local.hour, local.minute, slot.max_users, slot.created_by), (8, 0, 4, self.staff))

    def test_never_outside_the_apprenticeship_period(self):
        for date_from, date_to in (
            (self.today - datetime.timedelta(days=1), self.today + datetime.timedelta(days=5)),
            (self.today, self.today + datetime.timedelta(days=28)),
        ):
            with self.assertRaisesMessage(BookingError, "within the apprenticeship period"):
                self.generate(date_from=date_from, date_to=date_to)
        self.assertFalse(ActivityAvailability.objects.filter(created_by=self.staff).exists())

    def test_skips_existing_slots(self):
        self.generate()
        created, skipped = self.generate()
        self.assertEqual((len(created), skipped), (0, 8))

    def test_invalid_parameters(self):
        with self.assertRaisesMessage(BookingError, "day of the week"):
            self.generate(weekdays=())
        with self.assertRaisesMessage(BookingError, "end time"):
            self.generate(start=(14, 0), end=(8, 0))
        with self.assertRaises(PermissionDenied):
            self.generate(user=self.tutor_user)

    def test_admin_action(self):
        self.client.force_login(self.staff)
        url = f"/admin/apprenticeship/activitydepartment/{self.activity_department.pk}/genera-turni/"
        self.assertContains(self.client.get(url), "Apprenticeship period")
        data = {
            "date_from": self.today.isoformat(),
            "date_to": (self.today + datetime.timedelta(days=6)).isoformat(),
            "weekdays": [0, 1, 2, 3, 4, 5, 6],
            "time_start": "08:00",
            "time_end": "12:00",
            "max_users": 3,
        }
        response = self.client.post(url, data)
        self.assertRedirects(
            response, f"/admin/apprenticeship/activitydepartment/{self.activity_department.pk}/change/",
            fetch_redirect_response=False,
        )
        self.assertEqual(ActivityAvailability.objects.filter(created_by=self.staff).count(), 7)
        # Outside the period: error in the page, nothing created.
        data["date_to"] = (self.today + datetime.timedelta(days=40)).isoformat()
        response = self.client.post(url, data)
        self.assertContains(response, "within the apprenticeship period")
        self.assertEqual(ActivityAvailability.objects.filter(created_by=self.staff).count(), 7)


class BookingLimitTests(ServiceTestCase):
    """A student cannot hold more bookings of an activity than its required attendances."""

    def setUp(self):
        # self.activity requires 2 attendances (min_entries=2).
        self.enrollment = self.enroll("student")
        self.slots = [self.create_availability(days=day, max_users=5) for day in (1, 2, 3)]

    def test_limit_is_min_entries(self):
        self.book(self.enrollment, self.slots[0])
        self.book(self.enrollment, self.slots[1])
        with self.assertRaisesMessage(BookingError, "required attendances"):
            self.book(self.enrollment, self.slots[2])

    def test_queued_bookings_count(self):
        full = self.create_availability(days=4, max_users=1)
        self.book(self.enroll("other"), full)
        self.assertEqual(self.book(self.enrollment, full).status, BookingStatus.QUEUED)
        self.book(self.enrollment, self.slots[0])
        with self.assertRaisesMessage(BookingError, "required attendances"):
            self.book(self.enrollment, self.slots[1])

    def test_cancelled_and_absent_bookings_do_not_count(self):
        first = self.book(self.enrollment, self.slots[0])
        self.book(self.enrollment, self.slots[1])
        self.cancel(first)
        third = self.book(self.enrollment, self.slots[2])
        self.assertEqual(third.status, BookingStatus.CONFIRMED)
        # An absence frees the place in the limit too.
        self.make_started(self.slots[1])
        absent = self.enrollment.bookings.get(availability=self.slots[1])
        services.mark_absent(absent, self.tutor_user)
        self.assertEqual(self.book(self.enrollment, self.create_availability(days=5)).status, BookingStatus.CONFIRMED)

    def test_dashboard_hides_slots_when_limit_reached(self):
        User.objects.filter(pk=self.enrollment.user_id).update(email="s@example.org")
        self.client.force_login(self.enrollment.user)
        url = f"/studente/tirocinio/{self.apprenticeship.pk}/"
        self.assertContains(self.client.get(url), "2 more bookings")
        self.book(self.enrollment, self.slots[0])
        self.book(self.enrollment, self.slots[1])
        response = self.client.get(url)
        self.assertContains(response, "the required attendances")
        self.assertNotContains(response, f"/studente/disponibilita/{self.slots[2].pk}/prenota/")


class ManagerContextTests(ServiceTestCase):
    """The manager works on the diary inside the manager area (/responsabile/)."""

    setUp = ManagerViewTests.setUp

    def test_manager_page_links_stay_in_the_manager_area(self):
        services.take_log_entry(self.entry, self.manager)
        page = self.client.get("/responsabile/").content.decode()
        self.assertIn(f"/responsabile/prenotazioni/{self.booking.pk}/diario/", page)
        self.assertNotIn("/tutor/prenotazioni/", page)

    def test_diary_page_in_the_manager_area(self):
        url = f"/responsabile/prenotazioni/{self.booking.pk}/diario/"
        page = self.client.get(url).content.decode()
        self.assertIn('href="/responsabile/"', page)  # breadcrumb back to the manager area
        self.assertNotIn("/tutor/prenotazioni/", page)
        # Saving a new entry goes back to the manager area.
        response = self.client.post(url, {"log": "Manager entry", "action": "validate"})
        self.assertRedirects(response, url, fetch_redirect_response=False)

    def test_edit_and_delete_stay_in_the_manager_area(self):
        services.take_log_entry(self.entry, self.manager)
        edit_url = f"/responsabile/prenotazioni/{self.booking.pk}/diario/{self.entry.pk}/modifica/"
        response = self.client.post(edit_url, {"log": "Fixed", "action": "validate"})
        self.assertRedirects(response, f"/responsabile/prenotazioni/{self.booking.pk}/diario/", fetch_redirect_response=False)
        diary_url = f"/responsabile/prenotazioni/{self.booking.pk}/diario/"
        response = self.client.post(f"/tutor/diario/{self.entry.pk}/elimina/", {"next": diary_url})
        self.assertRedirects(response, diary_url, fetch_redirect_response=False)

    def test_tutor_cannot_use_the_manager_area(self):
        self.client.force_login(self.tutor_user)
        self.assertEqual(self.client.get(f"/responsabile/prenotazioni/{self.booking.pk}/diario/").status_code, 403)
        # The tutor area still works for the tutor.
        self.assertEqual(self.client.get(f"/tutor/prenotazioni/{self.booking.pk}/diario/").status_code, 200)


class DiaryHistoryTests(ServiceTestCase):
    """Diary history: entries of the user's departments, filters, area context."""

    setUp = ManagerViewTests.setUp

    def test_tutor_and_manager_areas(self):
        self.client.force_login(self.tutor_user)
        response = self.client.get("/tutor/diari/")
        self.assertContains(response, f"/tutor/prenotazioni/{self.booking.pk}/diario/")
        self.client.force_login(self.manager)
        response = self.client.get("/responsabile/diari/")
        self.assertContains(response, f"/responsabile/prenotazioni/{self.booking.pk}/diario/")
        self.assertNotContains(response, "/tutor/prenotazioni/")

    def test_other_department_entries_are_not_listed(self):
        self.client.force_login(self.other_tutor)
        self.assertNotContains(self.client.get("/tutor/diari/"), f"/prenotazioni/{self.booking.pk}/diario/")
        self.assertEqual(self.client.get("/responsabile/diari/").status_code, 403)

    def test_filters(self):
        self.client.force_login(self.manager)
        link = f"/responsabile/prenotazioni/{self.booking.pk}/diario/"
        self.assertContains(self.client.get("/responsabile/diari/", {"q": "student"}), link)
        self.assertNotContains(self.client.get("/responsabile/diari/", {"q": "nobody"}), link)
        self.assertContains(self.client.get("/responsabile/diari/", {"status": LogBookStatus.SUBMITTED}), link)
        self.assertNotContains(self.client.get("/responsabile/diari/", {"status": LogBookStatus.VALIDATED}), link)
        tomorrow = (timezone.localdate() + datetime.timedelta(days=1)).isoformat()
        self.assertNotContains(self.client.get("/responsabile/diari/", {"date_from": tomorrow}), link)

    def test_date_filters_use_the_local_day(self):
        """A slot at 00:30 local time (the previous day in UTC) belongs to its local day."""
        availability = self.booking.availability
        day = timezone.localdate() - datetime.timedelta(days=3)
        start = timezone.make_aware(datetime.datetime.combine(day, datetime.time(0, 30)))
        ActivityAvailability.objects.filter(pk=availability.pk).update(
            date_start=start, date_end=start + datetime.timedelta(hours=2)
        )
        self.client.force_login(self.manager)
        link = f"/responsabile/prenotazioni/{self.booking.pk}/diario/"
        same_day = {"date_from": day.isoformat(), "date_to": day.isoformat()}
        self.assertContains(self.client.get("/responsabile/diari/", same_day), link)
        previous = (day - datetime.timedelta(days=1)).isoformat()
        self.assertNotContains(self.client.get("/responsabile/diari/", {"date_to": previous}), link)
        following = (day + datetime.timedelta(days=1)).isoformat()
        self.assertNotContains(self.client.get("/responsabile/diari/", {"date_from": following}), link)

    def test_admin_slot_filter_by_local_day(self):
        availability = self.booking.availability
        day = timezone.localdate(availability.date_start)
        self.client.force_login(User.objects.create_superuser("staff", "staff@example.org", "x"))
        url = "/admin/booking/activityavailability/"
        change_link = f"{url}{availability.pk}/change/"
        self.assertContains(self.client.get(url, {"date_start_from": day.isoformat(), "date_start_to": day.isoformat()}), change_link)
        following = (day + datetime.timedelta(days=1)).isoformat()
        self.assertNotContains(self.client.get(url, {"date_start_from": following}), change_link)

    def test_deleted_entries_are_hidden(self):
        services.delete_log_entry(self.entry, self.manager)
        self.client.force_login(self.manager)
        self.assertContains(self.client.get("/responsabile/diari/"), "No diary entries match the filters.")


class ActorRoleTests(ServiceTestCase):
    """Each diary event records the role of who did it (tutor or manager)."""

    # Same data and helper as LogBookServiceTests, without its tests.
    setUp = LogBookServiceTests.setUp
    submitted = LogBookServiceTests.submitted

    def test_role_of_each_event(self):
        entry = services.take_log_entry(self.submitted(), self.manager)
        services.validate_log_entry(entry, self.manager)
        roles = list(entry.history.order_by("created_at", "pk").values_list("action", "actor_role"))
        self.assertEqual(roles, [
            (LogBookAction.CREATED, ActorRole.TUTOR),
            (LogBookAction.SUBMITTED, ActorRole.TUTOR),
            (LogBookAction.TAKEN, ActorRole.MANAGER),
            (LogBookAction.VALIDATED, ActorRole.MANAGER),
        ])

    def test_manager_who_is_also_tutor_acts_as_manager(self):
        Tutor.objects.create(user=self.manager, activity_department=self.activity_department)
        entry = services.add_log_entry(self.booking, self.manager, "Text")
        self.assertEqual(set(entry.history.values_list("actor_role", flat=True)), {ActorRole.MANAGER})

    def test_role_is_kept_when_the_manager_changes(self):
        entry = services.validate_log_entry(services.take_log_entry(self.submitted(), self.manager), self.manager)
        # The department gets a new manager: the old events keep their role.
        new_manager = User.objects.create_user("new_manager")
        ActivityDepartment.objects.filter(pk=self.activity_department.pk).update(manager=new_manager)
        validated = entry.history.get(action=LogBookAction.VALIDATED)
        self.assertEqual((validated.created_by, validated.actor_role), (self.manager, ActorRole.MANAGER))

    def test_role_is_logged(self):
        with self.assertLogs("booking.services", level="INFO") as logs:
            services.add_log_entry(self.booking, self.tutor_user, "Text")
        self.assertTrue(any("created by User#" in line and "(tutor)" in line for line in logs.output))
        # The logs name the student of the entry and the user doing the action.
        student = self.booking.enrollment.user
        self.assertTrue(any(f"[User#{student.pk} {student.username}" in line for line in logs.output))


class CancelOnBehalfTests(ServiceTestCase):
    """Managers and tutors cancel a booking for the student, with a reason, until the start of the slot."""

    fill_and_queue = QueueServiceTests.fill_and_queue

    def setUp(self):
        # The student can no longer cancel: the deadline has passed.
        Apprenticeship.objects.filter(pk=self.apprenticeship.pk).update(cancellation_hours=100000)
        self.availability.refresh_from_db()
        self.fill_and_queue()
        User.objects.filter(pk=self.first.enrollment.user_id).update(email="first@example.org")
        self.first.enrollment.user.refresh_from_db()

    def test_student_cannot_but_tutor_and_manager_can(self):
        with self.assertRaises(services.BookingError):
            self.cancel(self.first)
        for user in (self.tutor_user, self.manager):
            booking = self.book(self.enroll(f"x_{user.username}"), self.other_slot()) if user == self.manager else self.first
            services.cancel_on_behalf(booking, user, "Sick")
            self.assertEqual(booking.status, BookingStatus.DELETED)
            last = booking.latest_status_entry()
            self.assertEqual((last.created_by, last.notes), (user, "Sick"))

    def other_slot(self):
        return ActivityAvailability.objects.create(
            activity_department=self.activity_department,
            date_start=self.availability.date_start + datetime.timedelta(days=1),
            date_end=self.availability.date_end + datetime.timedelta(days=1),
        )

    def test_reason_required_and_other_departments_refused(self):
        with self.assertRaises(services.BookingError):
            services.cancel_on_behalf(self.first, self.tutor_user, "   ")
        for user in (self.other_tutor, self.operator, self.first.enrollment.user):
            with self.assertRaises(PermissionDenied):
                services.cancel_on_behalf(self.first, user, "Sick")
        self.first.refresh_from_db()
        self.assertEqual(self.first.status, BookingStatus.CONFIRMED)

    def test_not_after_the_start(self):
        self.make_started(self.availability)
        with self.assertRaises(services.BookingError):
            services.cancel_on_behalf(self.first, self.tutor_user, "Sick")

    def test_queue_and_student_notified_then_student_books_again(self):
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            services.cancel_on_behalf(self.first, self.tutor_user, "Sick")
        by_recipient = {m.to[0]: m for m in mail.outbox}
        self.assertEqual(sorted(by_recipient), ["first@example.org", "queued@example.org"])
        self.assertIn("first user who confirms", by_recipient["queued@example.org"].body)
        self.assertIn("Reason: Sick", by_recipient["first@example.org"].body)
        self.assertIn(str(self.tutor_user), by_recipient["first@example.org"].body)
        # The seat is free: the queue can take it, then the student can book again (queued).
        services.confirm_from_queue(self.queued, self.queued.enrollment.user)
        again = self.book(self.first.enrollment, self.availability)
        self.assertEqual((again.pk, again.status), (self.first.pk, BookingStatus.QUEUED))

    def test_queued_booking_frees_no_seat(self):
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            services.cancel_on_behalf(self.queued, self.manager, "Not needed")
        self.assertEqual([m.to[0] for m in mail.outbox], ["queued@example.org"])
        self.assertIn("Reason: Not needed", mail.outbox[0].body)

    def test_day_page_button_and_view(self):
        day = f"{timezone.localtime(self.availability.date_start).date():%Y-%m-%d}"
        self.client.force_login(self.tutor_user)
        page = self.client.get("/tutor/", {"data": day})
        self.assertContains(page, f'data-bs-target="#cancel-booking-{self.first.pk}"')
        self.assertContains(page, f'action="/tutor/prenotazioni/{self.first.pk}/annulla/"')
        response = self.client.post(f"/tutor/prenotazioni/{self.first.pk}/annulla/", {"notes": "Sick"})
        self.assertRedirects(response, f"/tutor/?data={day}#slot-{self.availability.pk}", fetch_redirect_response=False)
        self.first.refresh_from_db()
        self.assertEqual(self.first.status, BookingStatus.DELETED)
        # Without a reason nothing changes.
        second = self.availability.bookings.get(enrollment__user__username="second")
        self.client.post(f"/tutor/prenotazioni/{second.pk}/annulla/", {"notes": ""})
        second.refresh_from_db()
        self.assertEqual(second.status, BookingStatus.CONFIRMED)
        # Another department's tutor is refused.
        self.client.force_login(self.other_tutor)
        self.assertEqual(self.client.post(f"/tutor/prenotazioni/{second.pk}/annulla/", {"notes": "x"}).status_code, 403)

    def test_student_sees_who_cancelled_and_why(self):
        services.cancel_on_behalf(self.first, self.tutor_user, "Sick")
        self.client.force_login(self.first.enrollment.user)
        page = self.client.get(f"/studente/tirocinio/{self.apprenticeship.pk}/")
        self.assertContains(page, f"Cancelled by {self.tutor_user}.")
        self.assertContains(page, "Reason: Sick")

    def test_day_page_lists_the_bookings_cancelled_by_the_staff(self):
        services.cancel_on_behalf(self.first, self.tutor_user, "Sick")
        self.cancel(self.queued)  # Cancelled by the student: not listed.
        day = f"{timezone.localtime(self.availability.date_start).date():%Y-%m-%d}"
        self.client.force_login(self.manager)
        page = self.client.get("/tutor/", {"data": day})
        self.assertContains(page, "Bookings cancelled by the staff")
        self.assertContains(page, f"Cancelled by {self.tutor_user}")
        self.assertContains(page, "Reason: Sick")
        slot = page.context["slots"][0]
        self.assertEqual([b.pk for b in slot.cancelled_by_staff], [self.first.pk])
        # Booked again: no longer cancelled, no longer listed.
        self.book(self.first.enrollment, self.availability)
        page = self.client.get("/tutor/", {"data": day})
        self.assertNotContains(page, "Bookings cancelled by the staff")


class ActivityCardsTests(ServiceTestCase):
    """Student page: each activity card holds its slots and its diary."""

    def setUp(self):
        self.enrollment = self.enroll("student")
        User.objects.filter(pk=self.enrollment.user_id).update(email="s@example.org")
        self.client.force_login(self.enrollment.user)
        self.url = f"/studente/tirocinio/{self.apprenticeship.pk}/"

    def test_card_with_slots_closed_by_default(self):
        page = self.client.get(self.url).content.decode()
        self.assertIn(f'id="activity-{self.activity.pk}-title"', page)
        self.assertIn(f"/studente/disponibilita/{self.availability.pk}/prenota/", page)
        self.assertIn("<details class=\"panel\">", page)
        self.assertNotIn("<details class=\"panel\" open>", page)

    def test_bookable_slot_shows_its_description(self):
        self.availability.description = "Seminar on <wound care>\nRoom 3"
        self.availability.save()
        page = self.client.get(self.url).content.decode()
        card = page[page.index(f'id="activity-{self.activity.pk}-title"'):]
        self.assertIn("Seminar on &lt;wound care&gt;<br>Room 3", card)

    def test_diary_inside_the_activity_card(self):
        booking = self.book(self.enrollment, self.availability)
        self.make_started(self.availability)
        services.certify(booking, self.tutor_user)
        self.make_ended(self.availability)
        services.add_log_entry(booking, self.manager, "<p>Validated <strong>entry</strong></p>")
        page = self.client.get(self.url).content.decode()
        card = page[page.index(f'id="activity-{self.activity.pk}-title"'):]
        self.assertIn("Validated <strong>entry</strong>", card)
        self.assertIn("Diary (1 entry)", card)


class WalkInSearchTests(ServiceTestCase):
    """Tutor day page: students to add in presence are searched, in a separate panel."""

    def setUp(self):
        User.objects.filter(pk=self.tutor_user.pk).update(email="t@example.org")
        self.client.force_login(self.tutor_user)
        self.make_started(self.availability)
        self.availability.refresh_from_db()
        self.day = f"{timezone.localtime(self.availability.date_start).date():%Y-%m-%d}"
        self.rossi = self.enroll("mrossi")
        User.objects.filter(pk=self.rossi.user_id).update(last_name="Rossi", first_name="Mario", taxpayer_id="RSSMRA00A01D086X")
        self.bianchi = self.enroll("abianchi")
        User.objects.filter(pk=self.bianchi.user_id).update(last_name="Bianchi", first_name="Anna")

    def search(self, text):
        return self.client.get("/tutor/", {"data": self.day, f"cerca-{self.availability.pk}": text})

    def test_search_by_last_name_and_tax_code(self):
        response = self.search("rossi")
        self.assertContains(response, f'value="{self.rossi.pk}"')
        self.assertNotContains(response, f'value="{self.bianchi.pk}"')
        self.assertContains(self.search("RSSMRA00"), f'value="{self.rossi.pk}"')

    def test_no_results(self):
        self.assertContains(self.search("nobody"), "No enrolled student without booking matches the search.")

    def test_panel_is_separate_from_the_attendances(self):
        page = self.client.get("/tutor/", {"data": self.day}).content.decode()
        self.assertIn("Add a student without booking", page)
        # Closed by default, open after a search.
        self.assertNotIn('<details class="panel mt-4" open>', page)
        self.assertIn('<details class="panel mt-4" open>', self.search("rossi").content.decode())



class NotificationTests(ServiceTestCase):
    """Email notifications: right event, right recipients, sent after commit."""

    def setUp(self):
        User.objects.filter(pk=self.tutor_user.pk).update(email="tutor@example.org")
        User.objects.filter(pk=self.manager.pk).update(email="manager@example.org")
        self.tutor_user.refresh_from_db()
        self.manager.refresh_from_db()
        self.enrollment = self.enroll("student")
        User.objects.filter(pk=self.enrollment.user_id).update(email="student@example.org")
        self.enrollment.user.refresh_from_db()

    def run_and_collect(self, action):
        """Runs an action, executes the on_commit callbacks and returns the emails sent."""
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            result = action()
        return result, list(mail.outbox)

    def recipients(self, emails):
        return sorted(address for email in emails for address in email.to)

    def test_booking_confirmed_and_cancelled(self):
        booking, emails = self.run_and_collect(lambda: self.book(self.enrollment, self.availability))
        self.assertEqual(self.recipients(emails), ["student@example.org"])
        self.assertIn("Booking confirmed", emails[0].subject)
        _, emails = self.run_and_collect(lambda: self.cancel(booking))
        self.assertIn("Booking cancelled", emails[0].subject)

    def test_html_email_with_identity_and_absolute_link(self):
        _, emails = self.run_and_collect(lambda: self.book(self.enrollment, self.availability))
        html = emails[0].alternatives[0].content
        self.assertIn("#b71918", html)
        self.assertIn(f"http://localhost:8000/studente/tirocinio/{self.apprenticeship.pk}/", html)
        self.assertIn(f"http://localhost:8000/studente/tirocinio/{self.apprenticeship.pk}/", emails[0].body)

    def test_users_without_email_are_skipped(self):
        other = self.enroll("no_email")
        _, emails = self.run_and_collect(lambda: self.book(other, self.availability))
        self.assertEqual(emails, [])

    def test_nothing_is_sent_if_the_operation_fails(self):
        self.book(self.enrollment, self.availability)
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True), self.assertRaises(BookingError):
            self.book(self.enrollment, self.availability)
        self.assertEqual(mail.outbox, [])

    def test_attendance_and_completion_once(self):
        # The activity requires 2 attendances and gives the 2 ECTS needed.
        first = self.book(self.enrollment, self.availability)
        second_slot = self.create_availability(days=2)
        second = self.book(self.enrollment, second_slot)
        self.make_started(self.availability)
        self.make_started(second_slot)
        _, emails = self.run_and_collect(lambda: services.certify(first, self.tutor_user))
        self.assertEqual([e.subject for e in emails], ["[Apprenticeship management] Attendance recorded"])
        _, emails = self.run_and_collect(lambda: services.certify(second, self.tutor_user))
        subjects = [e.subject for e in emails]
        self.assertIn("[Apprenticeship management] Apprenticeship completed", subjects)
        self.enrollment.refresh_from_db()
        self.assertIsNotNone(self.enrollment.completed_notified_at)
        # Never twice, even if the requirements are lost and met again.
        services.correct_attendance(second, User.objects.create_superuser("root", password="x"), BookingStatus.ABSENT, "x")
        third_slot = self.create_availability(days=4)
        ActivityAvailability.objects.filter(pk=third_slot.pk).update(max_users=5)
        booking = self.book(self.enrollment, third_slot)
        self.make_started(third_slot)
        _, emails = self.run_and_collect(lambda: services.certify(booking, self.tutor_user))
        self.assertNotIn("[Apprenticeship management] Apprenticeship completed", [e.subject for e in emails])

    def test_diary_workflow_emails(self):
        booking = self.book(self.enrollment, self.availability)
        self.make_started(self.availability)
        services.certify(booking, self.tutor_user)
        self.make_ended(self.availability)
        entry = services.add_log_entry(booking, self.tutor_user, "Text")
        _, emails = self.run_and_collect(lambda: services.submit_log_entry(entry, self.tutor_user))
        self.assertEqual(self.recipients(emails), ["manager@example.org"])
        entry = services.take_log_entry(entry, self.manager)
        _, emails = self.run_and_collect(lambda: services.return_log_entry(entry, self.manager, "Add details"))
        self.assertEqual(self.recipients(emails), ["tutor@example.org"])
        self.assertIn("Add details", emails[0].body)
        entry = services.take_log_entry(services.submit_log_entry(entry, self.tutor_user), self.manager)
        _, emails = self.run_and_collect(lambda: services.validate_log_entry(entry, self.manager))
        self.assertEqual(self.recipients(emails), ["student@example.org", "tutor@example.org"])

    def test_slot_changes(self):
        self.book(self.enrollment, self.availability)
        slot = ActivityAvailability.objects.get(pk=self.availability.pk)
        # A change that does not matter to the students: no email.
        slot.max_users = 9
        _, emails = self.run_and_collect(slot.save)
        self.assertEqual(emails, [])
        slot.date_start += datetime.timedelta(hours=1)
        _, emails = self.run_and_collect(slot.save)
        self.assertIn("Slot changed", emails[0].subject)
        slot.is_active = False
        _, emails = self.run_and_collect(slot.save)
        self.assertIn("Slot cancelled", emails[0].subject)

    def test_daily_command_reminds_once_and_summarises(self):
        tomorrow = timezone.make_aware(datetime.datetime.combine(
            timezone.localdate() + datetime.timedelta(days=1), datetime.time(9)))
        slot = ActivityAvailability.objects.create(
            activity_department=self.activity_department, date_start=tomorrow,
            date_end=tomorrow + datetime.timedelta(hours=4),
        )
        self.book(self.enrollment, slot)
        # A certified attendance of an ended slot without diary: the tutor gets a summary.
        other = self.enroll("other")
        done = self.book(other, self.availability)
        self.make_started(self.availability)
        services.certify(done, self.tutor_user)
        self.make_ended(self.availability)
        from django.core.management import call_command
        _, emails = self.run_and_collect(lambda: call_command("send_daily_notifications", stdout=open("/dev/null", "w")))
        subjects = sorted(e.subject for e in emails)
        self.assertIn("[Apprenticeship management] Reminder: slot tomorrow", subjects)
        self.assertIn("[Apprenticeship management] Diaries to complete", subjects)
        _, emails = self.run_and_collect(lambda: call_command("send_daily_notifications", stdout=open("/dev/null", "w")))
        self.assertNotIn("[Apprenticeship management] Reminder: slot tomorrow", [e.subject for e in emails])


class FrontendUserStampTests(ServiceTestCase):
    """Changes from the frontend are stamped with the logged user."""

    def test_student_booking_and_tutor_diary(self):
        enrollment = self.enroll("student")
        User.objects.filter(pk=enrollment.user_id).update(email="s@example.org")
        self.client.force_login(enrollment.user)
        self.client.post(f"/studente/disponibilita/{self.availability.pk}/prenota/")
        booking = enrollment.bookings.get()
        self.assertEqual((booking.created_by, booking.updated_by), (enrollment.user, enrollment.user))

        self.make_started(self.availability)
        services.certify(booking, self.tutor_user)
        self.make_ended(self.availability)
        User.objects.filter(pk=self.tutor_user.pk).update(email="t@example.org")
        self.client.force_login(self.tutor_user)
        self.client.post(f"/tutor/prenotazioni/{booking.pk}/diario/", {"log": "Text", "action": "draft"})
        entry = booking.log_entries.get()
        self.assertEqual((entry.created_by, entry.updated_by), (self.tutor_user, self.tutor_user))


class OverlapTests(ServiceTestCase):
    """A student cannot have two overlapping slots, in any apprenticeship."""

    setUp = StudentHistoryTests.setUp

    def create_slot(self, start, hours=4, activity_department=None):
        """Creates an availability at the given start, lasting `hours`."""
        return ActivityAvailability.objects.create(
            activity_department=activity_department or self.activity_department,
            date_start=start,
            date_end=start + datetime.timedelta(hours=hours),
            max_users=2,
        )

    def other_apprenticeship_department(self):
        """An activity department of a second apprenticeship the student is enrolled in."""
        apprenticeship = create_apprenticeship("Second")
        activity = ApprenticeshipActivity.objects.create(
            apprenticeship=apprenticeship, sector=self.sector, ects=Decimal("1"), min_entries=2
        )
        enrollment = Enrollment.objects.create(user=self.enrollment.user, apprenticeship=apprenticeship)
        department = ActivityDepartment.objects.create(activity=activity, department=self.department, manager=self.manager)
        return enrollment, department

    def test_overlapping_booking_is_refused_in_any_apprenticeship(self):
        start = timezone.now() + datetime.timedelta(days=5)
        self.book(self.enrollment, self.create_slot(start))
        enrollment, department = self.other_apprenticeship_department()
        with self.assertRaisesMessage(BookingError, "overlaps another of your bookings"):
            self.book(enrollment, self.create_slot(start + datetime.timedelta(hours=2), activity_department=department))
        # Contiguous slots do not overlap.
        self.book(enrollment, self.create_slot(start + datetime.timedelta(hours=4), activity_department=department))

    def test_cancelled_and_absent_bookings_do_not_count(self):
        start = timezone.now() + datetime.timedelta(days=5)
        booking = self.book(self.enrollment, self.create_slot(start))
        self.cancel(booking)
        self.book(self.enrollment, self.create_slot(start + datetime.timedelta(hours=1)))

    def test_walk_in_overlapping_another_booking_is_refused(self):
        slot = self.create_slot(timezone.now() + datetime.timedelta(days=1))
        self.book(self.enrollment, slot)
        started = self.create_slot(timezone.now() - datetime.timedelta(hours=1), hours=48)
        with self.assertRaisesMessage(BookingError, "overlaps another booking of the student"):
            services.add_walk_in(self.enrollment, started, self.tutor_user)

    def test_moving_a_slot_over_another_booking_is_refused(self):
        start = timezone.now() + datetime.timedelta(days=5)
        first = self.create_slot(start)
        second = self.create_slot(start + datetime.timedelta(days=1))
        self.book(self.enrollment, first)
        self.book(self.enrollment, second)
        second.date_start = start + datetime.timedelta(hours=3)
        second.date_end = start + datetime.timedelta(hours=7)
        with self.assertRaisesMessage(ValidationError, "student"):
            second.full_clean()
        # Moving it next to the other one is allowed.
        second.date_start = start + datetime.timedelta(hours=4)
        second.date_end = start + datetime.timedelta(hours=8)
        second.full_clean()

    def test_list_shows_upcoming_bookings(self):
        slot = self.create_slot(timezone.now() + datetime.timedelta(days=3))
        self.book(self.enrollment, slot)
        past = self.create_slot(timezone.now() + datetime.timedelta(days=6))
        self.cancel(self.book(self.enrollment, past))
        response = self.client.get("/studente/?all=1")
        self.assertEqual([b.pk for b in response.context["upcoming_bookings"]], [slot.bookings.get().pk])
        self.assertContains(response, 'id="upcoming-bookings-title"')


class GroupDiaryTests(ServiceTestCase):
    """A tutor writes one entry for several students of a slot; the manager reviews them together."""

    run_and_collect = NotificationTests.run_and_collect
    recipients = NotificationTests.recipients

    def setUp(self):
        NotificationTests.setUp(self)
        self.slot = self.create_availability(days=1, max_users=3)
        self.bookings = [self.book(self.enrollment, self.slot)]
        for name in ("second", "third"):
            self.bookings.append(self.book(self.enroll(name), self.slot))
        self.make_ended(self.slot)
        for booking in self.bookings:
            services.certify(booking, self.tutor_user)

    def write_for_all(self, action="submit"):
        """Posts the diary of the first student, also for the other two."""
        self.client.force_login(self.tutor_user)
        return self.client.post(
            f"/tutor/prenotazioni/{self.bookings[0].pk}/diario/",
            {"log": "Wound care", "action": action, "students": [b.pk for b in self.bookings[1:]]},
        )

    def entries(self):
        return list(ActivityUserLogBook.objects.order_by("booking__enrollment__user__username"))

    def test_diary_page_lists_the_other_students(self):
        self.client.force_login(self.tutor_user)
        response = self.client.get(f"/tutor/prenotazioni/{self.bookings[0].pk}/diario/")
        self.assertEqual(
            [b.pk for b in response.context["slot_mates"]], sorted(b.pk for b in self.bookings[1:])
        )

    def test_one_entry_per_student_with_one_summary_email(self):
        response, emails = self.run_and_collect(self.write_for_all)
        self.assertEqual(response.status_code, 302)
        entries = self.entries()
        self.assertEqual(len(entries), 3)
        self.assertEqual(len({entry.group for entry in entries}), 1)
        self.assertIsNotNone(entries[0].group)
        self.assertTrue(all(entry.status == LogBookStatus.SUBMITTED for entry in entries))
        self.assertEqual(self.recipients(emails), ["manager@example.org"])
        self.assertIn("3 diary entries", emails[0].body)

    def test_single_student_has_no_group(self):
        self.client.force_login(self.tutor_user)
        self.client.post(f"/tutor/prenotazioni/{self.bookings[0].pk}/diario/", {"log": "Alone", "action": "draft"})
        self.assertIsNone(ActivityUserLogBook.objects.get().group)

    def test_partial_execution_tells_why(self):
        self.write_for_all()
        entries = self.entries()
        group = entries[0].group
        # The tutor withdraws one entry: it cannot be taken in charge.
        services.withdraw_log_entry(entries[1], self.tutor_user)
        self.client.force_login(self.manager)
        response = self.client.post(
            f"/responsabile/diario/gruppo/{group}/",
            {"action": "take", "entries": [entry.pk for entry in entries]},
            follow=True,
        )
        texts = [str(message) for message in response.context["messages"]]
        self.assertIn("Entries taken in charge: 2.", texts)
        self.assertTrue(any(str(entries[1].booking.enrollment.user) in text and "draft" in text for text in texts))
        statuses = [entry.status for entry in self.entries()]
        self.assertEqual(statuses.count(LogBookStatus.TAKEN), 2)

    def test_validate_and_return_send_summaries(self):
        self.write_for_all()
        entries = self.entries()
        services.take_log_entries(entries, self.manager)
        outcome, emails = self.run_and_collect(lambda: services.validate_log_entries(entries[:2], self.manager))
        self.assertEqual(len(outcome.done), 2)
        # Each student gets their email; the tutor one summary.
        self.assertEqual(self.recipients(emails).count("tutor@example.org"), 1)
        self.assertIn("student@example.org", self.recipients(emails))
        outcome, emails = self.run_and_collect(
            lambda: services.return_log_entries(entries, self.manager, "Add the duration")
        )
        self.assertEqual(len(outcome.done), 1)
        self.assertEqual(len(outcome.refused), 2)
        self.assertEqual(self.recipients(emails), ["tutor@example.org"])
        self.assertIn("Add the duration", emails[0].body)

    def test_return_without_note_is_refused_for_each(self):
        self.write_for_all()
        entries = self.entries()
        services.take_log_entries(entries, self.manager)
        outcome = services.return_log_entries(entries, self.manager, "")
        self.assertEqual(outcome.done, [])
        self.assertEqual(len(outcome.refused), 3)

    def test_manager_page_collapses_the_group_and_marks_changed_text(self):
        self.write_for_all(action="draft")
        entries = self.entries()
        services.edit_log_entry(entries[2], self.tutor_user, "Wound care and dressing")
        services.submit_log_entries(entries, self.tutor_user)
        self.client.force_login(self.manager)
        response = self.client.get("/responsabile/")
        self.assertEqual(response.context["to_take_count"], 3)
        self.assertEqual(len(response.context["to_take"]), 1)
        self.assertContains(response, f"/responsabile/diario/gruppo/{entries[0].group}/")
        group_page = self.client.get(f"/responsabile/diario/gruppo/{entries[0].group}/")
        changed = [entry.text_changed for entry in group_page.context["entries"]]
        self.assertEqual(changed.count(True), 1)
        self.assertContains(group_page, "Wound care")

    def test_group_page_only_for_own_departments(self):
        self.write_for_all()
        self.client.force_login(self.other_tutor)
        response = self.client.get(f"/tutor/diario/gruppo/{self.entries()[0].group}/")
        self.assertEqual(response.status_code, 404)


class RosterSummaryTests(ServiceTestCase):
    """Scheduled emails with the booked students, for tutors and managers."""

    def setUp(self):
        NotificationTests.setUp(self)
        today = timezone.localdate()
        # Weekly periods; the next one starts in 2 days and is sent today.
        self.schedule = RosterSummarySchedule.objects.create(
            name="Weekly plan", first_period_start=today - datetime.timedelta(days=5), period_days=7, days_before=2
        )
        start = timezone.make_aware(datetime.datetime.combine(today + datetime.timedelta(days=3), datetime.time(8)))
        self.slot = ActivityAvailability.objects.create(
            activity_department=self.activity_department,
            date_start=start, date_end=start + datetime.timedelta(hours=6), max_users=3,
        )
        self.book(self.enrollment, self.slot)

    def run_command(self):
        mail.outbox = []
        with self.captureOnCommitCallbacks(execute=True):
            call_command("send_daily_notifications", stdout=StringIO())
        return [m for m in mail.outbox if "booked students" in m.subject]

    def test_period_to_send(self):
        today = timezone.localdate()
        start = today + datetime.timedelta(days=2)
        self.assertEqual(self.schedule.period_to_send(today), (start, start + datetime.timedelta(days=7)))
        self.assertIsNone(self.schedule.period_to_send(today + datetime.timedelta(days=1)))
        self.assertIsNotNone(self.schedule.period_to_send(today + datetime.timedelta(days=7)))
        # No period before the first one.
        self.assertIsNone(self.schedule.period_to_send(today - datetime.timedelta(days=14)))

    def test_sent_to_manager_and_tutors_once_per_period(self):
        # The manager is also a tutor of the department: one email anyway.
        Tutor.objects.create(user=self.manager, activity_department=self.activity_department)
        emails = self.run_command()
        self.assertEqual(sorted(e.to[0] for e in emails), ["manager@example.org", "tutor@example.org"])
        self.assertIn(str(self.enrollment.user), emails[0].body)
        self.assertEqual(emails[0].body.count(str(self.enrollment.user)), 1)
        self.assertEqual(self.run_command(), [])

    def test_inactive_schedule_and_other_departments(self):
        RosterSummarySchedule.objects.filter(pk=self.schedule.pk).update(is_active=False)
        self.assertEqual(self.run_command(), [])
        RosterSummarySchedule.objects.filter(pk=self.schedule.pk).update(is_active=True)
        User.objects.filter(pk=self.other_tutor.pk).update(email="other@example.org")
        self.assertNotIn("other@example.org", [e.to[0] for e in self.run_command()])

    def test_blind_copy_of_every_email(self):
        self.schedule.bcc = "admin1@example.org,\n admin2@example.org ,admin1@example.org\n\n"
        self.schedule.save()
        self.assertEqual(self.schedule.bcc_addresses(), ["admin1@example.org", "admin2@example.org"])
        emails = self.run_command()
        self.assertEqual(len(emails), 2)  # Manager and tutor: one copy each.
        for email in emails:
            self.assertEqual(email.bcc, ["admin1@example.org", "admin2@example.org"])
            # Hidden: not in the headers the recipient sees.
            self.assertNotIn("admin1@example.org", email.message().as_string())

    def test_no_blind_copy_by_default(self):
        self.assertTrue(all(email.bcc == [] for email in self.run_command()))

    def test_blind_copy_addresses_are_validated(self):
        self.schedule.bcc = "admin@example.org, not-an-address"
        with self.assertRaises(ValidationError) as context:
            self.schedule.full_clean()
        self.assertIn("not-an-address", str(context.exception.message_dict["bcc"]))

    def test_slot_description_in_the_summary(self):
        self.slot.description = "Seminar\non   wounds"
        self.slot.save()
        body = self.run_command()[0].body
        self.assertIn(f"{self.activity.sector} (Seminar on wounds)", body)


class SlotDescriptionTests(ServiceTestCase):
    """The description of a slot is shown wherever the slot is."""

    def setUp(self):
        self.availability.description = "Seminar on wound care"
        self.availability.save()
        self.enrollment = self.enroll("student")
        User.objects.filter(pk=self.enrollment.user_id).update(email="s@example.org")
        self.enrollment.user.refresh_from_db()

    def test_in_the_booking_emails(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.book(self.enrollment, self.availability)
        self.assertIn("Seminar on wound care", mail.outbox[0].body)

    def test_in_the_tutor_day_and_student_agenda(self):
        self.book(self.enrollment, self.availability)
        day = f"{timezone.localtime(self.availability.date_start).date():%Y-%m-%d}"
        self.client.force_login(self.tutor_user)
        self.assertContains(self.client.get("/tutor/", {"data": day}), "Seminar on wound care")
        self.client.force_login(self.enrollment.user)
        # In the booking of the student agenda.
        self.assertContains(self.client.get(f"/studente/tirocinio/{self.apprenticeship.pk}/"), "Seminar on wound care")

    def test_not_in_the_other_slots(self):
        other = ActivityAvailability.objects.create(
            activity_department=self.activity_department,
            date_start=self.availability.date_start + datetime.timedelta(days=1),
            date_end=self.availability.date_end + datetime.timedelta(days=1),
        )
        self.assertEqual(other.description, "")
        self.client.force_login(self.enrollment.user)
        page = self.client.get(f"/studente/tirocinio/{self.apprenticeship.pk}/").content.decode()
        self.assertEqual(page.count("Seminar on wound care"), 1)

    def test_without_description_nothing_is_shown(self):
        self.availability.description = ""
        self.availability.save()
        with self.captureOnCommitCallbacks(execute=True):
            self.book(self.enrollment, self.availability)
        self.assertNotIn("Description", mail.outbox[0].body)


def taxpayer_id(prefix):
    """A valid codice fiscale from its first 15 characters (adds the check character)."""
    from .enrollment_import import is_valid_taxpayer_id

    for char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if is_valid_taxpayer_id(prefix + char):
            return prefix + char
    raise AssertionError(prefix)


class EnrollmentImportTests(ServiceTestCase):
    """Bulk enrollment in the admin: text or CSV, preview, users created by codice fiscale."""

    def setUp(self):
        from .enrollment_import import RowStatus

        self.RowStatus = RowStatus
        self.staff = User.objects.create_superuser("staff", password="x", email="staff@example.org")
        self.cf_existing = taxpayer_id("RSSMRA80A01D086")
        self.cf_new = taxpayer_id("BNCLRA90B41D086")
        self.cf_enrolled = taxpayer_id("VRDGPP85C12D086")
        self.cf_inactive = taxpayer_id("NREGNN70D15D086")
        self.existing = User.objects.create_user(
            username="mrossi", taxpayer_id=self.cf_existing.lower(), first_name="Mario", last_name="Rossi"
        )
        enrolled = User.objects.create_user(username=self.cf_enrolled)
        Enrollment.objects.create(user=enrolled, apprenticeship=self.apprenticeship)
        inactive = User.objects.create_user(username="inactive", taxpayer_id=self.cf_inactive)
        Enrollment.objects.create(user=inactive, apprenticeship=self.apprenticeship, is_active=False)

    def text(self):
        return "\n".join([
            "Codice fiscale;Cognome;Nome;Email",
            f"{self.cf_existing.lower()};Altro;Nome;",
            f"{self.cf_new}; Bianchi ; Laura ; laura.bianchi@example.org",
            f"{self.cf_enrolled}",
            f"{self.cf_inactive}",
            "",
            "RSSMRA80A01D086Z",
            f"{self.cf_new};Bianchi;Laura;laura.bianchi@example.org",
            f"{taxpayer_id('GLLLGU75E20D086')};Galli",
            f"{taxpayer_id('FRRLCU75E20D086')};Ferri;Luca;not-an-email",
        ])

    def test_analyse(self):
        from .enrollment_import import analyse

        before = User.objects.count()
        rows = analyse(self.apprenticeship, self.text()).rows
        self.assertEqual(
            [(row.line, row.status) for row in rows],
            [
                (2, self.RowStatus.ENROLL), (3, self.RowStatus.CREATE), (4, self.RowStatus.ENROLLED),
                (5, self.RowStatus.INACTIVE), (7, self.RowStatus.ERROR), (8, self.RowStatus.ERROR),
                (9, self.RowStatus.ERROR), (10, self.RowStatus.ERROR),
            ],
        )
        self.assertEqual(rows[0].user, self.existing)
        self.assertIn("not valid", rows[4].message)
        self.assertIn("Duplicate", rows[5].message)
        self.assertIn("first name, email", rows[6].message)
        self.assertIn("email address", rows[7].message)
        self.assertEqual(User.objects.count(), before)
        # Without the permission to create users, missing users are errors.
        rows = analyse(self.apprenticeship, self.text(), can_create_users=False).rows
        self.assertEqual(rows[1].status, self.RowStatus.ERROR)

    def test_apply_creates_users_and_enrollments(self):
        from .enrollment_import import apply

        with self.captureOnCommitCallbacks(execute=True):
            result = apply(self.apprenticeship, self.text(), self.staff)
        self.assertEqual(len(result.to_save), 2)
        created = User.objects.get(username=self.cf_new)
        self.assertEqual(
            (created.taxpayer_id, created.first_name, created.last_name, created.email),
            (self.cf_new, "Laura", "Bianchi", "laura.bianchi@example.org"),
        )
        self.assertFalse(created.has_usable_password())
        # Existing users are not modified.
        self.existing.refresh_from_db()
        self.assertEqual((self.existing.first_name, self.existing.last_name), ("Mario", "Rossi"))
        self.assertTrue(Enrollment.objects.filter(user=created, apprenticeship=self.apprenticeship).exists())
        self.assertTrue(Enrollment.objects.filter(user=self.existing, apprenticeship=self.apprenticeship).exists())
        # The inactive enrollment stays inactive.
        self.assertFalse(Enrollment.objects.get(user__username="inactive").is_active)
        # No email to the enrolled students.
        self.assertEqual(mail.outbox, [])
        # A second import changes nothing.
        result = apply(self.apprenticeship, self.text(), self.staff)
        self.assertEqual(result.to_save, [])

    def test_only_staff(self):
        from .enrollment_import import apply

        with self.assertRaises(PermissionDenied):
            apply(self.apprenticeship, self.text(), self.tutor_user)

    def test_empty_input(self):
        from .enrollment_import import analyse

        for text in ("", "  \n", "codice fiscale;cognome"):
            with self.assertRaises(ValidationError):
                analyse(self.apprenticeship, text)

    def test_admin_from_the_apprenticeship_page_with_csv(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.staff)
        url = f"/admin/apprenticeship/apprenticeship/{self.apprenticeship.pk}/importa-iscrizioni/"
        self.assertContains(self.client.get(url), "codice fiscale")
        upload = SimpleUploadedFile("students.csv", self.text().encode("cp1252"), content_type="text/csv")
        response = self.client.post(url, {"apprenticeship": self.apprenticeship.pk, "file": upload})
        self.assertContains(response, "Enroll 2 students")
        self.assertContains(response, "Duplicate")
        self.assertFalse(User.objects.filter(username=self.cf_new).exists())
        content = response.context["confirm_form"].initial["content"]
        response = self.client.post(
            url, {"apprenticeship": self.apprenticeship.pk, "content": content, "confirm": ""}
        )
        self.assertRedirects(
            response, f"/admin/booking/enrollment/?apprenticeship__id__exact={self.apprenticeship.pk}",
            fetch_redirect_response=False,
        )
        self.assertEqual(Enrollment.objects.get(user__username=self.cf_new).created_by, self.staff)
        self.assertEqual(Enrollment.objects.filter(apprenticeship=self.apprenticeship, is_active=True).count(), 3)
        # Another apprenticeship cannot be sent from this page.
        other = create_apprenticeship("Other")
        response = self.client.post(url, {"apprenticeship": other.pk, "content": content, "confirm": ""})
        self.assertEqual(response.status_code, 403)

    def test_admin_from_the_enrollment_list_with_text(self):
        self.client.force_login(self.staff)
        url = "/admin/booking/enrollment/importa/"
        self.assertEqual(self.client.get("/admin/booking/enrollment/").status_code, 200)
        response = self.client.post(url, {"apprenticeship": self.apprenticeship.pk, "text": self.text()})
        self.assertContains(response, "New user, to enroll")
        # Text and file together are refused.
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile("students.csv", b"x", content_type="text/csv")
        response = self.client.post(url, {"apprenticeship": self.apprenticeship.pk, "text": "x", "file": upload})
        self.assertContains(response, "not both")

    def test_admin_requires_permission(self):
        staff = User.objects.create_user("plain_staff", password="x", is_staff=True)
        self.client.force_login(staff)
        response = self.client.get(f"/admin/apprenticeship/apprenticeship/{self.apprenticeship.pk}/importa-iscrizioni/")
        self.assertEqual(response.status_code, 403)


class DeactivationTests(ServiceTestCase):
    """
    Inactive elements, and everything depending on them, are no longer
    visible or usable in the frontend; attendances already certified in a
    slot, department or structure deactivated later still count (option B).
    """

    def setUp(self):
        self.enrollment = self.enroll("student")
        self.student = self.enrollment.user

    def certified_booking(self):
        booking = self.book(self.enrollment, self.availability)
        self.make_started(self.availability)
        return services.certify(booking, self.tutor_user)

    def test_inactive_enrollment_or_apprenticeship_hides_everything(self):
        self.client.force_login(self.student)
        for model, pk in ((Enrollment, self.enrollment.pk), (Apprenticeship, self.apprenticeship.pk)):
            model.objects.filter(pk=pk).update(is_active=False)
            self.assertEqual(self.client.get(f"/studente/tirocinio/{self.apprenticeship.pk}/").status_code, 404)
            # No student area left: the home page says the user has no role.
            self.assertTemplateUsed(self.client.get("/"), "core/no_role.html")
            with self.assertRaisesMessage(BookingError, "not active"):
                self.book(Enrollment.objects.get(pk=self.enrollment.pk), self.availability)
            model.objects.filter(pk=pk).update(is_active=True)

    def test_inactive_structures_cascade_to_slots_and_roles(self):
        from structures.models import Organization

        for model, pk in (
            (Department, self.department.pk),
            (Site, self.site.pk),
            (Organization, self.site.organization_id),
            (ActivityDepartment, self.activity_department.pk),
            (ApprenticeshipActivity, self.activity.pk),
        ):
            model.objects.filter(pk=pk).update(is_active=False)
            availability = ActivityAvailability.objects.get(pk=self.availability.pk)
            with self.assertRaisesMessage(BookingError, "not active"):
                self.book(self.enrollment, availability)
            self.client.force_login(self.student)
            response = self.client.get(f"/studente/tirocinio/{self.apprenticeship.pk}/")
            self.assertNotContains(response, f"/studente/disponibilita/{self.availability.pk}/prenota/")
            # The manager and the tutor lose the department.
            from .tutor_views import is_tutor_user

            self.assertFalse(is_tutor_user(self.tutor_user))
            self.client.force_login(self.manager)
            self.assertEqual(self.client.get("/responsabile/").status_code, 403)
            model.objects.filter(pk=pk).update(is_active=True)
        self.assertTrue(is_tutor_user(self.tutor_user))

    def test_inactive_tutor_loses_access(self):
        booking = self.certified_booking()
        Tutor.objects.filter(user=self.tutor_user).update(is_active=False)
        self.make_ended(self.availability)
        with self.assertRaises(PermissionDenied):
            services.add_log_entry(booking, self.tutor_user, "<p>Text</p>")
        self.client.force_login(self.tutor_user)
        self.assertEqual(self.client.get("/tutor/").status_code, 403)

    def test_inactive_slot_is_not_usable_by_tutors(self):
        booking = self.book(self.enrollment, self.availability)
        self.make_started(self.availability)
        ActivityAvailability.objects.filter(pk=self.availability.pk).update(is_active=False)
        booking = ActivityUserBooking.objects.get(pk=booking.pk)
        with self.assertRaisesMessage(BookingError, "not active"):
            services.certify(booking, self.tutor_user)
        self.client.force_login(self.tutor_user)
        response = self.client.get("/tutor/")
        self.assertNotContains(response, f"slot-{self.availability.pk}")

    def test_certified_attendances_still_count_after_deactivating_the_department(self):
        self.certified_booking()
        self.make_ended(self.availability)
        Department.objects.filter(pk=self.department.pk).update(is_active=False)
        enrollment = Enrollment.objects.get(pk=self.enrollment.pk)
        progress = services.enrollment_progress(enrollment)
        self.assertEqual(progress.activities[0].certified_entries, 1)
        self.client.force_login(self.student)
        response = self.client.get(f"/studente/tirocinio/{self.apprenticeship.pk}/")
        self.assertContains(response, "Cardiologia")
        # The inactive department no longer binds: the student can continue in another one.
        other = self.create_availability(days=2, activity_department=self.other_activity_department)
        self.assertEqual(self.book(enrollment, other).status, BookingStatus.CONFIRMED)

    def test_upcoming_bookings_in_inactive_slots_are_hidden_and_free_the_limit(self):
        booking = self.book(self.enrollment, self.availability)
        ActivityAvailability.objects.filter(pk=self.availability.pk).update(is_active=False)
        self.client.force_login(self.student)
        response = self.client.get(f"/studente/tirocinio/{self.apprenticeship.pk}/")
        self.assertNotContains(response, f"/studente/prenotazioni/{booking.pk}/annulla/")
        self.assertEqual(services.active_bookings_count(self.enrollment, self.activity), 0)

    def test_no_reminder_for_inactive_slots(self):
        User.objects.filter(pk=self.student.pk).update(email="student@example.org")
        tomorrow = timezone.make_aware(datetime.datetime.combine(
            timezone.localdate() + datetime.timedelta(days=1), datetime.time(9)
        ))
        ActivityAvailability.objects.filter(pk=self.availability.pk).update(
            date_start=tomorrow, date_end=tomorrow + datetime.timedelta(hours=4)
        )
        self.book(self.enrollment, ActivityAvailability.objects.get(pk=self.availability.pk))
        Department.objects.filter(pk=self.department.pk).update(is_active=False)
        mail.outbox = []
        call_command("send_daily_notifications", stdout=StringIO())
        self.assertEqual(mail.outbox, [])
