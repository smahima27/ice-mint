"""Verify a Docker restart and HTTP recovery against one monotonic deadline."""

import subprocess
import sys
import time


def inspect_container(container, timeout):
    return subprocess.check_output([
        "docker", "inspect", "--format",
        "{{.State.Running}} {{.RestartCount}} {{.State.StartedAt}}", container,
    ], text=True, timeout=timeout).split()


def check_recovery(container, base):
    _, count, started = inspect_container(container, 5)
    deadline = time.monotonic() + 10

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise SystemExit("Docker restart and HTTP recovery exceeded 10s")
        return seconds

    curl = ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}"]
    crash = subprocess.run(curl + ["-X", "POST", base + "/crash"],
                           stdout=subprocess.PIPE, text=True, timeout=3)
    # An immediate process exit can close or reset the connection.
    if crash.returncode not in (52, 56) and (crash.returncode or not crash.stdout.startswith("2")):
        raise SystemExit(f"Crash failed (curl {crash.returncode}, HTTP {crash.stdout})")

    while True:
        running, current, new_start = inspect_container(container, remaining())
        if running == "true" and int(current) > int(count) and new_start != started:
            health = subprocess.run(curl + ["--max-time", "1", base + "/healthz"],
                                    stdout=subprocess.PIPE, text=True, timeout=remaining())
            if health.returncode == 0 and health.stdout == "200":
                print(f"Restart and HTTP recovery took {10 - remaining():.2f}s")
                return
        time.sleep(min(0.2, remaining()))


if __name__ == "__main__":
    try:
        check_recovery(*sys.argv[1:])
    except subprocess.TimeoutExpired as exc:
        raise SystemExit(f"Timed out during recovery check: {exc}") from exc
