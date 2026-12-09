"""Run the smoke checks against an in-process server.

Hermetic: ephemeral port, temporary database, no long-running process to fight
over. Also the quickest way to see a red/green result after a change.

    python scripts/selfcheck.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import threading

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "scripts"))

workspace = pathlib.Path(tempfile.mkdtemp(prefix="mealplanner-"))
os.environ["MEALPLANNER_DB"] = str(workspace / "meals.db")
os.environ["MEALPLANNER_CONFIG"] = str(workspace / "config.toml")

import server  # noqa: E402
import smoke  # noqa: E402


def main() -> int:
    config = server.load_config()
    app = server.App(config)
    server.Handler.app = app
    server.Handler.log_message = lambda *args, **kwargs: None

    httpd = server.Server(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    app.start_backups()
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    smoke.BASE = f"http://127.0.0.1:{port}"
    print(f"selfcheck on port {port}, database {config.database}")
    try:
        return smoke.main()
    finally:
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
