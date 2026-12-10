"""Track duplicates within each chat session."""

import time
from collections.abc import Iterator
from contextlib import contextmanager

from ..config import PluginConfig


class Debouncer:
    """Track recently seen links and resources per session."""

    def __init__(self, config: PluginConfig):
        self.interval = config.rules.debounce_interval
        self._cache: dict[str, dict[str, float]] = {}  # {session: {key: ts}}
        self._active_links: set[tuple[str, str]] = set()

    def _hit(self, session: str, key: str, *, record: bool = True) -> bool:
        if self.interval <= 0:
            return False

        now = time.monotonic()
        bucket = self._cache.setdefault(session, {})

        expire = now - self.interval
        for k, ts in list(bucket.items()):
            if ts < expire:
                bucket.pop(k, None)

        if key in bucket:
            return True

        if record:
            bucket[key] = now
        return False

    @contextmanager
    def claim_link(self, session: str, link: str) -> Iterator[bool]:
        """Reserve a link until parsing finishes and record successful attempts.

        Args:
            session: Unified message origin that identifies the chat session.
            link: Matched link text to check for duplicates.

        Yields:
            Whether the caller may start parsing the link.
        """
        if self.interval <= 0:
            yield True
            return

        key = f"link:{link}"
        claim = (session, key)
        if claim in self._active_links or self._hit(session, key, record=False):
            yield False
            return

        self._active_links.add(claim)
        try:
            yield True
            self._hit(session, key)
        finally:
            self._active_links.remove(claim)

    def hit_resource(self, session: str, resource_id: str) -> bool:
        """Check and record a parsed resource for deduplication.

        Args:
            session: Unified message origin that identifies the chat session.
            resource_id: Identifier of the parsed resource to check for duplicates.

        Returns:
            True if the resource was already recorded within the debounce interval.
        """
        return self._hit(session, f"res:{resource_id}")
