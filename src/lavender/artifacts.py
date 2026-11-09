"""Reserved task state is never a deliverable, even with broad write globs."""

INTERNAL_DIRS = frozenset({".lavender-cli-tmp", ".failed_runs"})


def internal_path(path: str) -> bool:
    # Recognize Windows separators, case, ADS and trailing dot/space aliases on
    # every platform, including old result/manifest data read on another host.
    return any(part.split(":", 1)[0].rstrip(" .").casefold() in INTERNAL_DIRS
               for part in path.replace("\\", "/").split("/"))


def public_artifacts(paths: list[str]) -> list[str]:
    return [path for path in paths if not internal_path(path)]
