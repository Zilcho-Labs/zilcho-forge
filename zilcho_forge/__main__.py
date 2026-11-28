"""Container entry point: python -m zilcho_forge."""
import os
import sys
from collections.abc import Mapping

DEFAULT_PORT = 8787


def server_address(env: Mapping[str, str]) -> tuple[str, int]:
    raw = env.get("PORT", str(DEFAULT_PORT))
    try:
        port = int(str(raw).strip())
    except ValueError:
        raise ValueError(f"PORT must be a whole number from 1 to 65535 (got {raw!r}).") from None
    if not 1 <= port <= 65535:
        raise ValueError(f"PORT must be a whole number from 1 to 65535 (got {raw!r}).")
    return "0.0.0.0", port


_COMMANDS = """Commands:
  python -m zilcho_forge                      start Forge
  python -m zilcho_forge status               how many jobs are queued and running
  python -m zilcho_forge reset-super-admin    a new temporary password for the super admin"""


def command(words: list[str], env: Mapping[str, str]) -> int:
    """Console commands for whoever runs the server; none of them starts the app."""
    from .accounts import Accounts, AuthError
    from .config import load_settings
    from .db import Database

    if words not in (["status"], ["reset-super-admin"]):
        print(_COMMANDS)
        return 2
    folder = load_settings(env).config_dir
    store = folder / "forge.db"
    db = Database(store) if store.is_file() else None
    if words == ["status"]:
        for name in ("queued", "running"):
            print(f"{name}: {db.count_jobs(name) if db else 0}")
        return 0
    if db is None:
        print("There is no super admin yet. Open Forge to set one up.")
        return 1
    try:
        username, password = Accounts(db, folder).reset_super()
    except AuthError as e:
        print(e)
        return 1
    print(f"Username: {username}")
    print(f"Temporary password: {password}")
    print("It lasts 72 hours. Forge asks for a new one at the next sign-in.")
    return 0


def main() -> None:
    if sys.argv[1:]:
        sys.exit(command(sys.argv[1:], os.environ))
    import uvicorn

    from .config import load_settings
    from .main import create_app

    host, port = server_address(os.environ)
    app = create_app(load_settings(os.environ), start_workers=True)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
