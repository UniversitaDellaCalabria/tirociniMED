from django.apps import AppConfig
from django.core.signals import setting_changed


def reset_template_cache(setting, **kwargs):
    """
    Clears the cached templates when FRONTEND_THEME changes (e.g. in tests with
    override_settings), so the templates of the new theme are loaded.
    """
    if setting != "FRONTEND_THEME":
        return
    from django.template import engines

    for engine in engines.all():
        for loader in getattr(engine, "engine", engine).template_loaders:
            if hasattr(loader, "reset"):
                loader.reset()


class CoreConfig(AppConfig):
    name = 'core'

    def ready(self):
        from . import checks  # noqa: F401 (registers the system checks)

        setting_changed.connect(reset_template_cache)
