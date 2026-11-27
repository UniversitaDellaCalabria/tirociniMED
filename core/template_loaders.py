"""
Frontend themes: each app keeps the templates of a theme in
templates/<theme>/..., e.g. booking/templates/dashboard/booking/student/dashboard.html.

ThemeLoader looks for "<FRONTEND_THEME>/<template name>" in the app template
directories; the standard app directories loader comes next in the list, so
everything that is not themed (admin, packages) is found as usual. Views and
templates always use the plain names (e.g. "base.html").
"""
from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation
from django.template import Origin
from django.template.loaders.app_directories import Loader as AppDirectoriesLoader
from django.utils._os import safe_join


class ThemeLoader(AppDirectoriesLoader):
    """App directories loader that looks inside the active theme folder."""

    def get_template_sources(self, template_name):
        """
        Yields the theme path of the template in each app templates directory.

        Args:
            template_name: The plain template name.

        Yields:
            Origin objects for <app>/templates/<theme>/<template_name>.
        """
        theme = settings.FRONTEND_THEME
        for template_dir in self.get_dirs():
            try:
                name = safe_join(template_dir, theme, template_name)
            except SuspiciousFileOperation:
                continue
            yield Origin(name=name, template_name=template_name, loader=self)
