"""Start API and UI together: python run.py. Stop both if either exits."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from dotenv import load_dotenv


def main():
    root = Path(__file__).resolve().parent
    load_dotenv(root / ".env")
    host = os.getenv("APP_HOST", "127.0.0.1")
    commands = [
        [sys.executable, "-m", "uvicorn", "main:app", "--host", host, "--port", "8000"],
        [sys.executable, "-m", "streamlit", "run", "streamlit_app.py", "--server.address", host,
         "--server.port", "8501", "--server.headless", "true", "--browser.gatherUsageStats", "false"],
    ]
    children = []

    def stop(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        for command in commands:
            children.append(subprocess.Popen(command, cwd=root))
        while all(child.poll() is None for child in children):
            time.sleep(0.5)
        return next((child.returncode or 1 for child in children if child.poll() is not None), 1)
    except KeyboardInterrupt:
        return 0
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    raise SystemExit(main())
