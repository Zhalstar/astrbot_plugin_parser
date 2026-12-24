"""Test isolation between numbered search selections."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from data.plugins.astrbot_plugin_parser.core.models import Platform, Post
from data.plugins.astrbot_plugin_parser.core.utils.selection import (
    SearchSelection,
    SearchSelectionManager,
)


def make_event(value, *, chat="session", sender="sender"):
    return SimpleNamespace(
        unified_msg_origin=chat,
        message_str=value,
        get_sender_id=Mock(return_value=sender),
    )


def test_search_selection_filter_only_matches_valid_replies_from_requester():
    request = make_event("找片 demo")
    selection = SearchSelection(request, AsyncMock())
    platform = Platform("bilibili", "Bilibili")
    first = Post(platform, title="First")
    second = Post(platform, title="Second")
    selection.candidates = {1: first, 2: second}
    session_id = selection.filter(request)

    for value in ("1", " 01 ", "１", "２   01  2"):
        assert selection.filter(make_event(value)) == session_id
    assert selection.candidates_for(make_event("２   01  2")) == (second, first)
    for event in (
        make_event("2 1", sender="other"),
        make_event("2 1", chat="other"),
        make_event("找片 other"),
        make_event("2 3"),
        make_event("1 2 x"),
        make_event("1,2"),
        make_event("²"),
        make_event("   "),
    ):
        assert selection.filter(event) != session_id

    selection.replaced = True
    assert selection.filter(make_event("1")) != session_id


@pytest.mark.asyncio
async def test_new_search_selection_replaces_previous_sender_selection():
    recall = AsyncMock()
    manager = SearchSelectionManager(recall)
    first_request = make_event("找片 first")
    async with manager.open(first_request) as first:
        first.message_id = "message-1"
        async with manager.open(make_event("找片 second")) as second:
            assert first.replaced
            assert not second.replaced
            recall.assert_not_awaited()
            await second.replace_menu("message-2")
            recall.assert_awaited_once_with(first_request, "message-1")
            assert second.message_id == "message-2"
