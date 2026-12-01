import datetime

from django.core.checks import Error
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import path

from .checks import check_frontend_theme


class FrontendThemeTests(TestCase):
    """The frontend theme is chosen with the FRONTEND_THEME setting."""

    def test_bootstrap_italia_theme(self):
        with override_settings(FRONTEND_THEME="bootstrap_italia"):
            response = self.client.get("/login/")
        self.assertContains(response, "bootstrap-italia.min.css")
        self.assertNotContains(response, "tabler.min.css")
        self.assertContains(response, 'id="main-content"')

    def test_dashboard_theme(self):
        with override_settings(FRONTEND_THEME="dashboard"):
            response = self.client.get("/login/")
        self.assertContains(response, "vendor/tabler/tabler.min.css")
        self.assertContains(response, "dashboard/css/unical.css")
        self.assertNotContains(response, "bootstrap-italia.min.css")
        self.assertContains(response, 'id="main-content"')

    def test_switching_back_and_forth(self):
        # The template cache is cleared when the setting changes.
        for theme, marker in (("dashboard", "tabler"), ("bootstrap_italia", "bootstrap-italia"), ("dashboard", "tabler")):
            with override_settings(FRONTEND_THEME=theme):
                self.assertContains(self.client.get("/login/"), marker)


class FrontendThemeCheckTests(SimpleTestCase):
    def test_invalid_theme_is_reported(self):
        with override_settings(FRONTEND_THEME="unknown"):
            errors = check_frontend_theme(None)
        self.assertEqual([e.id for e in errors], ["core.E001"])
        self.assertIsInstance(errors[0], Error)

    def test_valid_themes(self):
        for theme in ("bootstrap_italia", "dashboard"):
            with override_settings(FRONTEND_THEME=theme):
                self.assertEqual(check_frontend_theme(None), [])


class UserStampTests(TestCase):
    """created_by / updated_by are always filled with the user of the request."""

    def setUp(self):
        from accounts.models import User
        from structures.models import OrganizationType

        self.admin = User.objects.create_superuser("admin", password="x", email="a@example.org")
        self.other_admin = User.objects.create_superuser("other", password="x", email="o@example.org")
        self.org_type = OrganizationType.objects.create(name="Hospital")

    def organization_data(self, name, **extra):
        data = {
            "name": name, "acronym": "", "organization_type": self.org_type.pk, "is_active": "on",
            "tax_code": "", "vat_number": "", "email": "", "pec": "", "phone": "", "website": "", "notes": "",
            "sites-TOTAL_FORMS": 1, "sites-INITIAL_FORMS": 0, "sites-MIN_NUM_FORMS": 0, "sites-MAX_NUM_FORMS": 1000,
            "sites-0-name": "Main", "sites-0-address": "Via X", "sites-0-postal_code": "", "sites-0-city": "Cosenza",
            "sites-0-province": "", "sites-0-is_active": "on",
            "sites-0-departments-TOTAL_FORMS": 1, "sites-0-departments-INITIAL_FORMS": 0,
            "sites-0-departments-MIN_NUM_FORMS": 0, "sites-0-departments-MAX_NUM_FORMS": 1000,
            "sites-0-departments-0-name": "Cardiologia", "sites-0-departments-0-code": "",
            "sites-0-departments-0-email": "", "sites-0-departments-0-phone": "",
            "sites-0-departments-0-is_active": "on",
        }
        data.update(extra)
        return data

    def test_admin_with_nested_inlines(self):
        from structures.models import Department, Organization, Site

        self.client.force_login(self.admin)
        response = self.client.post("/admin/structures/organization/add/", self.organization_data("AO Cosenza"))
        self.assertEqual(response.status_code, 302)
        for obj in (Organization.objects.get(), Site.objects.get(), Department.objects.get()):
            self.assertEqual((obj.created_by, obj.updated_by), (self.admin, self.admin), obj)

        # Another user changes the organization: only updated_by changes.
        organization = Organization.objects.get()
        self.client.force_login(self.other_admin)
        self.client.post(f"/admin/structures/organization/{organization.pk}/change/", {
            "name": "AO Cosenza (renamed)", "acronym": "", "organization_type": self.org_type.pk, "is_active": "on",
            "tax_code": "", "vat_number": "", "email": "", "pec": "", "phone": "", "website": "", "notes": "",
            "sites-TOTAL_FORMS": 0, "sites-INITIAL_FORMS": 0, "sites-MIN_NUM_FORMS": 0, "sites-MAX_NUM_FORMS": 1000,
        })
        organization.refresh_from_db()
        self.assertEqual((organization.created_by, organization.updated_by), (self.admin, self.other_admin))

    def test_outside_a_request_the_code_decides(self):
        from structures.models import Organization

        organization = Organization.objects.create(name="No request", organization_type=self.org_type)
        self.assertIsNone(organization.created_by)
        organization.updated_by = self.admin
        organization.save()
        organization.refresh_from_db()
        self.assertEqual(organization.updated_by, self.admin)


class LocalDayTests(SimpleTestCase):
    """core.dates: local days become UTC bounds, also when the clock changes."""

    def test_day_length_on_clock_changes(self):
        from core.dates import local_day_range

        for day, hours in ((datetime.date(2026, 3, 29), 23), (datetime.date(2026, 10, 25), 25), (datetime.date(2026, 6, 1), 24)):
            start, end = local_day_range(day, day)
            # In UTC: subtracting datetimes of the same zone ignores the offset change.
            utc = datetime.timezone.utc
            self.assertEqual(end.astimezone(utc) - start.astimezone(utc), datetime.timedelta(hours=hours), day)

    def test_filter_kwargs(self):
        from core.dates import local_day_filter

        self.assertEqual(local_day_filter("date_start"), {})
        filters = local_day_filter("date_start", datetime.date(2026, 1, 10), datetime.date(2026, 1, 10))
        self.assertEqual(set(filters), {"date_start__gte", "date_start__lt"})
        # 00:00 in Rome (UTC+1 in winter) is 23:00 UTC of the day before.
        self.assertEqual(
            filters["date_start__gte"].astimezone(datetime.timezone.utc),
            datetime.datetime(2026, 1, 9, 23, 0, tzinfo=datetime.timezone.utc),
        )


class DatabaseConfigTests(SimpleTestCase):
    """app.database_config: DATABASES from the DB_* environment variables."""

    def test_sqlite_by_default(self):
        from pathlib import Path

        from app.database_config import build_databases

        default = build_databases({}, Path("/srv/app"))["default"]
        self.assertEqual(default["ENGINE"], "django.db.backends.sqlite3")
        self.assertEqual(default["NAME"], Path("/srv/app/db.sqlite3"))

    def test_postgresql_and_mariadb(self):
        from pathlib import Path

        from app.database_config import build_databases

        env = {"DB_ENGINE": "postgresql", "DB_NAME": "tirocini", "DB_USER": "u", "DB_PASSWORD": "p", "DB_HOST": "db"}
        default = build_databases(env, Path("."))["default"]
        self.assertEqual(default["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual((default["NAME"], default["HOST"]), ("tirocini", "db"))
        self.assertNotIn("OPTIONS", default)

        default = build_databases({**env, "DB_ENGINE": "mariadb"}, Path("."))["default"]
        self.assertEqual(default["ENGINE"], "django.db.backends.mysql")
        self.assertEqual(default["OPTIONS"]["charset"], "utf8mb4")

    def test_empty_values_mean_the_defaults(self):
        """Empty lines of .env.example ("DB_ENGINE=") use the defaults."""
        from pathlib import Path

        from app.database_config import build_databases

        empty = {"DB_ENGINE": "", "DB_NAME": "", "DB_CONN_MAX_AGE": ""}
        self.assertEqual(build_databases(empty, Path("/srv"))["default"]["NAME"], Path("/srv/db.sqlite3"))
        default = build_databases({**empty, "DB_ENGINE": "mariadb"}, Path("/srv"))["default"]
        self.assertEqual((default["NAME"], default["HOST"], default["CONN_MAX_AGE"]), ("gestionetirocini", "localhost", 60))

    def test_unknown_engine(self):
        from pathlib import Path

        from app.database_config import build_databases

        with self.assertRaises(ValueError):
            build_databases({"DB_ENGINE": "oracle"}, Path("."))


def _failing_view(request):
    raise RuntimeError("boom")


# URLs of ErrorEmailTests (ROOT_URLCONF="core.tests").
urlpatterns = [
    path("errore/", _failing_view),
]


@override_settings(ROOT_URLCONF="core.tests", DEBUG=False, ADMINS=["admin@example.org"])
class ErrorEmailTests(TestCase):
    """Server errors are emailed to the ADMINS with the reduced report."""

    def test_500_is_emailed_without_request_data(self):
        from django.core import mail

        from accounts.models import User

        user = User.objects.create_user(username="RSSMRA80A01D086X", first_name="Mario", last_name="Rossi")
        self.client.raise_request_exception = False
        self.client.force_login(user)
        response = self.client.post("/errore/?cerca=Rossi", {"text": "diario segreto"})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["admin@example.org"])
        self.assertIn("Request: POST /errore/", message.body)
        self.assertIn(f"User: User#{user.pk}", message.body)
        self.assertIn("RuntimeError: boom", message.body)
        for personal in ("Rossi", "Mario", "RSSMRA80A01D086X", "diario segreto"):
            self.assertNotIn(personal, message.body + message.subject)

    @override_settings(ADMINS=[])
    def test_nothing_sent_without_admins(self):
        from django.core import mail

        self.client.raise_request_exception = False
        self.assertEqual(self.client.get("/errore/").status_code, 500)
        self.assertEqual(mail.outbox, [])


class SamlConfigTests(SimpleTestCase):
    """app.saml_config: SAML_ENABLED and LOCAL_LOGIN_ENABLED."""

    def write_settings(self, text):
        import tempfile
        from pathlib import Path

        folder = Path(tempfile.mkdtemp())
        path = folder / "settings.py"
        path.write_text(text)
        return path

    def namespace(self):
        return {"INSTALLED_APPS": ["booking"], "MIDDLEWARE": ["m"], "LOGIN_URL": "login"}

    def test_only_uppercase_names_are_loaded(self):
        from app.saml_config import load_saml_settings

        path = self.write_settings("import os\nhelper = 1\nSAML_CONFIG = {'entityid': 'x'}\n")
        self.assertEqual(load_saml_settings(path), {"SAML_CONFIG": {"entityid": "x"}})

    def test_local_login_only(self):
        from pathlib import Path

        from app.saml_config import LOCAL_BACKEND, configure_login

        namespace = self.namespace()
        configure_login(namespace, saml_enabled=False, local_login_enabled=True, saml_file=Path("/missing"))
        self.assertEqual(namespace["AUTHENTICATION_BACKENDS"], [LOCAL_BACKEND])
        self.assertEqual(namespace["INSTALLED_APPS"], ["booking"])
        self.assertEqual(namespace["LOGIN_URL"], "login")
        self.assertFalse(namespace["SAML_ENABLED"])

    def test_saml_and_local_login(self):
        from app.saml_config import LOCAL_BACKEND, SAML_BACKEND, configure_login

        path = self.write_settings("SAML_CREATE_UNKNOWN_USER = False\n")
        namespace = self.namespace()
        configure_login(namespace, saml_enabled=True, local_login_enabled=True, saml_file=path)
        self.assertTrue(namespace["SAML_ENABLED"])
        self.assertIs(namespace["SAML_CREATE_UNKNOWN_USER"], False)
        self.assertEqual(namespace["INSTALLED_APPS"], ["booking", "djangosaml2"])
        self.assertEqual(namespace["MIDDLEWARE"][-1], "djangosaml2.middleware.SamlSessionMiddleware")
        self.assertEqual(namespace["LOGIN_URL"], "saml2_login")
        self.assertEqual(namespace["AUTHENTICATION_BACKENDS"], [LOCAL_BACKEND, SAML_BACKEND])

    def test_saml_only(self):
        from app.saml_config import SAML_BACKEND, configure_login

        namespace = self.namespace()
        configure_login(namespace, saml_enabled=True, local_login_enabled=False, saml_file=self.write_settings(""))
        self.assertEqual(namespace["AUTHENTICATION_BACKENDS"], [SAML_BACKEND])
        self.assertFalse(namespace["LOCAL_LOGIN_ENABLED"])

    def test_invalid_combinations(self):
        from pathlib import Path

        from django.core.exceptions import ImproperlyConfigured

        from app.saml_config import configure_login

        with self.assertRaisesMessage(ImproperlyConfigured, "nobody could log in"):
            configure_login(self.namespace(), saml_enabled=False, local_login_enabled=False, saml_file=Path("/x"))
        with self.assertRaisesMessage(ImproperlyConfigured, "does not exist"):
            configure_login(self.namespace(), saml_enabled=True, local_login_enabled=True, saml_file=Path("/missing"))

    def test_example_file_is_valid(self):
        """The example in docker/saml/ loads (needs the saml extra installed)."""
        from django.conf import settings

        from app.saml_config import load_saml_settings

        values = load_saml_settings(settings.BASE_DIR / "docker" / "saml" / "settings.py.example")
        self.assertIn("SAML_CONFIG", values)
        self.assertEqual(values["SAML_DJANGO_USER_MAIN_ATTRIBUTE"], "username")

    def test_tests_use_the_local_login(self):
        from django.conf import settings

        self.assertFalse(settings.SAML_ENABLED)
        self.assertTrue(settings.LOCAL_LOGIN_ENABLED)


class SamlOnlyUrlsTests(SimpleTestCase):
    """With LOCAL_LOGIN_ENABLED off the site and admin login pages go to SAML."""

    def setUp(self):
        import importlib

        from django.urls import clear_url_caches

        import app.urls

        def reload_urls():
            clear_url_caches()
            importlib.reload(app.urls)

        overrides = override_settings(SAML_ENABLED=True, LOCAL_LOGIN_ENABLED=False)
        overrides.enable()
        self.addCleanup(reload_urls)
        self.addCleanup(overrides.disable)
        reload_urls()

    def test_login_pages_redirect_to_saml(self):
        response = self.client.get("/login/?next=/tutor/")
        self.assertRedirects(response, "/saml2/login/?next=/tutor/", fetch_redirect_response=False)
        response = self.client.get("/admin/login/?next=/admin/")
        self.assertRedirects(response, "/saml2/login/?next=/admin/", fetch_redirect_response=False)


class SessionSecurityTests(TestCase):
    """Session settings: ends at browser close, limited duration, safe cookies."""

    def test_session_cookie_without_expiry_and_limited_duration(self):
        from django.conf import settings

        from accounts.models import User

        User.objects.create_user(username="RSSMRA80A01D086X", password="pw-for-tests-123")
        response = self.client.post("/login/", {"username": "RSSMRA80A01D086X", "password": "pw-for-tests-123"})
        self.assertEqual(response.status_code, 302)
        cookie = response.cookies[settings.SESSION_COOKIE_NAME]
        # No expiry: the browser deletes it when it is closed.
        self.assertEqual(cookie["expires"], "")
        self.assertEqual(cookie["max-age"], "")
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        # The session in the database expires after SESSION_COOKIE_AGE.
        self.assertEqual(self.client.session.get_expiry_age(), settings.SESSION_COOKIE_AGE)
        self.assertEqual(settings.SESSION_COOKIE_AGE, 8 * 60 * 60)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)


class LogoutTests(TestCase):
    """Logout: local for password users, SAML Single Logout for SAML users."""

    def setUp(self):
        from accounts.models import User

        self.user = User.objects.create_user(username="RSSMRA80A01D086X")

    def test_local_logout(self):
        self.client.force_login(self.user)
        response = self.client.post("/logout/")
        self.assertRedirects(response, "/login/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_logout_needs_post(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/logout/").status_code, 405)

    def test_saml_user_goes_through_single_logout(self):
        import importlib

        from django.urls import clear_url_caches

        import app.urls
        from app.saml_config import LOCAL_BACKEND, SAML_BACKEND

        def reload_urls():
            clear_url_caches()
            importlib.reload(app.urls)

        overrides = override_settings(
            SAML_ENABLED=True, AUTHENTICATION_BACKENDS=[LOCAL_BACKEND, SAML_BACKEND]
        )
        overrides.enable()
        self.addCleanup(reload_urls)
        self.addCleanup(overrides.disable)
        reload_urls()

        self.client.force_login(self.user, backend=SAML_BACKEND)
        response = self.client.post("/logout/")
        self.assertRedirects(response, "/saml2/logout/", fetch_redirect_response=False)
        # A password user of the same site is logged out locally.
        self.client.force_login(self.user, backend=LOCAL_BACKEND)
        response = self.client.post("/logout/")
        self.assertRedirects(response, "/login/", fetch_redirect_response=False)

    def test_djangosaml2_logout_paths_reach_the_login(self):
        """djangosaml2 redirects to LOGOUT_REDIRECT_URL without resolving it."""
        from django.conf import settings
        from django.http import HttpResponseRedirect

        response = HttpResponseRedirect(getattr(settings, "LOGOUT_REDIRECT_URL", "/"))
        self.assertEqual(response["Location"], "/login/")

    def test_saml_logout_without_idp_session_goes_to_login(self):
        from unittest import mock

        from django.http import HttpResponseBadRequest
        from django.test import RequestFactory
        from djangosaml2.views import LogoutInitView

        from core.saml_views import SamlLogoutInitView

        request = RequestFactory().get("/saml2/logout/")
        with mock.patch.object(
            LogoutInitView, "get", return_value=HttpResponseBadRequest("You are not logged in any IdP/AA")
        ):
            response = SamlLogoutInitView().get(request)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/login/")


class LogFormatTests(TestCase):
    """core.log_format: users and their objects written with personal data."""

    def test_describe_user(self):
        from django.contrib.auth.models import AnonymousUser

        from accounts.models import User
        from core.log_format import describe_user

        user = User.objects.create_user(
            username="RSSMRA80A01D086X", first_name="Mario", last_name="Rossi", email="mario.rossi@unical.it"
        )
        self.assertEqual(describe_user(user), f"User#{user.pk} RSSMRA80A01D086X Rossi Mario <mario.rossi@unical.it>")
        other = User.objects.create_user(username="operatore", taxpayer_id="VRDLGI70A01D086Z")
        self.assertEqual(describe_user(other), f"User#{other.pk} operatore CF VRDLGI70A01D086Z")
        self.assertEqual(describe_user(AnonymousUser()), "anonymous")
        self.assertEqual(describe_user(None), "anonymous")

    def test_describe_texts_only_by_length(self):
        from core.log_format import describe

        self.assertEqual(describe("diario del giorno"), "<text, 17 chars>")
        self.assertEqual(describe(None), "None")
