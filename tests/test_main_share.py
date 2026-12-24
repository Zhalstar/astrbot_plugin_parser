import asyncio
import json
import re
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock

import pytest

from astrbot.core.message.components import Json, Plain
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import (
    QQOfficialMessageEvent,
)
from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import (
    PatchedGroupMessage,
    QQOfficialPlatformAdapter,
)
from astrbot.core.platform.sources.qqofficial_webhook.qo_webhook_event import (
    QQOfficialWebhookMessageEvent,
)
from data.plugins.astrbot_plugin_parser.core.config import PluginConfig
from data.plugins.astrbot_plugin_parser.core.models import (
    Platform,
    Post,
    TextContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers import BaseParser, QQChannelParser
from data.plugins.astrbot_plugin_parser.core.renderer import PostCardRenderer
from data.plugins.astrbot_plugin_parser.core.sender import MessageSender
from data.plugins.astrbot_plugin_parser.core.service import ParserService
from data.plugins.astrbot_plugin_parser.core.utils.share import QQChannelCard
from data.plugins.astrbot_plugin_parser.main import ParserPlugin

TARGET_URL = "https://www.bilibili.com/video/BV1xx411c7mD?share=a%26b"
COVER_URL = "https://example.invalid/cover.png"


@pytest.fixture
def plugin():
    instance = ParserPlugin.__new__(ParserPlugin)
    instance.cfg = Mock(
        spec=PluginConfig,
        rules=SimpleNamespace(
            whitelist=[],
            blacklist=[],
            require_at_in_group=False,
            enable_reply_parse=True,
        ),
    )
    instance.service = Mock(spec=ParserService, parse_message=AsyncMock())
    instance.sender = Mock(spec=MessageSender, send_post=AsyncMock())
    return instance


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_class", "text", "fields", "enable_reply_parse", "expected"),
    [
        (
            QQOfficialMessageEvent,
            "",
            {
                "ark_data": {
                    "kv": [
                        {"key": "url", "value": COVER_URL},
                        {"key": "jump_url", "value": TARGET_URL},
                    ]
                }
            },
            True,
            TARGET_URL,
        ),
        (
            QQOfficialWebhookMessageEvent,
            "[卡片消息]\npreview: " + COVER_URL + "\njump_url: " + TARGET_URL,
            {},
            True,
            TARGET_URL,
        ),
        (
            QQOfficialWebhookMessageEvent,
            "ordinary text",
            {
                "ark": json.dumps(
                    {
                        "kv": [
                            {"key": "preview", "value": json.dumps({"url": COVER_URL})}
                        ]
                    }
                )
            },
            True,
            "ordinary text",
        ),
        *[
            (
                QQOfficialMessageEvent,
                "reply text",
                {
                    "message_type": 103,
                    "message_reference": {"message_id": "quoted"},
                    "msg_elements": [
                        {"ark_data": json.dumps({"jump_url": TARGET_URL})}
                    ],
                },
                enabled,
                TARGET_URL if enabled else "reply text",
            )
            for enabled in (True, False)
        ],
    ],
)
async def test_qq_official_share_card(
    plugin, event_class, text, fields, enable_reply_parse, expected
):
    plugin.cfg.rules.enable_reply_parse = enable_reply_parse
    message = PatchedGroupMessage(
        None,
        None,
        {
            "id": "msg-1",
            "content": text,
            "author": {"member_openid": "member-1"},
            "group_openid": "group-1",
            "attachments": [],
            **fields,
        },
    )
    parsed = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message, MessageType.GROUP_MESSAGE
    )
    event = event_class(
        parsed.message_str,
        parsed,
        PlatformMetadata("qq", "QQ Official", "test"),
        "group-1",
        Mock(),
    )
    await plugin.on_message(event)

    plugin.service.parse_message.assert_awaited_once_with(
        expected,
        event.unified_msg_origin,
        before_parse=None,
        preferred=None,
        fallback=None,
        send_post=ANY,
    )


@pytest.mark.asyncio
async def test_onebot_json_share_card(plugin):
    url = "https://www.bilibili.com/video/BV1xx411c7mD"
    event = Mock(
        spec=AstrMessageEvent,
        unified_msg_origin="session",
        message_str="[card]",
        get_messages=Mock(
            return_value=[Json(data={"meta": {"detail_1": {"qqdocurl": url}}})]
        ),
    )
    await plugin.on_message(event)

    plugin.service.parse_message.assert_awaited_once_with(
        url,
        "session",
        before_parse=None,
        preferred=None,
        fallback=None,
        send_post=ANY,
    )


@pytest.mark.asyncio
async def test_qqchannel_message_passes_public_card_fields(plugin):
    url = "https://pd.qq.com/qqweb/qunpro/share?contentID=POST123"
    parser = Mock(spec=QQChannelParser, parse_card=AsyncMock())
    plugin.service.get_parser.return_value = parser
    card = Json(
        data={
            "meta": {
                "feed": {
                    "title": "Channel post",
                    "jumpUrl": url,
                    "busiData": json.dumps(
                        {"share_biz_data": {"feed_id": "B_public123"}}
                    ),
                }
            }
        }
    )
    event = Mock(
        spec=AstrMessageEvent,
        unified_msg_origin="session",
        message_str="[card]",
        get_messages=Mock(return_value=[card]),
    )
    await plugin.on_message(event)

    plugin.service.parse_message.assert_awaited_once_with(
        url,
        "session",
        before_parse=None,
        preferred=(url, ANY),
        fallback=None,
        send_post=ANY,
    )
    plugin.service.get_parser.assert_called_once_with("qqchannel")
    _, parse = plugin.service.parse_message.await_args.kwargs["preferred"]
    await parse()
    parser.parse_card.assert_awaited_once_with(
        QQChannelCard(url, "B_public123", "Channel post")
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("has_exact_match", [True, False])
async def test_title_only_share_card_uses_exact_match_and_cools_down(
    plugin, make_parser_config, has_exact_match
):
    config = make_parser_config("bilibili")
    config.rules.debounce_interval = 60
    service = ParserService(config)
    plugin.service = service
    plugin.cfg.rules.search_card_fallback = True
    plugin.cfg.collection = config.collection
    plugin.sender.send_post.return_value = True

    platform = Platform("bilibili", "Bilibili")
    results = [Post(platform, title="A Video Remix", url=TARGET_URL)]
    if has_exact_match:
        results.append(Post(platform, title="A Video", url=TARGET_URL))
    detail = Post(platform, url=TARGET_URL, contents=[TextContent("Original")])
    parser = Mock(
        spec=BaseParser,
        platform=platform,
        supports_search=True,
        search=AsyncMock(return_value=results),
        search_url=Mock(return_value=("bilibili", re.match(".+", TARGET_URL))),
        parse=AsyncMock(return_value=detail),
    )
    service._parsers[platform.name] = parser

    message = PatchedGroupMessage(
        None,
        None,
        {
            "id": "msg-1",
            "content": "",
            "author": {"member_openid": "member-1"},
            "group_openid": "group-1",
            "attachments": [],
            "ark_data": {
                "kv": [
                    {"key": "source", "value": "bilibili"},
                    {"key": "title", "value": "A Video"},
                ],
            },
        },
    )
    parsed = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message, MessageType.GROUP_MESSAGE
    )
    event = QQOfficialMessageEvent(
        parsed.message_str,
        parsed,
        PlatformMetadata("qq", "QQ Official", "test"),
        "group-1",
        Mock(),
    )
    await plugin.on_message(event)
    await plugin.on_message(event)

    parser.search.assert_awaited_once_with(
        "A Video", page=1, count=config.collection.search_count
    )
    if has_exact_match:
        parser.parse.assert_awaited_once()
        plugin.sender.send_post.assert_awaited_once()
        sent_event, sent_post = plugin.sender.send_post.await_args.args
        assert sent_event is event
        assert (sent_post.platform, sent_post.title, sent_post.url) == (
            platform,
            "A Video",
            TARGET_URL,
        )
        (sent_body,) = sent_post.contents
        assert isinstance(sent_body, TextContent) and sent_body.text == "Original"
    else:
        parser.parse.assert_not_awaited()
        plugin.sender.send_post.assert_not_awaited()


@pytest.mark.asyncio
async def test_retry_after_failed_automatic_send(plugin, make_parser_config):
    config = make_parser_config("example")
    config.rules.debounce_interval = 60
    service = ParserService(config)
    service._key_patterns = [("example", re.compile(r"https://example\.com/\w+"))]
    result = Post(Platform("example", "Example"), contents=[TextContent("Post")])
    parse = AsyncMock(return_value=result)
    service._parser_map["example"] = Mock(
        spec=BaseParser, platform=result.platform, parse=parse
    )
    plugin.service = service
    plugin.sender = MessageSender(config, service, PostCardRenderer(config, service))

    link = "https://example.com/post"
    alias = "https://example.com/alias"
    sending = asyncio.Event()
    finish = asyncio.Event()

    async def fail_send(_message):
        sending.set()
        await finish.wait()
        raise OSError("Send failed")

    event = Mock(
        spec=AstrMessageEvent,
        unified_msg_origin="session",
        message_str=link,
        get_messages=Mock(return_value=[Plain(link)]),
        send=AsyncMock(side_effect=fail_send),
    )
    alias_event = Mock(
        spec=AstrMessageEvent,
        unified_msg_origin="session",
        message_str=alias,
        get_messages=Mock(return_value=[Plain(alias)]),
        send=AsyncMock(),
    )

    first = asyncio.create_task(plugin.on_message(event))
    try:
        await asyncio.wait_for(sending.wait(), timeout=2)
        await plugin.on_message(event)
        assert parse.await_count == 1
        await plugin.on_message(alias_event)
        alias_event.send.assert_not_awaited()
    finally:
        finish.set()
        await first
    event.send.assert_awaited_once()

    event.send.side_effect = None
    await plugin.on_message(event)
    assert event.send.await_count == 2

    await plugin.on_message(event)
    await plugin.on_message(alias_event)
    assert event.send.await_count == 2
    alias_event.send.assert_not_awaited()
    assert parse.await_count == 2
