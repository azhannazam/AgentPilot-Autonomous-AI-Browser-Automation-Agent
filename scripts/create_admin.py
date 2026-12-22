"""Create a user from the command line (alternative to the first-run setup screen).

Usage (from backend/):  python ../scripts/create_admin.py <username> <role> [display name]
The password is read interactively and never echoed.
"""

from __future__ import annotations

import getpass
import sys

from app.config import get_settings
from app.db import init_db
from app.models import User
from app.security import hash_password
from app.services import audit
from app.timeutil import now_iso


def main() -> int:
    if len(sys.argv) < 3 or sys.argv[2] not in ("admin", "operator", "viewer"):
        print(__doc__)
        return 2
    username, role = sys.argv[1], sys.argv[2]
    display = " ".join(sys.argv[3:]) or username
    password = getpass.getpass("Password (10+ characters): ")
    db = init_db(get_settings().database_url)

    def _c(s):  # type: ignore[no-untyped-def]
        u = User(username=username, display_name=display, password_hash=hash_password(password), role=role,
                 created_at=now_iso())
        s.add(u)
        s.flush()
        audit.record(s, action="USER_CREATED", entity_type="user", entity_id=u.id, actor_type="SYSTEM",
                     detail={"username": username, "role": role, "via": "cli"})
        return u.id

    print(f"Created user {username} (id {db.run(_c)}, role {role}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
