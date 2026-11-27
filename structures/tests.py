from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase, override_settings

from .models import Department, Organization, OrganizationType, Site


class StructuresModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.hospital = OrganizationType.objects.create(
            name="Hospital", department_label="Ward", department_label_plural="Wards"
        )
        cls.organization = Organization.objects.create(
            name="Azienda Ospedaliera di Cosenza", organization_type=cls.hospital
        )
        cls.site = Site.objects.create(
            organization=cls.organization,
            name="Presidio Annunziata",
            is_headquarters=True,
            address="Via F. Migliori 1",
            postal_code="87100",
            city="Cosenza",
            province="CS",
        )

    def test_organization_site_department_hierarchy(self):
        Site.objects.create(organization=self.organization, name="Presidio Mariano Santo", address="Via X", city="Cosenza")
        department = Department.objects.create(site=self.site, name="Cardiologia")
        self.assertEqual(self.organization.sites.count(), 2)
        self.assertEqual(list(self.site.departments.all()), [department])
        self.assertEqual(department.organization, self.organization)
        self.assertEqual(department.label, "Ward")

    def test_single_headquarters_per_organization(self):
        self.assertEqual(self.organization.headquarters, self.site)
        with self.assertRaises(IntegrityError):
            Site.objects.create(
                organization=self.organization, name="Other", is_headquarters=True, address="Via Y", city="Rende"
            )

    def test_headquarters_validation_and_flag(self):
        other = Site(organization=self.organization, name="Other", is_headquarters=True, address="Via Y", city="Rende")
        with self.assertRaises(ValidationError) as raised:
            other.full_clean()
        self.assertIn("is_headquarters", raised.exception.message_dict)
        self.site.full_clean()  # the headquarters itself is valid
        self.site.is_headquarters = False
        self.site.save(update_fields=["is_headquarters"])
        self.site.refresh_from_db()
        self.assertIsNone(self.site.headquarters_of)
        other.full_clean()
        other.save()
        self.assertEqual(other.headquarters_of, self.organization)
        self.assertEqual(self.organization.headquarters, other)

    def test_tax_code_unique_only_when_set(self):
        Organization.objects.create(name="A", organization_type=self.hospital, tax_code="")
        Organization.objects.create(name="B", organization_type=self.hospital, tax_code="")
        self.assertEqual(Organization.objects.filter(tax_code__isnull=True).count(), 3)
        Organization.objects.create(name="C", organization_type=self.hospital, tax_code="01234567890")
        with transaction.atomic(), self.assertRaises(IntegrityError):
            Organization.objects.create(name="D", organization_type=self.hospital, tax_code="01234567890")

    def test_department_name_unique_per_site(self):
        Department.objects.create(site=self.site, name="Cardiologia")
        with self.assertRaises(IntegrityError):
            Department.objects.create(site=self.site, name="Cardiologia")

    def test_full_address(self):
        self.assertEqual(self.site.full_address, "Via F. Migliori 1, 87100 Cosenza (CS)")

    def test_delete_organization_cascades_to_sites_and_departments(self):
        Department.objects.create(site=self.site, name="Cardiologia")
        self.organization.delete()
        self.assertFalse(Site.objects.exists())
        self.assertFalse(Department.objects.exists())

    def test_department_used_by_an_activity_cannot_be_deleted(self):
        from datetime import date

        from accounts.models import User
        from apprenticeship.models import (
            ActivityDepartment,
            Apprenticeship,
            ApprenticeshipActivity,
            ScientificDisciplinarSector,
        )

        department = Department.objects.create(site=self.site, name="Cardiologia")
        apprenticeship = Apprenticeship.objects.create(
            name="Clinical practice", semester=1, date_start=date(2026, 10, 1), date_end=date(2027, 1, 31)
        )
        activity = ApprenticeshipActivity.objects.create(
            apprenticeship=apprenticeship, sector=ScientificDisciplinarSector.objects.create(code="MED/45")
        )
        ActivityDepartment.objects.create(
            activity=activity, department=department, manager=User.objects.create_user(username="manager")
        )
        for obj in (department, self.site, self.organization):
            with transaction.atomic(), self.assertRaises(ProtectedError):
                obj.delete()
        self.assertTrue(Department.objects.filter(pk=department.pk).exists())



class OrganizationNestedInlineTests(TestCase):
    """The organization page shows the sites and, nested, their departments."""

    def test_add_site_and_department_from_the_organization_page(self):
        from accounts.models import User

        admin_user = User.objects.create_superuser(username="admin", password="x", email="a@example.org")
        self.client.force_login(admin_user)
        org_type = OrganizationType.objects.create(name="Hospital")
        organization = Organization.objects.create(name="AO Cosenza", organization_type=org_type)
        site = Site.objects.create(organization=organization, name="Main", address="Via X", city="Cosenza")
        url = f"/admin/structures/organization/{organization.pk}/change/"

        self.assertContains(self.client.get(url), 'name="sites-0-departments-TOTAL_FORMS"')

        response = self.client.post(url, {
            "name": organization.name, "acronym": "", "organization_type": org_type.pk, "is_active": "on",
            "tax_code": "", "vat_number": "", "email": "", "pec": "", "phone": "", "website": "", "notes": "",
            "sites-TOTAL_FORMS": 1, "sites-INITIAL_FORMS": 1, "sites-MIN_NUM_FORMS": 0, "sites-MAX_NUM_FORMS": 1000,
            "sites-0-id": site.pk, "sites-0-organization": organization.pk, "sites-0-name": "Main",
            "sites-0-address": "Via X", "sites-0-postal_code": "", "sites-0-city": "Cosenza",
            "sites-0-province": "", "sites-0-is_active": "on",
            "sites-0-departments-TOTAL_FORMS": 1, "sites-0-departments-INITIAL_FORMS": 0,
            "sites-0-departments-MIN_NUM_FORMS": 0, "sites-0-departments-MAX_NUM_FORMS": 1000,
            "sites-0-departments-0-name": "Cardiologia", "sites-0-departments-0-code": "",
            "sites-0-departments-0-email": "", "sites-0-departments-0-phone": "",
            "sites-0-departments-0-is_active": "on",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list(site.departments.values_list("name", flat=True)), ["Cardiologia"])

    @override_settings(LANGUAGE_CODE="en-us")
    def test_admin_rejects_two_headquarters_in_the_same_save(self):
        from accounts.models import User

        self.client.force_login(User.objects.create_superuser(username="admin", password="x", email="a@example.org"))
        org_type = OrganizationType.objects.create(name="Hospital")
        organization = Organization.objects.create(name="AO Cosenza", organization_type=org_type)
        url = f"/admin/structures/organization/{organization.pk}/change/"
        data = {
            "name": organization.name, "acronym": "", "organization_type": org_type.pk, "is_active": "on",
            "tax_code": "", "vat_number": "", "email": "", "pec": "", "phone": "", "website": "", "notes": "",
            "sites-TOTAL_FORMS": 2, "sites-INITIAL_FORMS": 0, "sites-MIN_NUM_FORMS": 0, "sites-MAX_NUM_FORMS": 1000,
        }
        for i in range(2):
            data.update({
                f"sites-{i}-organization": organization.pk, f"sites-{i}-name": f"Site {i}",
                f"sites-{i}-is_headquarters": "on", f"sites-{i}-address": "Via X", f"sites-{i}-postal_code": "",
                f"sites-{i}-city": "Cosenza", f"sites-{i}-province": "", f"sites-{i}-is_active": "on",
                f"sites-{i}-departments-TOTAL_FORMS": 0, f"sites-{i}-departments-INITIAL_FORMS": 0,
                f"sites-{i}-departments-MIN_NUM_FORMS": 0, f"sites-{i}-departments-MAX_NUM_FORMS": 1000,
            })
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This organization already has a headquarters.")
        self.assertFalse(organization.sites.exists())
