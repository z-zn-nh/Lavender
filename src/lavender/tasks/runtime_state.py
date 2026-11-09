"""Best-effort disposal after the owning CLI process tree has stopped.

Standard library only: codex_state also loads this file by absolute path under -I.
"""

import logging
import os
from pathlib import Path
import shutil
import stat

TEMP_DIR = ".lavender-cli-tmp"


def cleanup_cli_state(workspace: Path) -> bool:
    workspace = workspace.absolute()
    try:
        # A stopped worker may have left links. Never traverse workspace aliases;
        # shutil.rmtree itself unlinks nested symlinks/junctions without following.
        for part in [*reversed(workspace.parents), workspace]:
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise OSError("workspace alias")
        target = workspace / TEMP_DIR
        if not target.exists() and not target.is_symlink():
            return True
        # Extended-length paths need no registry setting and cover CLI cache trees.
        path = str(target)
        if os.name == "nt" and not path.startswith("\\\\?\\"):
            path = "\\\\?\\" + path
        info = target.lstat()
        if stat.S_ISLNK(info.st_mode):
            os.unlink(path)
        elif getattr(info, "st_file_attributes", 0) & 0x400:
            os.rmdir(path)
        elif stat.S_ISDIR(info.st_mode):
            shutil.rmtree(path)
        else:
            os.unlink(path)
        return True
    except OSError:
        # No exception text: paths can contain sensitive CLI output. The core
        # retries after Job drain if helper cleanup raced an open descendant file.
        logging.getLogger(__name__).warning("CLI state cleanup incomplete; task-local state may remain")
        return False
