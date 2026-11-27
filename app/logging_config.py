"""
Logging configuration of the project, built by a function so that a local
settings file can rebuild it with different options, e.g. in production
under uWSGI (which collects stdout/stderr):

    from app.logging_config import build_logging
    LOGGING = build_logging(level="INFO", to_file=False)

Logs never contain personal data: objects are written as "Model#id".
"""

# Project apps whose loggers are configured.
PROJECT_APPS = ("booking", "apprenticeship", "structures", "core", "accounts")


def build_logging(level="INFO", to_file=True, log_dir=None, testing=False):
    """
    Builds the LOGGING setting.

    Args:
        level: Level of the project loggers (DEBUG, INFO, WARNING, ...).
        to_file: If True, also write to a rotating file in log_dir.
        log_dir: Directory of the log file (a pathlib.Path), required if to_file.
        testing: If True, the console shows only critical messages and the
            file is test.log (tests trigger many refusals on purpose).

    Returns:
        The dict for the LOGGING setting.
    """
    handlers = {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
            "level": "CRITICAL" if testing else level,
        },
    }
    if to_file:
        log_dir.mkdir(exist_ok=True)
        handlers["file"] = {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": log_dir / ("test.log" if testing else "gestionetirocini.log"),
            "maxBytes": 5 * 1024 * 1024,
            "backupCount": 10,
            "encoding": "utf-8",
            "formatter": "verbose",
            "level": level,
        }
    names = list(handlers)
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "verbose": {
                "format": "{asctime} {levelname} {name} [{process}] {message}",
                "style": "{",
            },
        },
        "handlers": handlers,
        "loggers": {
            **{app: {"handlers": names, "level": level, "propagate": False} for app in PROJECT_APPS},
            "django": {"handlers": names, "level": "INFO", "propagate": False},
        },
    }
