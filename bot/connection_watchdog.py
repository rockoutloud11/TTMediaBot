"""Gets the bot back onto the TeamTalk server after a network problem.

The normal reconnect code lives in the TeamTalk thread and reacts to events
from the server library. If that thread stalls (no event ever arrives) or
dies, nothing else notices and the bot stays offline until someone restarts
it. The watchdog looks from outside: if the bot has not been connected for a
while it escalates, step by step:

1. after GRACE seconds offline, and again every GRACE seconds: reconnect from
   scratch (or start a new TeamTalk thread if the old one died);
2. after the third try, if the server answers on its port, so the bot is
   plainly stuck and not just cut off from the internet: restart the whole bot
   (Docker starts it again). If the server cannot be reached, it keeps
   trying quietly instead, because a restart would not help.
"""

from __future__ import annotations

import logging
import socket
from typing import Callable, Optional

GRACE = 90.0
SOFT_TRIES_BEFORE_RESTART = 3

OK = "ok"
WAIT = "wait"
RECONNECT = "reconnect"
NEW_THREAD = "new-thread"
RESTART = "restart"


def server_answers(host: str, port: int, timeout: float = 5.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class ConnectionWatchdog:
    def __init__(
        self,
        server_reachable: Callable[[], bool],
        grace: float = GRACE,
        soft_tries: int = SOFT_TRIES_BEFORE_RESTART,
    ) -> None:
        self._server_reachable = server_reachable
        self.grace = grace
        self.soft_tries = soft_tries
        self._offline_since: Optional[float] = None
        self._tries = 0

    def check(self, now: float, connected: bool, thread_alive: bool) -> str:
        """Says what to do now: OK, WAIT, RECONNECT, NEW_THREAD or RESTART."""
        if connected and thread_alive:
            self._offline_since = None
            self._tries = 0
            return OK
        if self._offline_since is None:
            self._offline_since = now
            return WAIT
        if now - self._offline_since < self.grace:
            return WAIT
        # Time for the next step; the next one is a full grace period away.
        self._offline_since = now
        if self._tries >= self.soft_tries:
            if self._server_reachable():
                return RESTART
            self._tries = 0  # no network: keep trying softly, a restart would not help
        self._tries += 1
        if not thread_alive:
            logging.error("[Watchdog] The TeamTalk thread has stopped")
            return NEW_THREAD
        return RECONNECT
