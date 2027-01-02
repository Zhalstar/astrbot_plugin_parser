"""Exercise CNB repository, Issue and Pull Request parsing."""

import json

import pytest
from data.plugins.astrbot_plugin_parser.core.exception import (
    ContentUnavailableError,
    ParseException,
)
from data.plugins.astrbot_plugin_parser.core.models import (
    CommentThread,
    ImageContent,
    MarkdownContent,
    TextContent,
)
from data.plugins.astrbot_plugin_parser.core.parsers import CNBParser
from data.plugins.astrbot_plugin_parser.core.utils.markdown import render_markdown

REPO_URL = "https://cnb.cool/bugcool/TLOC26/Rustlings"
ISSUE_URL = "https://cnb.cool/cnb/feedback/-/issues/1"
PULL_URL = "https://cnb.cool/v5.0/npc/-/pulls/86"
API_ACCEPT = "application/vnd.cnb.web+json"


def _repo_payload(**overrides):
    payload = {
        "id": "123",
        "name": "Rustlings",
        "visibility_level": "Public",
        "created_at": "2026-01-01T08:00:00Z",
        "updated_at": "2026-01-02T09:00:00Z",
        "last_updated_at": "2026-01-02T10:00:00Z",
        "description": "导学阶段 Rust 语言基础实验仓库",
        "license": "MIT",
        "star_count": 2,
        "fork_count": 3,
        "path": "bugcool/TLOC26/Rustlings",
        "languages": {"language": "Rust", "color": "#dea584"},
        "topics": "",
    }
    payload.update(overrides)
    return payload


def _issue_payload(**overrides):
    payload = {
        "number": "1",
        "state": "closed",
        "state_reason": "completed",
        "title": "CNB 的仓库简介在企业微信抓取不到",
        "invisible": False,
        "author": {"nickname": "黎志航", "username": "Zhihang.Li", "freeze": False},
        "labels": [{"id": "1", "name": "feature request"}],
        "comment_count": 2,
        "created_at": "2024-09-03T19:41:52Z",
        "updated_at": "2026-12-28T06:32:05Z",
        "closed_at": "2025-04-01T11:04:35Z",
        "body": (
            "正文第一段\n\n"
            "![截图](/cnb/feedback/-/imgs/BIXG4iEFXkd3cuww6lqXJB/demo.png)\n\n"
            "相关 PR：[链接](/cnb/feedback/-/pulls/2)\n\n**加粗**"
        ),
    }
    payload.update(overrides)
    return payload


def _pull_payload(**overrides):
    payload = {
        "number": "86",
        "state": "closed",
        "mergeable_state": "merged",
        "is_merged": True,
        "title": "docs(keeper): 清理守约人文档",
        "author": {"nickname": "bnc", "username": "tumuyan", "freeze": False},
        "comment_count": 3,
        "review_count": 2,
        "review_comment_count": 1,
        "created_at": "2026-11-19T05:00:00Z",
        "updated_at": "2026-11-19T05:42:06Z",
        "closed_at": "2026-11-19T05:42:06Z",
        "body": "## 改动点\n\n- 新增说明",
    }
    payload.update(overrides)
    return payload


def _comment_activity(comment_id, body, username="tumuyan", nickname="bnc"):
    return {
        "id": comment_id,
        "type": "commented",
        "actor": {"nickname": nickname, "username": username},
        "submitted_at": "2026-11-19T05:01:00Z",
        "created_at": "2026-11-19T05:01:00Z",
        "payload": {
            "comment_id": comment_id,
            "body": body,
            "author": {"nickname": nickname, "username": username},
            "created_at": "2026-11-19T05:01:00Z",
        },
    }


def _review_activity(
    review_id,
    state,
    body,
    *,
    comments=None,
    created_at="2026-11-19T05:02:00Z",
):
    payload = {
        "review_id": review_id,
        "state": state,
        "body": body,
        "author": {"nickname": "bnc", "username": "tumuyan"},
        "created_at": created_at,
    }
    if comments is not None:
        payload["comments"] = comments
    return {
        "id": review_id,
        "type": "reviewed",
        "actor": {"nickname": "bnc", "username": "tumuyan"},
        "submitted_at": created_at,
        "created_at": created_at,
        "payload": payload,
    }


def test_cnb_matches_issue_and_pull_request_links():
    for url in (
        ISSUE_URL,
        "https://cnb.cool/cnb/feedback/-/issues/1/?source=share#discussion",
        "http://cnb.cool/cnb/feedback/-/pulls/86",
        "https://cnb.cool/v5.0/npc/-/pulls/86/files",
        "https://cnb.cool/org/sub/repo/-/issues/12/commits",
    ):
        CNBParser.search_url(url)

    for url in (
        "https://cnb.cool/cnb/feedback/-/issues/0",
        "https://cnb.cool/cnb/feedback/-/issues/abc",
        "https://cnb.cool/cnb/feedback/-/pulls/86/unknown",
        "https://evilcnb.cool/cnb/feedback/-/issues/1",
        "See https://cnb.cool/cnb/feedback/-/issues/1",
    ):
        with pytest.raises(ParseException):
            CNBParser.search_url(url)


def test_cnb_matches_repository_links():
    for url, repo in (
        (REPO_URL, "bugcool/TLOC26/Rustlings"),
        ("http://cnb.cool/team/repo/", "team/repo"),
        ("https://cnb.cool/org/sub/repo?tab=readme#top", "org/sub/repo"),
    ):
        keyword, match = CNBParser.search_url(url)
        assert keyword == "cnb.cool/"
        assert match["repo"] == repo
        assert match.groupdict().get("kind") is None

    for url in (
        "https://cnb.cool/",
        "https://cnb.cool/onlyone",
        "https://cnb.cool/search?key=test",
        "https://evilcnb.cool/team/repo",
        "See https://cnb.cool/team/repo",
    ):
        with pytest.raises(ParseException):
            CNBParser.search_url(url)


@pytest.mark.asyncio
async def test_cnb_repository_parses_metadata_without_cookie(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser)
    http.get.side_effect = [body_response(json.dumps(_repo_payload()))]

    post = await parser.parse(*parser.search_url(f" {REPO_URL}?tab=readme#top "))

    assert post.platform.name == "cnb"
    assert post.url == REPO_URL
    assert post.source_id == "bugcool/TLOC26/Rustlings"
    assert post.title == "bugcool/TLOC26/Rustlings"
    assert post.author is not None
    assert post.author.name == "bugcool"
    assert post.author.source_id == "bugcool"
    assert post.author.profile_url == "https://cnb.cool/bugcool"
    assert post.author.avatar is None
    assert len(post.contents) == 1
    assert isinstance(post.contents[0], TextContent)
    assert post.contents[0].text == "导学阶段 Rust 语言基础实验仓库"
    assert post.timestamp == 1767254400
    assert post.updated_at == 1767344400
    assert post.favorite_count == 2
    assert post.extra == {"info": "Rust · MIT · Fork 3"}

    call = http.get.call_args_list[0]
    assert call.args[0] == REPO_URL
    assert call.kwargs["headers"]["Accept"] == API_ACCEPT
    assert "Cookie" not in call.kwargs["headers"]
    assert call.kwargs["allow_redirects"] is False


@pytest.mark.asyncio
async def test_cnb_repository_private_visibility_is_rejected(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser, cookies="cnb_session=session-secret")
    page_template = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"layout":{"body":{"waterMark":""}},'
        '"initialState":{"global":{"authInfo":{"slugVisibility":"Private",'
        '"userName":"cnb.dclNHVEUAGA"}}}}}}</script>'
    )
    for visibility in ("Private", "Internal"):
        page_html = page_template.replace("Private", visibility)
        calls_before = http.get.call_count
        http.get.side_effect = [body_response(page_html)]

        with pytest.raises(ContentUnavailableError, match="私有仓库不允许解析"):
            await parser.parse(*parser.search_url(REPO_URL))

        assert http.get.call_count == calls_before + 1
        page_call = http.get.call_args
        assert page_call.args[0] == REPO_URL
        assert page_call.kwargs["headers"]["Accept"] == (
            "text/html,application/xhtml+xml"
        )
        assert page_call.kwargs["headers"]["Cookie"] == "cnb_session=session-secret"


@pytest.mark.asyncio
async def test_cnb_repository_public_page_stays_allowed(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser, cookies="cnb_session=session-secret")
    page_html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"layout":{"body":{"waterMark":""}},'
        '"initialState":{"global":{"authInfo":{"slugVisibility":"Public",'
        '"userName":"cnb.public"}}}}}}</script>'
    )
    http.get.side_effect = [
        body_response(page_html),
        body_response(json.dumps(_repo_payload())),
    ]

    post = await parser.parse(*parser.search_url(REPO_URL))

    assert post.url == REPO_URL


@pytest.mark.asyncio
async def test_cnb_repository_secret_visibility_is_rejected(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser, cookies="cnb_session=session-secret")
    page_html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"layout":{"body":'
        '{"waterMark":"cnb.dclNHVEUAGA"}},'
        '"initialState":{"global":{"authInfo":{"slugVisibility":"Secret",'
        '"userName":"cnb.dclNHVEUAGA"}}}}}}</script>'
    )
    http.get.side_effect = [body_response(page_html)]

    with pytest.raises(ContentUnavailableError, match="密钥仓库不允许解析"):
        await parser.parse(*parser.search_url(REPO_URL))

    assert http.get.call_count == 1

    anonymous = make_parser(CNBParser)
    http.get.side_effect = [
        body_response(json.dumps(_repo_payload(visibility_level="Secret")))
    ]
    with pytest.raises(ContentUnavailableError, match="密钥仓库不允许解析"):
        await anonymous.parse(*anonymous.search_url(REPO_URL))


@pytest.mark.asyncio
async def test_cnb_repository_rejects_unknown_visibility_or_invalid_path(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser)
    for payload in (
        _repo_payload(visibility_level="Mystery"),
        _repo_payload(visibility_level="Private"),
        _repo_payload(visibility_level="Internal"),
        _repo_payload(visibility_level=None),
        _repo_payload(path="../etc"),
        _repo_payload(path="single-segment"),
    ):
        http.get.side_effect = [body_response(json.dumps(payload))]
        with pytest.raises(ContentUnavailableError):
            await parser.parse(*parser.search_url(REPO_URL))

    http.get.side_effect = [body_response(json.dumps("not a dict"))]
    with pytest.raises(ParseException):
        await parser.parse(*parser.search_url(REPO_URL))

    parser = make_parser(CNBParser, cookies="cnb_session=session-secret")
    page_html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"layout":{"body":{"waterMark":""}},'
        '"initialState":{"global":{"authInfo":{"slugVisibility":"Mystery",'
        '"userName":"cnb.dclNHVEUAGA"}}}}}}</script>'
    )
    calls_before = http.get.call_count
    http.get.side_effect = [body_response(page_html)]
    with pytest.raises(ContentUnavailableError, match="无法确认 CNB 仓库可见性"):
        await parser.parse(*parser.search_url(REPO_URL))
    assert http.get.call_count == calls_before + 1


@pytest.mark.asyncio
async def test_cnb_issue_parses_metadata_markdown_and_image(
    make_parser, http, body_response, downloader
):
    parser = make_parser(CNBParser)
    http.get.side_effect = [body_response(json.dumps(_issue_payload()))]

    post = await parser.parse(*parser.search_url(f" {ISSUE_URL}?from=chat#top "))

    assert post.platform.name == "cnb"
    assert post.url == ISSUE_URL
    assert post.title == "CNB 的仓库简介在企业微信抓取不到"
    assert post.source_id == "cnb/feedback#issue:1"
    assert post.author is not None
    assert post.author.name == "黎志航"
    assert post.author.source_id == "Zhihang.Li"
    assert post.author.profile_url == "https://cnb.cool/Zhihang.Li"
    assert post.timestamp == 1725392512
    assert post.updated_at == 1798439525
    assert post.comment_count == 2
    assert post.comments == []
    assert post.comment_thread is None
    assert post.extra == {"info": "closed"}

    assert isinstance(post.contents[0], MarkdownContent)
    assert any(isinstance(item, ImageContent) for item in post.contents)
    image_url = "https://cnb.cool/cnb/feedback/-/imgs/BIXG4iEFXkd3cuww6lqXJB/demo.png"
    assert image_url in [
        call.args[0] for call in downloader.download.call_args_list if call.args
    ]
    rendered = "\n".join(
        "".join(render_markdown(item.text))
        for item in post.contents
        if isinstance(item, MarkdownContent)
    )
    assert "https://cnb.cool/cnb/feedback/-/pulls/2" in rendered
    assert "<strong>加粗</strong>" in rendered

    call = http.get.call_args_list[0]
    assert call.args[0] == ISSUE_URL
    assert call.kwargs["headers"]["Accept"] == API_ACCEPT
    assert "Cookie" not in call.kwargs["headers"]
    assert call.kwargs["allow_redirects"] is False


@pytest.mark.asyncio
async def test_cnb_issue_without_comments_marks_thread_end(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser)
    parser.cfg.collection.max_comments = 5
    http.get.side_effect = [
        body_response(json.dumps(_issue_payload(comment_count=0, body="")))
    ]

    post = await parser.parse(*parser.search_url(ISSUE_URL))

    assert len(post.contents) == 1
    assert isinstance(post.contents[0], MarkdownContent)
    assert post.contents[0].text == ""
    assert post.comment_count == 0
    assert post.comments == []
    assert post.comment_thread is not None
    assert post.comment_thread.state == "end"
    assert http.get.call_count == 1


@pytest.mark.asyncio
async def test_cnb_pull_request_pages_comments_reviews_and_inline_comments(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser)
    parser.cfg.collection.max_comments = 2
    activities = [
        {"id": "1", "type": "opened", "payload": ""},
        _comment_activity("11", "第一条评论"),
        _review_activity("12", "approved", ""),
        _comment_activity("13", "评论 @用户", nickname="另一人", username="other"),
        _review_activity(
            "14",
            "changes_requested",
            "请修改",
            comments=[
                {
                    "review_id": "14",
                    "comment_id": "14",
                    "author": {"nickname": "Reviewer", "username": "reviewer"},
                    "body": "行内问题",
                    "path": "docs/keeper.md",
                    "start_line": 240,
                    "end_line": 240,
                    "created_at": "2026-11-19T05:02:03Z",
                    "deleted": False,
                },
                {
                    "review_id": "14",
                    "comment_id": "14",
                    "author": {"nickname": "Reviewer", "username": "reviewer"},
                    "body": "已删除",
                    "path": "docs/keeper.md",
                    "start_line": 1,
                    "deleted": True,
                },
            ],
        ),
        _comment_activity("15", "第三条评论"),
    ]
    http.get.side_effect = [
        body_response(json.dumps(_pull_payload())),
        body_response(json.dumps(activities)),
        body_response(json.dumps(activities)),
        body_response(json.dumps(activities)),
    ]

    post = await parser.parse(*parser.search_url(PULL_URL))

    assert post.url == PULL_URL
    assert post.title == "docs(keeper): 清理守约人文档"
    assert post.extra == {"info": "merged"}
    assert post.comment_count == 6
    assert post.comment_thread is not None
    assert post.comment_thread.kind == "pull"
    assert post.comment_thread.state == "more"
    assert post.comment_thread.next_position == "1:2"
    assert [comment.text.strip() for comment in post.comments] == [
        "第一条评论",
        "审查：approved",
    ]
    assert post.comments[0].source_id == "11"
    assert post.comments[0].timestamp == 1795064460
    assert post.comments[1].source_id == "review-12"
    assert post.comments[1].contents[0].text == "审查：approved"

    detail_call, activities_call = http.get.call_args_list[:2]
    assert detail_call.args[0] == PULL_URL
    assert detail_call.kwargs["headers"]["Accept"] == API_ACCEPT
    assert activities_call.args[0] == f"{PULL_URL}/activities"
    assert activities_call.kwargs["params"] == {"page": 1, "page_size": 100}

    page2 = await parser.get_comment_page(post.comment_thread, "1:2")
    assert [comment.text.strip() for comment in page2.items] == [
        "评论 @用户",
        "审查：changes_requested\n请修改",
    ]
    assert page2.next_position == "1:4"

    page3 = await parser.get_comment_page(post.comment_thread, "1:4")
    assert [comment.text.strip() for comment in page3.items] == [
        "docs/keeper.md:240\n行内问题",
        "第三条评论",
    ]
    assert page3.next_position is None
    inline = page3.items[0]
    assert inline.source_id == "review-14-inline-0"
    assert inline.author == "Reviewer"
    assert inline.timestamp == 1795064523


@pytest.mark.asyncio
async def test_cnb_pull_request_advances_to_next_activity_page(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser)
    parser.cfg.collection.max_comments = 2
    page1 = [_comment_activity(str(i), f"评论 {i}") for i in range(1, 101)]
    page2 = [_comment_activity("101", "最后一页")]
    http.get.side_effect = [
        body_response(
            json.dumps(
                _pull_payload(
                    comment_count=100, review_count=0, review_comment_count=0
                )
            )
        ),
        body_response(json.dumps(page1)),
        body_response(json.dumps(page1)),
        body_response(json.dumps(page2)),
    ]

    post = await parser.parse(*parser.search_url(PULL_URL))

    assert [comment.text.strip() for comment in post.comments] == ["评论 1", "评论 2"]
    assert post.comment_thread is not None
    assert post.comment_thread.next_position == "1:2"

    page = await parser.get_comment_page(post.comment_thread, "1:98")
    assert [comment.text.strip() for comment in page.items] == [
        "评论 99",
        "评论 100",
    ]
    assert page.next_position == "2:0"

    final_page = await parser.get_comment_page(post.comment_thread, "2:0")
    assert [comment.text.strip() for comment in final_page.items] == ["最后一页"]
    assert final_page.next_position is None
    assert http.get.call_args.kwargs["params"] == {"page": 2, "page_size": 100}


@pytest.mark.asyncio
async def test_cnb_comments_request_carries_configured_cookie(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser, cookies="cnb_session=session-secret")
    parser.cfg.collection.max_comments = 5
    page_html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"layout":{"body":'
        '{"waterMark":""}},'
        '"initialState":{"global":{"authInfo":{"slugVisibility":"Public",'
        '"userName":"cnb.dclNHVEUAGA"}}}}}}</script>'
    )
    http.get.side_effect = [
        body_response(page_html),
        body_response(json.dumps(_issue_payload(comment_count=1))),
        body_response(json.dumps([_comment_activity("11", "评论")])),
    ]

    post = await parser.parse(*parser.search_url(ISSUE_URL))

    assert [comment.text.strip() for comment in post.comments] == ["评论"]
    assert http.get.call_count == 3
    page_call = http.get.call_args_list[0]
    assert page_call.args[0] == ISSUE_URL
    assert page_call.kwargs["headers"]["Accept"] == (
        "text/html,application/xhtml+xml"
    )
    for call in http.get.call_args_list:
        assert call.kwargs["headers"]["Cookie"] == "cnb_session=session-secret"


@pytest.mark.asyncio
async def test_cnb_visibility_page_failure_refuses_parse(
    make_parser, http, response
):
    parser = make_parser(CNBParser, cookies="cnb_session=session-secret")
    http.get.side_effect = [
        response(status=403, payload={"errcode": 2003019}),
    ]

    with pytest.raises(ContentUnavailableError, match="无法确认 CNB 仓库可见性"):
        await parser.parse(*parser.search_url(ISSUE_URL))

    assert http.get.call_count == 1


@pytest.mark.asyncio
async def test_cnb_public_issue_page_stays_allowed(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser, cookies="cnb_session=session-secret")
    page_html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"layout":{"body":{"waterMark":""}},'
        '"initialState":{"global":{"authInfo":{"slugVisibility":"Public",'
        '"userName":"cnb.public"}}}}}}</script>'
    )
    http.get.side_effect = [
        body_response(page_html),
        body_response(json.dumps(_issue_payload(comment_count=0))),
    ]

    post = await parser.parse(*parser.search_url(ISSUE_URL))

    assert post.url == ISSUE_URL


@pytest.mark.asyncio
async def test_cnb_private_visibility_is_rejected(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser, cookies="cnb_session=session-secret")
    page_template = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"layout":{"body":{"waterMark":""}},'
        '"initialState":{"global":{"authInfo":{"slugVisibility":"Private",'
        '"userName":"cnb.dclNHVEUAGA"}}}}}}</script>'
    )
    for visibility in ("Private", "Internal"):
        page_html = page_template.replace("Private", visibility)
        calls_before = http.get.call_count
        http.get.side_effect = [body_response(page_html)]

        with pytest.raises(ContentUnavailableError, match="私有仓库不允许解析"):
            await parser.parse(*parser.search_url(ISSUE_URL))

        assert http.get.call_count == calls_before + 1


@pytest.mark.asyncio
async def test_cnb_secret_visibility_is_rejected(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser, cookies="cnb_session=session-secret")
    page_html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"layout":{"body":'
        '{"waterMark":"cnb.dclNHVEUAGA"}},'
        '"initialState":{"global":{"authInfo":{"slugVisibility":"Secret",'
        '"userName":"cnb.dclNHVEUAGA"}}}}}}</script>'
    )
    http.get.side_effect = [
        body_response(page_html),
    ]

    with pytest.raises(ContentUnavailableError, match="密钥仓库不允许解析"):
        await parser.parse(*parser.search_url(ISSUE_URL))

    assert http.get.call_count == 1


@pytest.mark.asyncio
async def test_cnb_unknown_visibility_is_rejected(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser, cookies="cnb_session=session-secret")
    page_html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"layout":{"body":'
        '{"waterMark":""}},'
        '"initialState":{"global":{"authInfo":{"slugVisibility":"Mystery",'
        '"userName":"cnb.dclNHVEUAGA"}}}}}}</script>'
    )
    http.get.side_effect = [
        body_response(page_html),
    ]

    with pytest.raises(ContentUnavailableError, match="无法确认 CNB 仓库可见性"):
        await parser.parse(*parser.search_url(ISSUE_URL))

    assert http.get.call_count == 1


@pytest.mark.asyncio
async def test_cnb_comment_failure_keeps_issue_and_marks_retry(
    make_parser, http, body_response, response
):
    parser = make_parser(CNBParser)
    parser.cfg.collection.max_comments = 5
    http.get.side_effect = [
        body_response(json.dumps(_issue_payload(comment_count=2))),
        response(status=403, payload={"errcode": 2003019}),
    ]

    post = await parser.parse(*parser.search_url(ISSUE_URL))

    assert [comment.text.strip() for comment in post.comments] == []
    assert post.comment_thread is not None
    assert post.comment_thread.state == "retry_first"

    http.get.side_effect = [
        body_response(json.dumps(_issue_payload(comment_count=2))),
        body_response(json.dumps({"not": "a-list"})),
    ]
    post = await parser.parse(*parser.search_url(ISSUE_URL))
    assert post.comment_thread is not None
    assert post.comment_thread.state == "retry_first"

    http.get.side_effect = [
        body_response(json.dumps(_issue_payload(comment_count=2))),
        response(status=500, payload={}),
    ]
    post = await parser.parse(*parser.search_url(ISSUE_URL))
    assert post.comment_thread is not None
    assert post.comment_thread.state == "retry_first"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 404, 410])
async def test_cnb_unavailable_status_raises_content_unavailable(
    make_parser, http, response, status
):
    parser = make_parser(CNBParser)
    http.get.side_effect = [
        response(status=status, payload={"errcode": status, "errmsg": "denied"})
    ]

    with pytest.raises(ContentUnavailableError):
        await parser.parse(*parser.search_url(ISSUE_URL))


@pytest.mark.asyncio
async def test_cnb_rejects_mismatched_or_invisible_items(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser)
    for payload in (
        _issue_payload(number="2"),
        _issue_payload(title=" "),
        _issue_payload(invisible=True),
    ):
        http.get.side_effect = [body_response(json.dumps(payload))]
        with pytest.raises(ContentUnavailableError):
            await parser.parse(*parser.search_url(ISSUE_URL))


@pytest.mark.asyncio
async def test_cnb_invalid_detail_json_raises_parse_error(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser)
    http.get.side_effect = [body_response("not-json")]

    with pytest.raises(ParseException):
        await parser.parse(*parser.search_url(ISSUE_URL))


@pytest.mark.asyncio
async def test_cnb_comment_thread_validates_resource_and_position(
    make_parser, http, body_response
):
    parser = make_parser(CNBParser)
    parser.cfg.collection.max_comments = 5
    valid_thread = CommentThread("issue", ISSUE_URL, state="more", next_position="1:0")

    with pytest.raises(ParseException):
        await parser.get_comment_page(valid_thread, "bad-cursor")

    wrong_kind = CommentThread("pull", ISSUE_URL, state="retry_first")
    with pytest.raises(ParseException):
        await parser.get_comment_page(wrong_kind, None)

    http.get.side_effect = [body_response(json.dumps([_comment_activity("1", "a")]))]
    with pytest.raises(ParseException):
        await parser.get_comment_page(valid_thread, "1:5")


@pytest.mark.asyncio
async def test_cnb_redirects_to_trusted_host_and_rejects_off_site(
    make_parser, http, body_response, response
):
    parser = make_parser(CNBParser)
    http.get.side_effect = [
        response(status=302, headers={"Location": f"{ISSUE_URL}?redirect=1"}),
        body_response(json.dumps(_issue_payload())),
    ]
    post = await parser.parse(*parser.search_url(ISSUE_URL))
    assert post.url == ISSUE_URL
    assert http.get.call_count == 2

    http.get.side_effect = [
        response(status=302, headers={"Location": "https://evil.example/item"}),
    ]
    with pytest.raises(ContentUnavailableError):
        await parser.parse(*parser.search_url(ISSUE_URL))


@pytest.mark.asyncio
async def test_cnb_codebuddy_npc_comment_uses_page_nickname_and_avatar(
    make_parser, http, body_response, downloader
):
    parser = make_parser(CNBParser)
    parser.cfg.collection.max_comments = 5
    activity = _comment_activity("21", "NPC 回答")
    activity["payload"]["author_user_context"] = {
        "channel": "codebuddy",
        "npc.name": "CodeBuddy",
        "npc.work_mode": False,
    }
    page_html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"initialState":{"global":{"systemConfigManage":{"ai":'
        '{"codeAssistantShowInfo":{"name":"CodeBuddy",'
        '"nickname":"临时免费，节后再说"}}}}}}</script>'
    )
    http.get.side_effect = [
        body_response(json.dumps(_issue_payload(comment_count=1))),
        body_response(json.dumps([activity])),
        body_response(page_html),
    ]

    post = await parser.parse(*parser.search_url(ISSUE_URL))

    assert [comment.author for comment in post.comments] == [
        "临时免费，节后再说 NPC"
    ]
    assert post.comments[0].avatar is not None
    avatar_call = next(
        call
        for call in downloader.download.call_args_list
        if call.args and call.args[0] == "https://cnb.cool/ai/codebuddy/avatar"
    )
    assert avatar_call.kwargs["default_suffix"] == ".png"
    page_call = http.get.call_args_list[2]
    assert page_call.args[0] == ISSUE_URL
    assert page_call.kwargs["headers"]["Accept"] == (
        "text/html,application/xhtml+xml"
    )


@pytest.mark.asyncio
async def test_cnb_oci_npc_authors_keep_npc_tag_and_ignore_work_mode_only(
    make_parser, http, body_response, downloader
):
    parser = make_parser(CNBParser)
    parser.cfg.collection.max_comments = 10
    oci_context = {
        "channel": "oci",
        "npc.name": "守约人",
        "npc.avatar": "./assets/keeper.png",
        "npc.slug": "v5.0/npc",
        "npc.sha": "089f4d4b",
        "npc.work_mode": True,
    }
    human = _comment_activity("31", "人工评论", nickname="bnc", username="tumuyan")
    human["payload"]["author_user_context"] = {
        "language": "zh-CN",
        "npc.work_mode": True,
    }
    oci_comment = _comment_activity("32", "NPC 评论")
    oci_comment["payload"]["author_user_context"] = oci_context
    oci_inline_context = {
        **oci_context,
        "npc.name": "hy4flash",
        "npc.avatar": "/assets/hy4.png",
    }
    review = _review_activity("33", "commented", "评审正文")
    review["payload"]["author_user_context"] = oci_context
    review["payload"]["comments"] = [
        {
            "review_id": "33",
            "comment_id": "33",
            "author": {"nickname": "bnc", "username": "tumuyan"},
            "author_user_context": oci_inline_context,
            "body": "行内意见",
            "path": "docs/keeper.md",
            "start_line": 10,
            "created_at": "2026-11-19T05:02:03Z",
            "deleted": False,
        }
    ]
    activities = [human, oci_comment, review]
    http.get.side_effect = [
        body_response(
            json.dumps(
                _pull_payload(
                    comment_count=2, review_count=1, review_comment_count=1
                )
            )
        ),
        body_response(json.dumps(activities)),
    ]

    post = await parser.parse(*parser.search_url(PULL_URL))

    assert [comment.author for comment in post.comments] == [
        "bnc",
        "守约人 NPC",
        "守约人 NPC",
        "hy4flash NPC",
    ]
    avatar_urls = [call.args[0] for call in downloader.download.call_args_list]
    assert (
        "https://cnb.cool/v5.0/npc/-/git/raw/089f4d4b/assets/keeper.png"
        "?max_in_byte=10485760"
    ) in avatar_urls
    assert (
        "https://cnb.cool/v5.0/npc/-/git/raw/089f4d4b/assets/hy4.png"
        "?max_in_byte=10485760"
    ) in avatar_urls
    assert http.get.call_count == 2


@pytest.mark.asyncio
async def test_cnb_oci_npc_without_avatar_uses_npc_icon_fallback(
    make_parser, http, body_response, downloader
):
    parser = make_parser(CNBParser)
    parser.cfg.collection.max_comments = 5
    review = _review_activity("41", "changes_requested", "评审正文")
    review["payload"]["author_user_context"] = {
        "channel": "oci",
        "npc.name": "门下侍中",
        "npc.slug": "i.o/x",
        "npc.sha": "ec0840294f93acb0251bcd65fc0a31edfc4fbdbf",
        "npc.work_mode": True,
    }
    http.get.side_effect = [
        body_response(
            json.dumps(
                _pull_payload(
                    comment_count=0, review_count=1, review_comment_count=0
                )
            )
        ),
        body_response(json.dumps([review])),
    ]

    post = await parser.parse(*parser.search_url(PULL_URL))

    assert post.comments[0].author == "门下侍中 NPC"
    avatar = post.comments[0].avatar
    assert avatar is not None
    assert avatar.path is not None
    assert avatar.path.name == "npc_avatar.png"
    assert avatar.path.is_file()
    assert all(
        call.args[0] != "https://cnb.cool/ai/oci/avatar"
        for call in downloader.download.call_args_list
    )
