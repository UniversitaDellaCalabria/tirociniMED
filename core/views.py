import logging

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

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
    logger.info("User#%s has no frontend role", request.user.pk)
    return render(request, "core/no_role.html")
