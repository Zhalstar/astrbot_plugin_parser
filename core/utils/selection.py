"""Manage numbered media search replies in chat."""

import asyncio
import re
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from astrbot.api import logger
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.utils.session_waiter import (
    SessionController,
    SessionFilter,
    session_waiter,
)

from ..models import Post


class SearchSelection(SessionFilter):
    """Candidates and reply routing for one chat search."""

    def __init__(
        self,
        event: AstrMessageEvent,
        recall: Callable[[AstrMessageEvent, str | int | None], Awaitable[None]],
    ):
        self.event = event
        self.key = (event.unified_msg_origin, event.get_sender_id())
        self.candidates: dict[int, Post] = {}
        self.message_id: str | int | None = None
        self._message_event = event
        self.waiter: asyncio.Task | None = None
        self.selected = False
        self.replaced = False
        self.loading_page = False
        self._session_id = f"parser-search:{uuid4().hex}"
        self._recall = recall

    def candidates_for(self, event: AstrMessageEvent) -> tuple[Post, ...]:
        """Return the distinct candidates selected by an eligible reply.

        Args:
            event: The incoming chat message.

        Returns:
            The candidates in reply order, or an empty tuple for an invalid reply.
        """
        if (
            self.replaced
            or self.selected
            or self.loading_page
            or self.key != (event.unified_msg_origin, event.get_sender_id())
        ):
            return ()
        values = event.message_str.split()
        if any(not value.isdecimal() for value in values):
            return ()
        try:
            numbers = dict.fromkeys(int(value) for value in values)
            return tuple(self.candidates[number] for number in numbers)
        except (KeyError, ValueError):
            return ()

    def page_for(self, event: AstrMessageEvent) -> int | None:
        """Get the requested page from a search reply.

        Args:
            event: The incoming chat message.

        Returns:
            The requested page, or None for a reply outside this search.
        """
        if (
            self.replaced
            or self.selected
            or self.loading_page
            or self.key != (event.unified_msg_origin, event.get_sender_id())
        ):
            return None
        match = re.fullmatch(r"页\s*(\d{1,6})", event.message_str.strip())
        return (int(match[1]) or None) if match else None

    def filter(self, event: AstrMessageEvent) -> str:
        """Match the registration event and eligible numbered replies.

        Args:
            event: The registration event or an incoming chat message.

        Returns:
            The waiter key for a matching event.
        """
        if event is self.event or self.page_for(event) or self.candidates_for(event):
            return self._session_id
        return f"{self._session_id}:unmatched"

    async def recall(self) -> None:
        """Release the stored menu ID and try to recall the message once."""
        if self.message_id is not None:
            message_id, self.message_id = self.message_id, None
            await self._recall(self._message_event, message_id)

    async def replace_menu(self, message_id: str | int | None) -> None:
        """Record the delivered menu and recall its predecessor.

        Args:
            message_id: The delivered message ID, if the adapter provides one.
        """
        if self.replaced:
            if message_id is not None:
                await self._recall(self.event, message_id)
            return

        previous_id, self.message_id = self.message_id, message_id
        previous_event, self._message_event = self._message_event, self.event
        if previous_id is not None:
            await self._recall(previous_event, previous_id)


class SearchSelectionManager:
    """Keep one active selection per chat and requester."""

    def __init__(
        self,
        recall: Callable[[AstrMessageEvent, str | int | None], Awaitable[None]],
    ):
        self._recall = recall
        self._selections: dict[tuple[str, str], SearchSelection] = {}

    @asynccontextmanager
    async def open(self, event: AstrMessageEvent) -> AsyncGenerator[SearchSelection]:
        """Replace the previous selection and scope the new command.

        Args:
            event: The new search command.

        Yields:
            The new selection, which may be replaced during asynchronous work.
        """
        selection = SearchSelection(event, self._recall)
        previous = self._selections.get(selection.key)
        self._selections[selection.key] = selection
        try:
            if previous is not None:
                previous.replaced = True
                selection.message_id, previous.message_id = previous.message_id, None
                selection._message_event = previous._message_event
                if previous.waiter is not None:
                    previous.waiter.cancel()
            yield selection
        finally:
            if not selection.selected:
                self._discard(selection)

    async def wait(
        self,
        selection: SearchSelection,
        deliver: Callable[[AstrMessageEvent, Post], Awaitable[bool]],
        *,
        turn_page: Callable[[AstrMessageEvent, int], Awaitable[None]],
    ) -> None:
        """Accept one valid reply and deliver its choices in order.

        Args:
            selection: The search that displayed the candidates.
            deliver: Send the selected result and report whether it succeeded.
            turn_page: Fetch and display a new page while preserving the selection.
        """
        if selection.replaced:
            return

        @session_waiter(timeout=120)
        async def select(controller: SessionController, event: AstrMessageEvent):
            if page := selection.page_for(event):
                event.stop_event()
                controller.keep(120, reset_timeout=True)
                selection.loading_page = True
                try:
                    await turn_page(event, page)
                finally:
                    selection.loading_page = False
                    if not selection.replaced and not controller.future.done():
                        controller.keep(120, reset_timeout=True)
                return
            candidates = selection.candidates_for(event)
            if not candidates:
                return
            selection.selected = True
            controller.stop()
            try:
                all_delivered = True
                for candidate in candidates:
                    if selection.replaced:
                        return
                    try:
                        if not await deliver(event, candidate):
                            all_delivered = False
                    except Exception:
                        logger.exception("Failed to deliver a selected search result")
                        all_delivered = False
                if all_delivered:
                    await selection.recall()
            finally:
                self._discard(selection)

        # Own the registration task so a replacement can stop the waiter.
        selection.waiter = asyncio.create_task(select(selection.event, selection))
        try:
            (outcome,) = await asyncio.gather(selection.waiter, return_exceptions=True)
            if isinstance(outcome, TimeoutError):
                logger.info("Search result selection timed out")
            elif isinstance(outcome, BaseException) and not isinstance(
                outcome, asyncio.CancelledError
            ):
                raise outcome
        finally:
            selection.waiter = None

    def _discard(self, selection: SearchSelection) -> None:
        if self._selections.get(selection.key) is selection:
            del self._selections[selection.key]
