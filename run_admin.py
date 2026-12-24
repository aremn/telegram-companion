from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def main() -> None:
    app_path = Path(__file__).resolve().parent / "admin" / "app" / "streamlit_app.py"
    if not app_path.exists():
        raise FileNotFoundError(f"Streamlit app not found at {app_path}")

    env = os.environ.copy()
    port = env.get("STREAMLIT_PORT", "8501")

    command = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(app_path),
        "--server.address=127.0.0.1",  # Streamlit listens on every network interface by default
        "--server.headless=true",
        "--browser.gatherUsageStats=false",
        f"--server.port={port}",
    ]

    print(f"Launching admin panel at http://127.0.0.1:{port} (Ctrl+C to stop).")
    subprocess.run(command, check=True, env=env)


if __name__ == "__main__":
    main()
