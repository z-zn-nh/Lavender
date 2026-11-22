"""Bounded, clock-free loop detection for a single Router turn."""

from collections import deque
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from itertools import islice, takewhile
from json import JSONEncoder

from lavender import constants


class StopReason(str, Enum):
    REPEATED_CALL = "repeated_call"
    REPEATED_ERROR = "repeated_error"
    OSCILLATION = "oscillation"
    SEVERE_DENIAL = "repeated_severe_denial"
    CALL_LIMIT = "call_limit"


class TurnAborted(Exception):
    """Only a fixed reason code leaves the detector, never observed input."""

    def __init__(self, reason: StopReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


_ENCODER = JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def fingerprint(value) -> bytes:
    """Compare canonical JSON without keeping raw content or clipping into collisions."""
    digest = sha256()
    for chunk in _ENCODER.iterencode(value):
        digest.update(chunk.encode("ascii"))
    return digest.digest()


@dataclass(frozen=True)
class Observation:
    call: bytes
    state: bytes | None = None
    error: bytes | None = None
    severe_kind: str | None = None

    def same_step(self, other: "Observation") -> bool:
        # Changing error text alone does not make a failed call progress.
        return self.call == other.call and (
            (self.error is not None and other.error is not None)
            or (self.state is not None and self.state == other.state)
        )


class TurnWatchdog:
    def __init__(self) -> None:
        self._calls = 0
        self._response = 0
        self._recent: deque[tuple[int, Observation]] = deque(maxlen=constants.ROUTER_WATCHDOG_CALL_LIMIT)

    def before_call(self, name: str, arguments: dict) -> bytes:
        if self._calls >= constants.ROUTER_WATCHDOG_CALL_LIMIT:
            raise TurnAborted(StopReason.CALL_LIMIT)
        self._calls += 1
        return fingerprint([name, arguments])

    def observe(self, observation: Observation) -> None:
        self._recent.append((self._response, observation))
        if observation.severe_kind is not None and sum(
            item.severe_kind == observation.severe_kind
            for _, item in islice(reversed(self._recent), constants.ROUTER_WATCHDOG_WINDOW)
        ) >= constants.ROUTER_WATCHDOG_SEVERE_LIMIT:
            raise TurnAborted(StopReason.SEVERE_DENIAL)

    def finish_response(self) -> None:
        """Check for model feedback loops only after its whole tool batch runs."""
        response = self._response
        self._response += 1
        if not self._recent or self._recent[-1][0] != response:
            return
        observation = self._recent[-1][1]
        if observation.error is None and observation.state is None:
            return  # A gate denial is not a stalled tool result.

        def repeated(matches) -> bool:
            streak = takewhile(lambda step: matches(step[1]), reversed(self._recent))
            return len({batch for batch, _ in streak}) >= constants.ROUTER_WATCHDOG_REPEAT_LIMIT

        if observation.error is not None and repeated(lambda item: item.error == observation.error):
            raise TurnAborted(StopReason.REPEATED_ERROR)
        if repeated(observation.same_step):
            raise TurnAborted(StopReason.REPEATED_CALL)
        if len(self._recent) >= 4:
            (rb2, b2), (ra2, a2), (rb, b), (ra, a) = islice(reversed(self._recent), 4)
            if ra < ra2 and rb < rb2 and a.call != b.call and a.same_step(a2) and b.same_step(b2):
                raise TurnAborted(StopReason.OSCILLATION)
