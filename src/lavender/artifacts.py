"""Reserved task state is never a deliverable, even with broad write globs."""

import ntpath

INTERNAL_DIRS = frozenset({".lavender-cli-tmp", ".failed_runs"})


def internal_path(path: str) -> bool:
    # Recognize Windows separators, case, ADS and trailing dot/space aliases on
    # every platform, including old result/manifest data read on another host.
    drive, tail = ntpath.splitdrive(path)
    if drive and not tail.startswith(("/", "\\")):
        return True  # Drive-relative artifacts depend on hidden per-drive cwd.
    return any(part.split(":", 1)[0].rstrip(" .").casefold() in INTERNAL_DIRS
               for part in tail.replace("\\", "/").split("/"))


def public_artifacts(paths: list[str]) -> list[str]:
    return [path for path in paths if not internal_path(path)]
