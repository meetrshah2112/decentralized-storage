"""
Create backend/.env with fresh random secrets.

Run once per installation, before the first `manage.py` command:

    python setup_env.py

An existing .env is never overwritten, because losing
ENCRYPTION_MASTER_KEY makes stored files unreadable.
"""

import secrets
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"

# The key that used to be hardcoded in settings.py. It is public in the git
# history, so it is only ever used to READ file keys protected by older
# versions. `python manage.py rewrap_file_keys` migrates those keys away.
OLD_PUBLIC_SECRET_KEY = (
    "django-insecure--)j@==hc=xrkjy02i!miy4u4d+le1qq5d8$tv_4*#4#&#m@(8c"
)


def main():
    if ENV_FILE.exists():
        print(f"{ENV_FILE} already exists; nothing changed.")
        return 0

    has_existing_data = (BASE_DIR / "db.sqlite3").exists()
    legacy = OLD_PUBLIC_SECRET_KEY if has_existing_data else ""

    ENV_FILE.write_text(
        "\n".join(
            [
                "DJANGO_DEBUG=True",
                f"DJANGO_SECRET_KEY={secrets.token_urlsafe(50)}",
                "",
                "# Back this up. Files cannot be decrypted without it.",
                f"ENCRYPTION_MASTER_KEY={secrets.token_urlsafe(48)}",
                "",
                "# Comma-separated old secrets, used only to decrypt.",
                f"ENCRYPTION_LEGACY_SECRETS='{legacy}'",
                "",
                "# Comma-separated. With DEBUG on, localhost and this",
                "# computer's LAN addresses are allowed automatically.",
                "DJANGO_ALLOWED_HOSTS=",
                "DJANGO_CSRF_TRUSTED_ORIGINS=",
                "DJANGO_CORS_ALLOWED_ORIGINS=",
                "",
                "# PostgreSQL: postgres://USER:PASSWORD@HOST:5432/NAME  Empty: SQLite.",
                "DATABASE_URL=",
                "",
                "# Providers that keep a copy of each part of a file.",
                "REPLICATION_FACTOR=2",
                "",
                "# HTTPS. Create certificates with: python make_certs.py",
                "HTTPS_CERT_FILE=",
                "HTTPS_KEY_FILE=",
                "AGENT_CA_FILE=",
                "REQUIRE_HTTPS=False",
                "",
            ]
        ),
        encoding="utf-8",
    )

    print(f"Created {ENV_FILE}")

    if has_existing_data:
        print("Existing database found. After migrating, run:")
        print("    python manage.py rewrap_file_keys")

    return 0


if __name__ == "__main__":
    sys.exit(main())
