"""
Database configuration from environment variables.

The code uses only portable Django features (no conditional constraints, no
date conversions in the database), so the same code runs on SQLite,
PostgreSQL and MariaDB/MySQL: only these variables change.

Variables:
    DB_ENGINE    "sqlite" (default), "postgresql" or "mysql" (also for
                 MariaDB); a full backend path such as
                 "django.db.backends.postgresql" is accepted too.
    DB_NAME      Database name (SQLite: file path, default db.sqlite3).
    DB_USER, DB_PASSWORD, DB_HOST, DB_PORT
                 Connection data (ignored by SQLite).
    DB_CONN_MAX_AGE
                 Seconds a connection is kept open (default 60, 0 = close
                 after each request).

Drivers (optional dependencies in pyproject.toml):
    PostgreSQL: psycopg   (uv sync --extra postgresql)
    MariaDB:    mysqlclient (uv sync --extra mysql; needs the client
                development headers, e.g. libmariadb-dev and pkg-config)
"""

ENGINES = {
    "sqlite": "django.db.backends.sqlite3",
    "sqlite3": "django.db.backends.sqlite3",
    "postgresql": "django.db.backends.postgresql",
    "postgres": "django.db.backends.postgresql",
    "mysql": "django.db.backends.mysql",
    "mariadb": "django.db.backends.mysql",
}


def build_databases(env, base_dir):
    """
    Builds the DATABASES setting.

    Args:
        env: A mapping of environment variables (usually os.environ).
        base_dir: The project directory, for the default SQLite file.

    Returns:
        The DATABASES dict.

    Raises:
        ValueError: If DB_ENGINE is unknown.
    """
    def get(key, default=""):
        """Value of a variable; empty or missing means the default."""
        value = (env.get(key) or "").strip()
        return value if value else default

    name = get("DB_ENGINE", "sqlite").lower()
    engine = ENGINES.get(name, name if name.startswith("django.db.backends.") else None)
    if engine is None:
        raise ValueError(f"Unknown DB_ENGINE {name!r}: use one of {', '.join(sorted(ENGINES))}.")

    if engine == "django.db.backends.sqlite3":
        return {
            "default": {
                "ENGINE": engine,
                "NAME": get("DB_NAME") or base_dir / "db.sqlite3",
            }
        }

    database = {
        "ENGINE": engine,
        "NAME": get("DB_NAME", "gestionetirocini"),
        "USER": get("DB_USER", ""),
        "PASSWORD": get("DB_PASSWORD", ""),
        "HOST": get("DB_HOST", "localhost"),
        "PORT": get("DB_PORT", ""),
        "CONN_MAX_AGE": int(get("DB_CONN_MAX_AGE", "60")),
        "CONN_HEALTH_CHECKS": True,
    }
    if engine == "django.db.backends.mysql":
        database["OPTIONS"] = {
            # Full Unicode (emoji too in the diary) and strict mode, so that
            # too long or invalid values are errors instead of being truncated.
            "charset": "utf8mb4",
            "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
        }
        # Test database with the same charset and a collation that ignores case,
        # like the production one should be.
        database["TEST"] = {"CHARSET": "utf8mb4", "COLLATION": "utf8mb4_unicode_ci"}
    return {"default": database}
