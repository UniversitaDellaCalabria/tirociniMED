from booking.models import Enrollment
from booking.visibility import enrollment_q
from booking.manager_views import is_manager_user
from booking.tutor_views import is_tutor_user


def roles(request):
    """
    Tells the templates which frontend areas the user can open.

    Args:
        request: The current HttpRequest.

    Returns:
        A dict with has_student_area, has_tutor_area and has_manager_area
        (evaluated lazily).
    """
    user = request.user
    if not user.is_authenticated:
        return {"has_student_area": False, "has_tutor_area": False, "has_manager_area": False}
    return {
        "has_student_area": lambda: Enrollment.objects.filter(enrollment_q(), user=user).exists(),
        "has_tutor_area": lambda: is_tutor_user(user),
        "has_manager_area": lambda: is_manager_user(user),
    }
