"""Read complete commands appended to a Worker control file by Core."""

from collections.abc import Callable
import json
from pathlib import Path

CONTROL_PATH = ".lavender/pi-control.jsonl"


class ControlFile:
    def __init__(self, path: Callable[[], Path]):
        self._path = path
        try:
            self.offset = self._path().stat().st_size
        except FileNotFoundError:
            self.offset = 0

    def commands(self):
        try:
            stream = self._path().open("rb")
        except FileNotFoundError:
            return
        with stream:
            stream.seek(self.offset)
            while (line := stream.readline()).endswith(b"\n"):
                self.offset = stream.tell()
                try:
                    command = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(command, dict):
                    yield command
