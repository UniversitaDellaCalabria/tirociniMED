"""
SAML2 Service Provider configuration (djangosaml2), read from a file outside
the code: saml/settings.py in the project root, or the path in the
SAML_SETTINGS_FILE environment variable. With Docker the saml/ folder is
mounted in the web container, so it can be changed without a new image
(uWSGI reloads when the file changes, see docker/web/uwsgi.ini).

Example of the file: docker/saml/settings.py.example.
"""

import runpy


def load_saml_settings(path):
    """
    Reads the SAML settings file.

    The file is plain Python, like a settings module: only its UPPERCASE
    names (SAML_CONFIG, SAML_ATTRIBUTE_MAPPING, ...) are returned.

    Args:
        path: A pathlib.Path of the file.

    Returns:
        A dict {setting name: value}.
    """
    namespace = runpy.run_path(str(path))
    return {name: value for name, value in namespace.items() if name.isupper()}


def enable_saml(settings, path):
    """
    Turns the SAML login on in a settings namespace.

    Adds djangosaml2 (app, session middleware, authentication backend), loads
    the settings file and makes the SAML login the login page. The local
    login (ModelBackend) stays enabled: it also serves /admin/login/.

    Args:
        settings: The globals() dict of the settings module.
        path: A pathlib.Path of the SAML settings file.

    Returns:
        None.
    """
    settings.update(load_saml_settings(path))
    settings["INSTALLED_APPS"] = [*settings["INSTALLED_APPS"], "djangosaml2"]
    settings["MIDDLEWARE"] = [*settings["MIDDLEWARE"], "djangosaml2.middleware.SamlSessionMiddleware"]
    settings["AUTHENTICATION_BACKENDS"] = [
        "django.contrib.auth.backends.ModelBackend",
        "djangosaml2.backends.Saml2Backend",
    ]
    settings["LOGIN_URL"] = "saml2_login"
    settings["SAML_ENABLED"] = True
