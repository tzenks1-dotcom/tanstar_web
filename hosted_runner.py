"""Run the web service and its background jobs on one persistent host."""
import os
import signal
import subprocess
import sys
import time


def main():
    port = os.environ.get("PORT", "8000")
    commands = [
        [sys.executable, "-m", "flask", "--app", "app", "reminder-worker"],
        [sys.executable, "-m", "flask", "--app", "app", "connected-worker"],
        [sys.executable, "-m", "flask", "--app", "app", "search-alerts-worker"],
        [sys.executable, "-m", "gunicorn", "--worker-class", "gthread", "--threads", "100",
         "-w", "1", "--bind", "0.0.0.0:" + port, "app:app"],
    ]
    children = []
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        subprocess.run([sys.executable, "-c", "import app"], check=True)
        for command in commands:
            children.append(subprocess.Popen(command))
        while not stopping:
            if any(child.poll() is not None for child in children):
                return 1
            time.sleep(1)
        return 0
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    sys.exit(main())
