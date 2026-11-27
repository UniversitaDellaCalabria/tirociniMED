"""URL configuration of the project."""
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from core.views import home

urlpatterns = [
    path("", home, name="home"),
    path("login/", auth_views.LoginView.as_view(redirect_authenticated_user=True), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("studente/", include("booking.urls")),
    path("tutor/", include("booking.tutor_urls")),
    path("responsabile/", include("booking.manager_urls")),
    path("admin/", admin.site.urls),
]
