from django.conf import settings
from django.core.checks import Error, register

# Frontend themes available (see core.template_loaders).
FRONTEND_THEMES = ("bootstrap_italia", "dashboard")


@register()
def check_frontend_theme(app_configs, **kwargs):
    """
    Checks that FRONTEND_THEME is one of the available themes.

    Returns:
        A list with an Error if the theme is not valid.
    """
    theme = getattr(settings, "FRONTEND_THEME", None)
    if theme not in FRONTEND_THEMES:
        return [
            Error(
                f"FRONTEND_THEME must be one of {', '.join(FRONTEND_THEMES)} (got {theme!r}).",
                id="core.E001",
            )
        ]
    return []
