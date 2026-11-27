import datetime
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import translation

from accounts.models import User
from structures.models import Department, Organization, OrganizationType, Site

from .models import (
    ActivityDepartment,
    Apprenticeship,
    ApprenticeshipActivity,
    ScientificDisciplinarSector,
    Tutor,
    current_year,
)


def create_apprenticeship(**kwargs):
    """Creates an Apprenticeship with valid default values."""
    values = {
        "name": "Clinical practice",
        "semester": Apprenticeship.Semester.FIRST,
        "date_start": datetime.date(2026, 10, 1),
        "date_end": datetime.date(2027, 1, 31),
    }
    values.update(kwargs)
    return Apprenticeship.objects.create(**values)


class ApprenticeshipModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.sector = ScientificDisciplinarSector.objects.create(code="MED/45")
        cls.apprenticeship = create_apprenticeship()

    def test_defaults(self):
        self.assertEqual(self.apprenticeship.cohort, current_year())
        self.assertEqual(self.apprenticeship.min_ects, Decimal("0"))

    def test_str(self):
        with translation.override("en"):
            self.assertEqual(str(self.apprenticeship), f"Clinical practice ({current_year()}, year 1, semester 1)")
        with translation.override("it"):
            self.assertEqual(str(self.apprenticeship), f"Clinical practice ({current_year()}, anno 1, semestre 1)")

    def test_activity_str_without_useless_decimals(self):
        activity = ApprenticeshipActivity.objects.create(
            apprenticeship=self.apprenticeship, sector=self.sector, ects=Decimal("2.00")
        )
        with translation.override("it"):
            self.assertTrue(str(activity).endswith("MED/45 (2 CFU)"), str(activity))

    def test_activity_department_str_names_the_structure(self):
        """Equal department names exist in different structures: the structure is shown too."""
        activity = ApprenticeshipActivity.objects.create(apprenticeship=self.apprenticeship, sector=self.sector)
        org_type = OrganizationType.objects.create(name="Hospital")
        manager = User.objects.create_user(username="manager")
        names = []
        for organization_name in ("AO Cosenza", "AOU Catanzaro"):
            organization = Organization.objects.create(name=organization_name, organization_type=org_type)
            site = Site.objects.create(organization=organization, name="Main", address="Via X", city="X")
            department = Department.objects.create(site=site, name="Ortopedia")
            names.append(str(ActivityDepartment.objects.create(activity=activity, department=department, manager=manager)))
        self.assertTrue(names[0].endswith(" - Ortopedia (AO Cosenza - Main)"), names[0])
        self.assertNotEqual(names[0], names[1])

    def test_end_date_before_start_is_rejected(self):
        with self.assertRaises(IntegrityError):
            create_apprenticeship(date_start=datetime.date(2027, 1, 1), date_end=datetime.date(2026, 1, 1))

    def test_negative_ects_is_rejected(self):
        with self.assertRaises(IntegrityError):
            ApprenticeshipActivity.objects.create(
                apprenticeship=self.apprenticeship, sector=self.sector, ects=Decimal("-1")
            )

    def test_activity_department_and_tutor_unique(self):
        org_type = OrganizationType.objects.create(name="Hospital")
        organization = Organization.objects.create(name="AO Cosenza", organization_type=org_type)
        site = Site.objects.create(organization=organization, name="Main", address="Via X", city="Cosenza")
        department = Department.objects.create(site=site, name="Cardiologia")
        manager = User.objects.create_user(username="manager")
        activity = ApprenticeshipActivity.objects.create(apprenticeship=self.apprenticeship, sector=self.sector)
        activity_department = ActivityDepartment.objects.create(
            activity=activity, department=department, manager=manager
        )
        # The manager can also be a tutor of the same activity department.
        Tutor.objects.create(user=manager, activity_department=activity_department)
        Tutor.objects.create(user=User.objects.create_user(username="tutor"), activity_department=activity_department)
        self.assertEqual(activity_department.tutors.count(), 2)
        with transaction.atomic(), self.assertRaises(IntegrityError):
            Tutor.objects.create(user=manager, activity_department=activity_department)
        with self.assertRaises(IntegrityError):
            ActivityDepartment.objects.create(activity=activity, department=department, manager=manager)


# Messages are checked in English, the language of the source strings.
@override_settings(LANGUAGE_CODE="en-us")
class ApprenticeshipAdminTests(TestCase):
    """An apprenticeship can be active only with at least one active activity."""

    @classmethod
    def setUpTestData(cls):
        cls.admin_user = User.objects.create_superuser(username="admin", password="x")
        cls.sector = ScientificDisciplinarSector.objects.create(code="MED/45")

    def setUp(self):
        self.client.force_login(self.admin_user)

    def post_apprenticeship(self, is_active, activities, apprenticeship=None):
        """
        Submits the admin form of an apprenticeship with its activities.

        Args:
            is_active: Value of the apprenticeship is_active.
            activities: List of (activity or None, is_active) for the inline rows.
            apprenticeship: The apprenticeship to change, or None to add one.

        Returns:
            The HttpResponse.
        """
        prefix = "activities"
        existing = [a for a, _ in activities if a]
        data = {
            "name": "Clinical practice",
            "cohort": 2026,
            "year": 1,
            "semester": 1,
            "date_start": "2026-10-01",
            "date_end": "2027-01-31",
            "min_ects": "0",
            "cancellation_hours": 0,
            f"{prefix}-TOTAL_FORMS": len(activities),
            f"{prefix}-INITIAL_FORMS": len(existing),
            f"{prefix}-MIN_NUM_FORMS": 0,
            f"{prefix}-MAX_NUM_FORMS": 1000,
        }
        if is_active:
            data["is_active"] = "on"
        for index, (activity, active) in enumerate(activities):
            data.update({
                f"{prefix}-{index}-sector": self.sector.pk,
                f"{prefix}-{index}-ects": "1",
                f"{prefix}-{index}-min_entries": 3,
                # Nested inline of the activity departments (empty).
                f"{prefix}-{index}-departments-TOTAL_FORMS": 0,
                f"{prefix}-{index}-departments-INITIAL_FORMS": 0,
                f"{prefix}-{index}-departments-MIN_NUM_FORMS": 0,
                f"{prefix}-{index}-departments-MAX_NUM_FORMS": 1000,
            })
            if activity:
                data[f"{prefix}-{index}-id"] = activity.pk
                data[f"{prefix}-{index}-apprenticeship"] = activity.apprenticeship_id
            if active:
                data[f"{prefix}-{index}-is_active"] = "on"
        if apprenticeship:
            url = f"/admin/apprenticeship/apprenticeship/{apprenticeship.pk}/change/"
        else:
            url = "/admin/apprenticeship/apprenticeship/add/"
        return self.client.post(url, data)

    def test_active_without_activities_is_rejected(self):
        response = self.post_apprenticeship(is_active=True, activities=[])
        self.assertContains(response, "at least one active activity")
        self.assertFalse(Apprenticeship.objects.exists())

    def test_active_with_only_inactive_activities_is_rejected(self):
        response = self.post_apprenticeship(is_active=True, activities=[(None, False)])
        self.assertContains(response, "at least one active activity")
        self.assertFalse(Apprenticeship.objects.exists())

    def test_inactive_without_activities_is_allowed(self):
        response = self.post_apprenticeship(is_active=False, activities=[])
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Apprenticeship.objects.get().is_active)

    def test_active_with_active_activity_is_allowed(self):
        response = self.post_apprenticeship(is_active=True, activities=[(None, True)])
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Apprenticeship.objects.get().is_active)

    def test_activate_existing_apprenticeship(self):
        apprenticeship = create_apprenticeship(is_active=False)
        activity = ApprenticeshipActivity.objects.create(
            apprenticeship=apprenticeship, sector=self.sector, is_active=False
        )
        response = self.post_apprenticeship(True, [(activity, False)], apprenticeship=apprenticeship)
        self.assertContains(response, "at least one active activity")
        response = self.post_apprenticeship(True, [(activity, True)], apprenticeship=apprenticeship)
        self.assertEqual(response.status_code, 302)
        apprenticeship.refresh_from_db()
        self.assertTrue(apprenticeship.is_active)


@override_settings(LANGUAGE_CODE="en-us")
class ApprenticeshipActivityAdminTests(TestCase):
    """The last active activity of an active apprenticeship cannot be removed."""

    @classmethod
    def setUpTestData(cls):
        cls.admin_user = User.objects.create_superuser(username="admin", password="x")
        cls.sector = ScientificDisciplinarSector.objects.create(code="MED/45")
        cls.apprenticeship = create_apprenticeship()
        cls.other_apprenticeship = create_apprenticeship(name="Other")
        cls.activity = ApprenticeshipActivity.objects.create(apprenticeship=cls.apprenticeship, sector=cls.sector)

    def setUp(self):
        self.client.force_login(self.admin_user)

    def post_activity(self, activity, apprenticeship, is_active):
        """Submits the admin change form of an activity (with no departments)."""
        data = {
            "apprenticeship": apprenticeship.pk,
            "sector": self.sector.pk,
            "ects": "1",
            "min_entries": 3,
            "departments-TOTAL_FORMS": 0,
            "departments-INITIAL_FORMS": 0,
            "departments-MIN_NUM_FORMS": 0,
            "departments-MAX_NUM_FORMS": 1000,
        }
        if is_active:
            data["is_active"] = "on"
        return self.client.post(f"/admin/apprenticeship/apprenticeshipactivity/{activity.pk}/change/", data)

    def delete_selected(self, activities):
        """Confirms the "delete selected" action on the given activities."""
        return self.client.post(
            "/admin/apprenticeship/apprenticeshipactivity/",
            {"action": "delete_selected", "_selected_action": [a.pk for a in activities], "post": "yes"},
        )

    def test_deactivate_last_active_activity_is_rejected(self):
        response = self.post_activity(self.activity, self.apprenticeship, is_active=False)
        self.assertContains(response, "deactivate the apprenticeship first")
        self.activity.refresh_from_db()
        self.assertTrue(self.activity.is_active)

    def test_move_last_active_activity_is_rejected(self):
        response = self.post_activity(self.activity, self.other_apprenticeship, is_active=True)
        self.assertContains(response, "deactivate the apprenticeship first")
        self.activity.refresh_from_db()
        self.assertEqual(self.activity.apprenticeship, self.apprenticeship)

    def test_deactivate_with_another_active_activity_is_allowed(self):
        ApprenticeshipActivity.objects.create(apprenticeship=self.apprenticeship, sector=self.sector)
        response = self.post_activity(self.activity, self.apprenticeship, is_active=False)
        self.assertEqual(response.status_code, 302)
        self.activity.refresh_from_db()
        self.assertFalse(self.activity.is_active)

    def test_deactivate_in_inactive_apprenticeship_is_allowed(self):
        Apprenticeship.objects.filter(pk=self.apprenticeship.pk).update(is_active=False)
        response = self.post_activity(self.activity, self.apprenticeship, is_active=False)
        self.assertEqual(response.status_code, 302)

    def test_delete_last_active_activity_is_rejected(self):
        response = self.client.post(
            f"/admin/apprenticeship/apprenticeshipactivity/{self.activity.pk}/delete/", {"post": "yes"}
        )
        self.assertContains(response, "would have no active activity")
        self.assertTrue(ApprenticeshipActivity.objects.filter(pk=self.activity.pk).exists())

    def test_delete_selected_all_active_activities_is_rejected(self):
        second = ApprenticeshipActivity.objects.create(apprenticeship=self.apprenticeship, sector=self.sector)
        response = self.delete_selected([self.activity, second])
        self.assertContains(response, "would have no active activity")
        self.assertEqual(self.apprenticeship.activities.count(), 2)

    def test_delete_selected_keeping_an_active_activity_is_allowed(self):
        second = ApprenticeshipActivity.objects.create(apprenticeship=self.apprenticeship, sector=self.sector)
        response = self.delete_selected([second])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list(self.apprenticeship.activities.all()), [self.activity])


class ApprenticeshipNestedInlineTests(TestCase):
    """The apprenticeship page shows the activities and, nested, their departments."""

    def test_add_a_department_from_the_apprenticeship_page(self):
        admin_user = User.objects.create_superuser(username="admin", password="x", email="a@example.org")
        self.client.force_login(admin_user)
        sector = ScientificDisciplinarSector.objects.create(code="MED/45")
        apprenticeship = create_apprenticeship()
        activity = ApprenticeshipActivity.objects.create(apprenticeship=apprenticeship, sector=sector)
        org_type = OrganizationType.objects.create(name="Hospital")
        organization = Organization.objects.create(name="AO Cosenza", organization_type=org_type)
        site = Site.objects.create(organization=organization, name="Main", address="Via X", city="Cosenza")
        department = Department.objects.create(site=site, name="Cardiologia")
        manager = User.objects.create_user(username="manager")
        url = f"/admin/apprenticeship/apprenticeship/{apprenticeship.pk}/change/"

        page = self.client.get(url)
        self.assertContains(page, 'name="activities-0-departments-TOTAL_FORMS"')

        response = self.client.post(url, {
            "name": apprenticeship.name, "cohort": apprenticeship.cohort, "year": 1, "semester": 1,
            "date_start": apprenticeship.date_start.isoformat(), "date_end": apprenticeship.date_end.isoformat(),
            "min_ects": "0", "cancellation_hours": 0, "is_active": "on",
            "activities-TOTAL_FORMS": 1, "activities-INITIAL_FORMS": 1,
            "activities-MIN_NUM_FORMS": 0, "activities-MAX_NUM_FORMS": 1000,
            "activities-0-id": activity.pk, "activities-0-apprenticeship": apprenticeship.pk,
            "activities-0-sector": sector.pk, "activities-0-ects": "1", "activities-0-min_entries": 3,
            "activities-0-is_active": "on",
            "activities-0-departments-TOTAL_FORMS": 1, "activities-0-departments-INITIAL_FORMS": 0,
            "activities-0-departments-MIN_NUM_FORMS": 0, "activities-0-departments-MAX_NUM_FORMS": 1000,
            "activities-0-departments-0-department": department.pk,
            "activities-0-departments-0-manager": manager.pk,
            "activities-0-departments-0-is_active": "on",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(activity.departments.values_list("department", "manager")), [(department.pk, manager.pk)]
        )



class ScientificDisciplinarSectorTests(TestCase):
    def test_code_and_name(self):
        sector = ScientificDisciplinarSector.objects.create(code="MED/45", label="Scienze infermieristiche")
        self.assertEqual(str(sector), "MED/45 – Scienze infermieristiche")
        self.assertEqual(str(ScientificDisciplinarSector.objects.create(code="MED/09")), "MED/09")

    def test_code_is_unique(self):
        ScientificDisciplinarSector.objects.create(code="MED/45")
        with self.assertRaises(IntegrityError):
            ScientificDisciplinarSector.objects.create(code="MED/45", label="Other")
