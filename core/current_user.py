"""
The user of the request being handled, available to the models (e.g. to
fill created_by/updated_by in UserStampedModel.save) without passing it
around. A context variable keeps it separate between concurrent requests.
"""
from contextvars import ContextVar

_current_request = ContextVar("current_request", default=None)


def get_current_user():
    """
    Returns the authenticated user of the current request.

    Returns:
        The User, or None outside a request (e.g. scheduled commands) or
        for anonymous users.
    """
    request = _current_request.get()
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return user
    return None


class CurrentUserMiddleware:
    """Makes the request available to get_current_user while it is handled."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _current_request.set(request)
        try:
            return self.get_response(request)
        finally:
            _current_request.reset(token)
