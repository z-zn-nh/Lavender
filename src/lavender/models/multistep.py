"""Step table for multi-step Tasks (TASK-07a)."""

from __future__ import annotations

from functools import lru_cache
import re
import os
from typing import Self

from pydantic import Field, JsonValue, model_validator

from .common import Budget, Model

STEP_ID = r"^[a-z0-9][a-z0-9_-]{0,39}$"


def glob_prefix(pattern: str) -> str:
    """Literal directory prefix before the first wildcard segment."""
    parts = []
    for part in pattern.split("/"):
        if any(ch in part for ch in "*?["):
            break
        parts.append(part)
    else:
        return pattern  # a plain file path
    return "/".join(parts) + ("/" if parts else "")


def globs_overlap(a: str, b: str) -> bool:
    """Conservative: two globs overlap when one literal prefix contains the other."""
    pa, pb = glob_prefix(os.path.normcase(a).replace("\\", "/")), glob_prefix(os.path.normcase(b).replace("\\", "/"))
    return pa.startswith(pb) or pb.startswith(pa)


@lru_cache(maxsize=256)
def glob_regex(pattern: str) -> re.Pattern:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matches(path: str, globs: list[str]) -> bool:
    return any(glob_regex(os.path.normcase(pattern).replace("\\", "/")).match(os.path.normcase(path).replace("\\", "/")) for pattern in globs)


class Step(Model):
    id: str = Field(pattern=STEP_ID)
    goal: str = Field(min_length=1)
    role: str = "worker"
    depends_on: list[str] = Field(default_factory=list)
    write_globs: list[str] = Field(min_length=1)
    verify: list[list[str]] = Field(default_factory=list)
    budget: Budget | None = None

    @model_validator(mode="after")
    def check_globs(self) -> Self:
        for pattern in self.write_globs:
            if os.name == "nt" and any(
                part.endswith((".", " ")) or ":" in part or part == "."
                for part in pattern.split("/")
            ):
                raise ValueError(f"Windows path alias in write_globs: {pattern!r}")
            if (not pattern or pattern.startswith("/") or "\\" in pattern
                    or ".." in pattern.split("/") or re.match(r"^[A-Za-z]:", pattern)):
                raise ValueError(f"write_globs must be relative POSIX paths: {pattern!r}")
        return self


class MultiStepBrief(Model):
    steps: list[Step] = Field(min_length=1, max_length=20)
    source_message_ids: list[str] = Field(default_factory=list)
    extra: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_graph(self) -> Self:
        ids = [step.id for step in self.steps]
        if len(set(ids)) != len(ids):
            raise ValueError("step ids must be unique")
        known = set(ids)
        for step in self.steps:
            missing = set(step.depends_on) - known
            if missing:
                raise ValueError(f"step {step.id} depends on unknown steps {sorted(missing)}")
            if step.id in step.depends_on:
                raise ValueError(f"step {step.id} depends on itself")
        self.order()  # raises on cycles
        for i, a in enumerate(self.steps):
            for b in self.steps[i + 1:]:
                for ga in a.write_globs:
                    for gb in b.write_globs:
                        if globs_overlap(ga, gb):
                            raise ValueError(f"write_globs overlap: {a.id}:{ga} and {b.id}:{gb}")
        return self

    def order(self) -> list[str]:
        done: list[str] = []
        pending = {step.id: set(step.depends_on) for step in self.steps}
        while pending:
            ready = sorted(sid for sid, deps in pending.items() if deps <= set(done))
            if not ready:
                raise ValueError(f"dependency cycle among steps {sorted(pending)}")
            done.extend(ready)
            for sid in ready:
                del pending[sid]
        return done

    def step(self, step_id: str) -> Step:
        return next(step for step in self.steps if step.id == step_id)

