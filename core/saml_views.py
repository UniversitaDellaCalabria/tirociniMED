"""
SAML views that replace the djangosaml2 ones (imported only when SAML is on).
"""

import logging

from django.conf import settings
from django.shortcuts import redirect
from djangosaml2.views import LogoutInitView

logger = logging.getLogger(__name__)


class SamlLogoutInitView(LogoutInitView):
    """
    djangosaml2 logout, without its bare error pages.

    When the IdP no longer has a session for the user, djangosaml2 answers
    "400 You are not logged in any IdP/AA" although the local session is
    already closed: the user goes to the logged out page instead.
    """

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        if response.status_code == 400:
            logger.info("SAML logout: no IdP session, local logout only")
            return redirect(settings.LOGOUT_REDIRECT_URL)
        return response
