import logging

from django.conf import settings
from django.contrib import auth
from django.contrib.auth import BACKEND_SESSION_KEY
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from app.saml_config import SAML_BACKEND
from core.log_format import describe_user

from booking.models import Enrollment
from booking.visibility import enrollment_q
from booking.tutor_views import is_tutor_user

logger = logging.getLogger(__name__)


@login_required
def home(request):
    """
    Sends the user to the page of their role.

    Students (users with an active enrollment) go to their apprenticeship,
    tutors and managers to their day page. A user with both roles reaches
    the other area from the main menu.

    Args:
        request: The current HttpRequest.

    Returns:
        A redirect to the student or tutor area, or a page saying the
        user has no role in the frontend.
    """
    if Enrollment.objects.filter(enrollment_q(), user=request.user).exists():
        return redirect("booking:student_home")
    if is_tutor_user(request.user):
        return redirect("tutor:day")
    logger.info("%s has no frontend role", describe_user(request.user))
    return render(request, "core/no_role.html")


@require_POST
def logout_view(request):
    """
    Logs the user out with the method they logged in with.

    Users logged in with SAML go through the SAML Single Logout
    (/saml2/logout/), which also closes the session on the IdP: otherwise the
    IdP would log them in again at the next login. The others are logged out
    locally. Both end on the login page (LOGOUT_REDIRECT_URL).

    Args:
        request: The current HttpRequest (POST, protected by CSRF).

    Returns:
        A redirect to the SAML logout or to the login page.
    """
    if settings.SAML_ENABLED and request.session.get(BACKEND_SESSION_KEY) == SAML_BACKEND:
        logger.info("%s: SAML logout", describe_user(request.user))
        return redirect("saml2_logout")
    if request.user.is_authenticated:
        logger.info("%s: local logout", describe_user(request.user))
    auth.logout(request)
    return redirect(settings.LOGOUT_REDIRECT_URL)

