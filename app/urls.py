"""URL configuration of the project."""
from django.conf import settings
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView

from core.views import home, logout_view

if settings.LOCAL_LOGIN_ENABLED:
    login_view = auth_views.LoginView.as_view(redirect_authenticated_user=True)
else:
    # Only the SAML login: the login pages of the site and of the admin
    # redirect there, keeping ?next=.
    login_view = RedirectView.as_view(pattern_name="saml2_login", query_string=True)

urlpatterns = [
    path("", home, name="home"),
    path("login/", login_view, name="login"),
    # Local or SAML logout, depending on how the user logged in.
    path("logout/", logout_view, name="logout"),
    path("studente/", include("booking.urls")),
    path("tutor/", include("booking.tutor_urls")),
    path("responsabile/", include("booking.manager_urls")),
    # Before admin.site.urls, so that it replaces the admin login form.
    *([] if settings.LOCAL_LOGIN_ENABLED else [path("admin/login/", login_view)]),
    path("admin/", admin.site.urls),
]

# SAML2 login, metadata and logout (see app.saml_config).
if settings.SAML_ENABLED:
    from core.saml_views import SamlLogoutInitView

    urlpatterns += [
        # Before djangosaml2.urls: replaces its logout view (same URL and name).
        path("saml2/logout/", SamlLogoutInitView.as_view(), name="saml2_logout"),
        path("saml2/", include("djangosaml2.urls")),
    ]
