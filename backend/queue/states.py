"""The job state machine. Every state change in the app goes through this table."""

from __future__ import annotations

QUEUED = "queued"
RUNNING = "running"
PAUSING = "pausing"
PAUSED = "paused"
CANCELLING = "cancelling"
CANCELLED = "cancelled"
RESUMING = "resuming"
FAILED = "failed"
DONE = "done"

ALL = (QUEUED, RUNNING, PAUSING, PAUSED, CANCELLING, CANCELLED, RESUMING, FAILED, DONE)
FINISHED = frozenset({CANCELLED, FAILED, DONE})
WAITING = frozenset({QUEUED, RESUMING})
"""States the worker may pick up."""
ACTIVE = frozenset(ALL) - FINISHED

# What a user may ask for in each state, and where the job goes. "Paused" and "cancelled"
# are reached directly only when no worker is involved; otherwise the worker confirms them.
USER_ACTIONS: dict[str, dict[str, str]] = {
    QUEUED: {"pause": PAUSED, "cancel": CANCELLED},
    RUNNING: {"pause": PAUSING, "cancel": CANCELLING},
    PAUSING: {"cancel": CANCELLING},
    PAUSED: {"resume": RESUMING, "cancel": CANCELLED},
    CANCELLING: {},
    CANCELLED: {"retry": QUEUED},
    RESUMING: {"pause": PAUSED, "cancel": CANCELLED},
    FAILED: {"retry": RESUMING},
    DONE: {},
}

# What the worker may do.
WORKER_MOVES: dict[str, frozenset[str]] = {
    QUEUED: frozenset({RUNNING}),
    RESUMING: frozenset({RUNNING}),
    RUNNING: frozenset({DONE, FAILED, RESUMING}),
    PAUSING: frozenset({PAUSED, DONE, FAILED}),
    CANCELLING: frozenset({CANCELLED, DONE, FAILED}),
}

# A worker that starts up owns nothing, so jobs left mid-flight are settled like this.
ON_WORKER_START = {RUNNING: RESUMING, PAUSING: PAUSED, CANCELLING: CANCELLED}


class NotAllowed(Exception):
    """The requested action does not apply to the job's current state."""


def allowed_actions(state: str) -> list[str]:
    """Buttons the UI may show for a state."""
    return list(USER_ACTIONS[state])
