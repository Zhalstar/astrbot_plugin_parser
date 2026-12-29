"""Exercise Gitee parser behavior."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientResponseError

from data.plugins.astrbot_plugin_parser.core.exception import (
    ContentUnavailableError,
    ParseException,
)
from data.plugins.astrbot_plugin_parser.core.models import (
    Author,
    ImageContent,
    MarkdownContent,
    Platform,
    Post,
)
from data.plugins.astrbot_plugin_parser.core.parsers import GiteeParser


@pytest.mark.asyncio
async def test_gitee_preserves_markdown_for_issue_in_the_requested_repository(
    make_parser, http, body_response
):
    parser = make_parser(GiteeParser)
    url = "https://gitee.com/team/repo"
    issue_url = f"{url}/issues/IAB123"
    repo = {
        "id": 42,
        "full_name": "team/repo",
        "public": True,
        "private": False,
        "html_url": f"{url}.git",
        "stargazers_count": 12,
        "forks_count": 3,
    }
    issue = {
        "number": "IAB123",
        "repository": {"id": 99},
        "html_url": issue_url,
        "title": "Issue",
        "body": "> Steps\n\n- Open the project",
    }
    http.get.side_effect = [
        body_response(json.dumps(repo)),
        body_response(json.dumps(issue)),
        body_response(json.dumps(repo)),
        body_response(
            json.dumps({**issue, "repository": {"id": 42}, "security_hole": True})
        ),
        body_response(json.dumps(repo)),
        body_response(json.dumps({**issue, "repository": {"id": 42}})),
        body_response(json.dumps(repo)),
    ]
    with pytest.raises(ContentUnavailableError):
        await parser.parse(*parser.search_url(issue_url))
    with pytest.raises(ContentUnavailableError):
        await parser.parse(*parser.search_url(issue_url))

    result = await parser.parse(*parser.search_url(issue_url))
    assert result.favorite_count is None
    (body,) = result.contents
    assert isinstance(body, MarkdownContent) and body.text == issue["body"]
    project = await parser.parse(*parser.search_url(url))
    assert project.favorite_count == 12
    assert project.extra["info"] == "Fork 3"


@pytest.fixture
def public_repo():
    return {
        "id": 42,
        "full_name": "team/repo",
        "public": True,
        "private": False,
        "html_url": "https://gitee.com/team/repo.git",
    }


@pytest.mark.asyncio
async def test_gitee_issue_keeps_ordered_images_and_pages_replies(
    make_parser, http, body_response, response, downloader, public_repo
):
    parser = make_parser(GiteeParser)
    parser.cfg.collection.max_comments = 2
    url = "https://gitee.com/team/repo/issues/IAB123"
    image = "https://foruda.gitee.com/images/issue.png"
    avatar = "https://foruda.gitee.com/avatar/author.png"
    issue = {
        "id": 19,
        "number": "IAB123",
        "repository": {"id": 42},
        "html_url": url,
        "title": "Issue",
        "body": f"Before\n\n![Screenshot]({image})\n\nAfter\n\n![External](https://example.com/untrusted.png)",
        "user": {"id": 12, "login": "author", "avatar_url": avatar},
        "created_at": "2026-01-01T08:00:00+08:00",
        "updated_at": "2026-01-01T08:00:30+08:00",
        "comments": 3,
    }
    http.get.side_effect = [
        body_response(json.dumps(public_repo)),
        body_response(json.dumps(issue)),
        response(
            [
                {
                    "id": 11,
                    "body": f"Before\n\n![Screenshot]({image})\n\nAfter",
                    "user": {"login": "alice"},
                },
                {
                    "id": 12,
                    "body": "First reply",
                    "in_reply_to_id": 11,
                    "user": {"login": "bob"},
                },
            ],
            headers={"total_count": "3", "total_page": "2"},
        ),
        response(
            [
                {
                    "id": 13,
                    "body": "Later reply",
                    "in_reply_to_id": 11,
                    "in_reply_to_user": {"login": "alice"},
                }
            ],
            headers={"total_count": "3", "total_page": "2"},
        ),
    ]

    post = await parser.parse(*parser.search_url(f" {url}?from=chat#details "))
    assert post.url == url
    assert post.title == "Issue"
    assert post.author.name == "author"
    assert post.author.avatar is not None
    assert post.updated_at - post.timestamp == 30
    assert post.comment_count == 3
    before, screenshot, after = post.contents
    assert before.text == "Before"
    assert isinstance(screenshot, ImageContent) and screenshot.alt == "Screenshot"
    assert after.text == "After"
    (root,) = post.comments
    before, screenshot, after = root.contents
    assert before.text.strip() == "Before"
    assert isinstance(screenshot, ImageContent)
    assert after.text.strip() == "After"
    (reply,) = root.replies
    assert (reply.source_id, reply.reply_id, reply.reply_name) == ("12", "11", "alice")
    assert {call.args[0] for call in downloader.download.call_args_list} == {
        image,
        avatar,
    }

    assert post.comment_thread.next_position == 2
    page = await parser.get_comment_page(post.comment_thread, 2)
    assert page.next_position is None
    (later,) = page.items
    assert (later.source_id, later.reply_id, later.reply_name) == ("13", "11", "alice")
    assert [call.kwargs["params"] for call in http.get.call_args_list[2:]] == [
        {"page": 1, "per_page": 2},
        {"page": 2, "per_page": 2},
    ]


@pytest.mark.asyncio
async def test_gitee_pull_reads_normal_and_inline_comments(
    make_parser, http, body_response, response, public_repo
):
    parser = make_parser(GiteeParser)
    parser.cfg.collection.max_comments = 2
    url = "https://gitee.com/team/repo/pulls/7"
    pr = {
        "id": 23,
        "number": 7,
        "base": {"repo": {"id": 42}},
        "html_url": url,
        "title": "Fix a typo",
        "state": "open",
        "body": "> Updated description",
        "comments": 0,
        "api_reviewers": [{"accept": True}, {"accept": False}],
    }
    http.get.side_effect = [
        body_response(json.dumps(public_repo)),
        body_response(json.dumps(pr)),
        response(
            [
                {"id": 11, "body": "Looks good", "comment_type": "pr_comment"},
                {
                    "id": 12,
                    "body": "Check this line",
                    "comment_type": "diff_comment",
                    "path": "docs/guide.md",
                    "new_line": 17,
                    "resolved": True,
                },
            ],
            headers={"total_count": "2", "total_page": "1"},
        ),
    ]

    post = await parser.parse(*parser.search_url(url))
    assert post.title == "Fix a typo"
    assert post.source_id == "23"
    body, review = post.contents
    assert isinstance(body, MarkdownContent) and body.text == "> Updated description"
    assert review.text == "审查通过 1/2"
    assert post.comment_count == 2
    assert post.comment_thread.state == "end"
    general, inline = post.comments
    assert general.text.strip() == "Looks good"
    assert inline.text.strip().splitlines() == [
        "docs/guide.md:17 · 已解决",
        "Check this line",
    ]
    assert (
        http.get.call_args.args[0]
        == "https://gitee.com/api/v5/repos/team/repo/pulls/7/comments"
    )


@pytest.mark.asyncio
async def test_gitee_pull_falls_back_when_initial_comment_api_is_rate_limited(
    make_parser, http, body_response, response, public_repo
):
    parser = make_parser(GiteeParser)
    parser.cfg.collection.max_comments = 2
    url = "https://gitee.com/team/repo/pulls/7"
    http.get.side_effect = [
        body_response(json.dumps(public_repo)),
        body_response(
            json.dumps(
                {
                    "id": 23,
                    "number": 7,
                    "base": {"repo": {"id": 42}},
                    "html_url": url,
                    "title": "Fix a typo",
                    "body": "API description",
                }
            )
        ),
        response(status=429),
        body_response(
            json.dumps(
                {
                    "pr_id": 23,
                    "count": 2,
                    "list": [
                        {
                            "type": "pullrequest_note",
                            "id": 31,
                            "data": {"note": "One web comment"},
                        }
                    ],
                }
            )
        ),
    ]

    post = await parser.parse(*parser.search_url(url))

    (body,) = post.contents
    assert isinstance(body, MarkdownContent) and body.text == "API description"
    assert post.comment_count == 2
    assert post.comment_thread.state == "preview_only"
    assert post.comment_thread.next_position is None
    (comment,) = post.comments
    assert comment.text.strip() == "One web comment"


@pytest.mark.asyncio
@pytest.mark.parametrize("repo_id, private", [(99, False), (42, True)])
async def test_gitee_pull_validates_repository_and_visibility_before_comments(
    make_parser, http, body_response, public_repo, repo_id, private
):
    parser = make_parser(GiteeParser)
    parser.cfg.collection.max_comments = 2
    url = "https://gitee.com/team/repo/pulls/7"
    pr = {
        "number": 7,
        "base": {"repo": {"id": repo_id}},
        "html_url": url,
        "title": "Pull request",
        "security_hole": private,
    }
    http.get.side_effect = [
        body_response(json.dumps(public_repo)),
        body_response(json.dumps(pr)),
    ]

    with pytest.raises(ContentUnavailableError):
        await parser.parse(*parser.search_url(url))
    assert http.get.call_count == 2


@pytest.mark.asyncio
async def test_gitee_preserves_post_and_retries_when_comment_request_fails(
    make_parser, http, body_response, response, public_repo
):
    parser = make_parser(GiteeParser)
    parser.cfg.collection.max_comments = 1
    url = "https://gitee.com/team/repo/issues/IAB123"
    issue = {
        "id": 19,
        "number": "IAB123",
        "repository": {"id": 42},
        "html_url": url,
        "title": "Issue",
        "body": "Description",
        "comments": 1,
    }
    http.get.side_effect = [
        body_response(json.dumps(public_repo)),
        body_response(json.dumps(issue)),
        response(status=503),
        response(status=404),
        response([{"id": 21, "body": "Comment"}], headers={"total_count": "1"}),
    ]

    post = await parser.parse(*parser.search_url(url))
    (body,) = post.contents
    assert isinstance(body, MarkdownContent) and body.text == "Description"
    assert post.comment_count == 1
    assert post.comment_thread.state == "retry_first"
    page = await parser.get_comment_page(post.comment_thread, None)
    assert page.items[0].text.strip() == "Comment"
    assert page.next_position is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "project_badge",
    [
        '<span class="project-title"><i class="icon-project-public"></i></span>',
        '<a class="ui small label git-project-gvp-badge" href="/gvp">GVP</a>',
    ],
    ids=["public-icon", "gvp-badge"],
)
async def test_gitee_rate_limited_issue_reads_public_markdown_and_media(
    make_parser, http, body_response, response, project_badge, downloader
):
    parser = make_parser(GiteeParser)
    parser.cfg.collection.max_comments = 2
    url = "https://gitee.com/team/repo/issues/IAB123"
    http.get.side_effect = [
        response(status=403, html="403 Forbidden (Rate Limit Exceeded)"),
        body_response(
            f"""<head><meta property="og:url" content="{url}"></head>
            <body class="issues_show">
            <div class="git-project-header"><h2 class="git-project-title">
              {project_badge}
            </h2></div>
            <div id="git-issue">
              <span id="git-issue-title">Render Markdown</span>
              <button id="issue-number-button">#IAB123</button>
              <div class="git-issue-meta"><a class="author" data-username="alice" href="/alice"></a>
                <div class="created_at"><span>2025-04-12 18:24</span></div>
              </div>
              <div class="git-issue-description" type="Issue" typeid="19">
                <rich-markdown-renderer><textarea class="content">Before

![Screenshot](https://foruda.gitee.com/images/issue.png)

After</textarea></rich-markdown-renderer>
              </div>
              <h3 class="issue-comments-header"><span class="count">3</span></h3>
              <div class="git-issue-participates">
                <img class="participant-item" data-username="bob" src="https://foruda.gitee.com/avatar/bob.png">
                <img class="participant-item" data-username="alice" src="https://foruda.gitee.com/avatar/alice.png">
              </div>
            </div>
            </body>"""
        ),
        body_response(
            """<div class="single-comment-wrapper" data-note-id="31"
                 data-discussion="discussion-issue-19-" data-username="bob"
                 data-created-at="1744453440000.0">
                 <div class="header">
                   <img class="head-img" src="https://foruda.gitee.com/avatar/bob.png">
                 </div>
                 <div class="note-content markdown-body">
                   <rich-markdown-renderer><textarea class="content">A comment</textarea></rich-markdown-renderer>
                 </div>
               </div>
               <div class="single-comment-wrapper" data-note-id="32"
                 data-discussion="discussion-issue-19-" data-username="alice" data-parent-id="31">
                 <div class="note-content markdown-body"><p>A reply</p></div>
               </div>
               <div class="single-comment-wrapper" data-note-id="33"
                 data-discussion="discussion-issue-99-" data-username="eve">
                 <div class="note-content markdown-body"><p>Another issue</p></div>
               </div>"""
        ),
    ]

    post = await parser.parse(*parser.search_url(url))
    assert post.source_id == "19"
    assert post.title == "Render Markdown"
    assert post.author.name == "alice"
    assert post.author.profile_url == "https://gitee.com/alice"
    assert post.author.avatar is not None
    downloaded_urls = {call.args[0] for call in downloader.download.call_args_list}
    assert "https://foruda.gitee.com/avatar/alice.png" in downloaded_urls
    assert post.timestamp == 1744453440
    before, image, after = post.contents
    assert before.text == "Before"
    assert isinstance(image, ImageContent) and image.alt == "Screenshot"
    assert after.text == "After"
    assert post.comment_count == 3
    assert post.comment_thread.state == "preview_only"
    (comment,) = post.comments
    assert comment.author == "bob" and comment.text.strip() == "A comment"
    assert comment.avatar is not None
    assert "https://foruda.gitee.com/avatar/bob.png" in downloaded_urls
    assert comment.timestamp == 1744453440
    (reply,) = comment.replies
    assert reply.reply_name == "bob" and reply.text.strip() == "A reply"


@pytest.mark.asyncio
async def test_gitee_rate_limited_pull_reads_public_conversations(
    make_parser, http, body_response, response, public_repo
):
    parser = make_parser(GiteeParser)
    parser.cfg.collection.max_comments = 1
    url = "https://gitee.com/team/repo/pulls/7"
    http.get.side_effect = [
        body_response(json.dumps(public_repo)),
        response(status=429),
        body_response(
            f"""<head><meta property="og:url" content="{url}"></head>
            <body class="pull_requests_show">
            <div class="git-project-header"><h2 class="git-project-title">
              <span class="project-title"><i class="icon-project-public"></i></span>
            </h2></div>
            <div class="pull-request__subject">
              <strong class="js-pull-request-title">Fix a typo</strong>
              <div class="js-pull-request-body">
                <div class="markdown-body" type="PullRequest" type-id="23">
                  <rich-markdown-renderer><textarea class="content">Description</textarea></rich-markdown-renderer>
                </div>
              </div>
            </div>
            <div id="pull-request-tabs"><a data-nav="comments"><span class="pr_notes_count">3</span></a></div>
            </body>"""
        ),
        body_response(
            json.dumps(
                {
                    "pr_id": 23,
                    "count": 3,
                    "list": [
                        {"type": "operate_log", "content": "Changed status"},
                        {
                            "type": "pullrequest_note",
                            "id": 31,
                            "data": {"note": "Looks good"},
                            "author": {"username": "alice"},
                            "descendants": [
                                {
                                    "type": "pullrequest_note",
                                    "id": 32,
                                    "data": {"note": "Thanks"},
                                }
                            ],
                        },
                        {
                            "item_kind": "diff_position",
                            "position": {"new_path": "docs/guide.md", "new_line": 17},
                            "resolved_state": True,
                            "notes": [
                                {
                                    "type": "pullrequest_note",
                                    "id": 33,
                                    "data": {"note": "Check this line"},
                                }
                            ],
                        },
                    ],
                }
            )
        ),
    ]

    post = await parser.parse(*parser.search_url(url))
    assert post.source_id == "23"
    assert post.title == "Fix a typo"
    (description,) = post.contents
    assert (
        isinstance(description, MarkdownContent) and description.text == "Description"
    )
    assert post.comment_count == 3
    assert post.comment_thread.state == "end"
    ordinary, inline = post.comments
    assert ordinary.text.strip() == "Looks good"
    assert ordinary.replies[0].text.strip() == "Thanks"
    assert ordinary.replies[0].reply_name == "alice"
    assert inline.text.strip().splitlines() == [
        "docs/guide.md:17 · 已解决",
        "Check this line",
    ]


@pytest.mark.asyncio
async def test_gitee_rate_limit_fallback_requires_public_repository_header(
    make_parser, http, body_response, response
):
    parser = make_parser(GiteeParser)
    url = "https://gitee.com/team/repo"
    http.get.side_effect = [
        response(status=429),
        body_response(
            f"""<head><meta property="og:url" content="{url}"></head>
            <body class="projects_show">
            <div class="git-project-header"><h2 class="git-project-title">
              <span class="project-title"><i class="icon-project-private"></i></span>
            </h2></div>
            <div class="markdown-body"><i class="icon-project-public"></i>
              <a class="git-project-gvp-badge" href="/gvp">GVP</a>
            </div>
            </body>"""
        ),
    ]

    with pytest.raises(ContentUnavailableError):
        await parser.parse(*parser.search_url(url))


@pytest.mark.asyncio
async def test_gitee_ordinary_forbidden_response_does_not_trigger_fallback(
    make_parser, http, response
):
    parser = make_parser(GiteeParser)
    reply = response(status=403, html="403 Forbidden")
    reply.raise_for_status.side_effect = ClientResponseError(None, (), status=403)
    http.get.side_effect = [reply]

    with pytest.raises(ClientResponseError) as error:
        await parser.parse(*parser.search_url("https://gitee.com/team/repo"))
    assert error.value.status == 403
    assert http.get.call_count == 1


@pytest.mark.asyncio
async def test_gitee_search_maps_widget_hits_and_uses_offset(
    make_parser, http, response
):
    parser = make_parser(GiteeParser)
    url = "https://gitee.com/y_project/RuoYi"
    http.get.side_effect = None
    http.get.return_value = response(
        {
            "hits": {
                "hits": [
                    {
                        "fields": {
                            "id": [3116848],
                            "url": [url],
                            "description": ["RuoYi"],
                            "count.star": [42],
                        }
                    },
                    {"fields": {"id": [42], "url": [f"{url}/issues/IABC"]}},
                ]
            }
        }
    )

    assert parser.supports_search
    assert await parser.search("  RuoYi  ", page=3, count=2) == [
        Post(
            Platform("gitee", "Gitee"),
            contents=None,
            source_id="3116848",
            title="y_project/RuoYi",
            url=url,
            summary="RuoYi",
            author=Author("y_project"),
            favorite_count=42,
        )
    ]
    assert http.get.call_args.args == (
        "https://so.gitee.com/v1/search/widget/wong1slagnlmzwvsu5ya",
    )
    assert http.get.call_args.kwargs["params"] == {"q": "RuoYi", "from": 4, "size": 2}


@pytest.mark.asyncio
async def test_gitee_search_retries_same_public_query_on_405(
    make_parser, http, response, monkeypatch
):
    parser = make_parser(GiteeParser)
    http.get.side_effect = None
    http.get.return_value = response(status=405)
    process = SimpleNamespace(
        returncode=0,
        communicate=AsyncMock(
            return_value=(
                b'{"hits":{"hits":[{"fields":{"id":[42],'
                b'"url":["https://gitee.com/example/project"]}}]}}',
                None,
            )
        ),
    )
    run_curl = AsyncMock(return_value=process)
    monkeypatch.setattr("asyncio.create_subprocess_exec", run_curl)

    results = await parser.search("RuoYi & demo", page=2, count=5)

    assert [item.title for item in results] == ["example/project"]
    args = run_curl.await_args.args
    assert args[-1] == (f"{http.get.call_args.args[0]}?q=RuoYi+%26+demo&from=5&size=5")


@pytest.mark.asyncio
async def test_git_search_rejects_unexpected_response(make_parser, http, response):
    parser = make_parser(GiteeParser)
    http.get.side_effect = None
    http.get.return_value = response({"hits": {"total": {"value": 0}}})

    with pytest.raises(ParseException, match="无效结果"):
        await parser.search("example")
