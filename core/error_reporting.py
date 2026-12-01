"""
Error report emailed to the ADMINS (django.utils.log.AdminEmailHandler).

Django's default report contains the local variables of every frame and the
request data (GET/POST parameters, cookies, headers), which may hold personal
data (names, diary text, search terms). Like the logs, this report keeps only
technical data: method and path without query string, the user as "User#id"
and the traceback without variables.
"""

import html
import traceback

from django.views.debug import ExceptionReporter


class MinimalExceptionReporter(ExceptionReporter):
    """ExceptionReporter without local variables and request data."""

    def get_traceback_text(self):
        """
        Returns the plain text report.

        Returns:
            The request line, the user id and the traceback.
        """
        lines = []
        request = self.request
        if request is not None:
            lines.append(f"Request: {request.method} {request.path}")
            user = getattr(request, "user", None)
            if user is not None and getattr(user, "is_authenticated", False):
                lines.append(f"User: User#{user.pk}")
            else:
                lines.append("User: anonymous")
            lines.append("")
        if self.exc_type is not None:
            lines.extend(
                line.rstrip("\n")
                for line in traceback.format_exception(self.exc_type, self.exc_value, self.tb)
            )
        elif self.exc_value:
            lines.append(str(self.exc_value))
        return "\n".join(lines) + "\n"

    def get_traceback_html(self):
        """
        Returns the same report as preformatted HTML.

        Returns:
            The escaped text report in a <pre> block.
        """
        return f"<pre>{html.escape(self.get_traceback_text())}</pre>"
