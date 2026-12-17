"""Create a Windows service process without inheriting the manager's pipes."""
import base64
import json
import subprocess
import sys


def main():
    spec = json.loads(base64.b64decode(sys.stdin.buffer.readline(), validate=False))
    options = {"close_fds": True}
    if spec["visible"]:
        options["creationflags"] = subprocess.CREATE_NEW_CONSOLE
    else:
        options.update(creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    child = subprocess.Popen([spec["exe"], *spec["argv"]], **options)
    print(child.pid)


if __name__ == "__main__":
    main()
