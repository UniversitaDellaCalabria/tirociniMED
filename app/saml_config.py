"""
Login configuration: local login (username and password) and SAML2 login
(djangosaml2), each switched on or off with an environment variable:

    SAML_ENABLED=1          SAML2 login, configured by the SAML settings file
                            (saml/settings.py, or SAML_SETTINGS_FILE). With
                            Docker the saml/ folder is mounted in the web
                            container and uWSGI reloads when the file changes.
    LOCAL_LOGIN_ENABLED=0   no login with password, on the site and on
                            /admin/login/ (both redirect to the SAML login);
                            sessions opened with a password stop being valid.

At least one of the two must be on. Example of the SAML settings file:
docker/saml/settings.py.example.
"""

import runpy

from django.core.exceptions import ImproperlyConfigured

LOCAL_BACKEND = "django.contrib.auth.backends.ModelBackend"
SAML_BACKEND = "djangosaml2.backends.Saml2Backend"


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


def configure_login(settings, saml_enabled, local_login_enabled, saml_file):
    """
    Sets the login settings in a settings namespace.

    With SAML: loads the SAML settings file, adds djangosaml2 (app, session
    middleware, backend) and makes the SAML login the login page. Without
    the local login the password backend is removed (Saml2Backend still
    checks permissions and is_staff, it extends ModelBackend).

    Args:
        settings: The globals() dict of the settings module.
        saml_enabled: True to enable the SAML2 login.
        local_login_enabled: True to keep the login with password.
        saml_file: A pathlib.Path of the SAML settings file.

    Returns:
        None.

    Raises:
        ImproperlyConfigured: If both logins are off, or SAML is on and its
            settings file does not exist.
    """
    if not saml_enabled and not local_login_enabled:
        raise ImproperlyConfigured(
            "SAML_ENABLED and LOCAL_LOGIN_ENABLED are both off: nobody could log in."
        )
    backends = []
    if local_login_enabled:
        backends.append(LOCAL_BACKEND)
    if saml_enabled:
        if not saml_file.is_file():
            raise ImproperlyConfigured(
                f"SAML_ENABLED is on but the SAML settings file {saml_file} does not exist."
            )
        # Defaults that the SAML settings file can override. Logout errors of
        # the IdP do not stop the logout: the local session is already closed.
        settings["SAML_IGNORE_LOGOUT_ERRORS"] = True
        settings.update(load_saml_settings(saml_file))
        settings["INSTALLED_APPS"] = [*settings["INSTALLED_APPS"], "djangosaml2"]
        settings["MIDDLEWARE"] = [*settings["MIDDLEWARE"], "djangosaml2.middleware.SamlSessionMiddleware"]
        backends.append(SAML_BACKEND)
        settings["LOGIN_URL"] = "saml2_login"
    settings["AUTHENTICATION_BACKENDS"] = backends
    settings["SAML_ENABLED"] = saml_enabled
    settings["LOCAL_LOGIN_ENABLED"] = local_login_enabled
