"""Exercise GitLab parser behavior."""

import json

import pytest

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
from data.plugins.astrbot_plugin_parser.core.parsers import GitLabParser
from data.plugins.astrbot_plugin_parser.core.utils.markdown import render_markdown


@pytest.mark.asyncio
async def test_gitlab_nested_project_excludes_confidential_work_items(
    make_parser, http, body_response
):
    parser = make_parser(GitLabParser)
    url = "https://gitlab.com/namespace/subgroup/project"
    project = {
        "id": 42,
        "path_with_namespace": "namespace/subgroup/project",
        "visibility": "public",
        "web_url": url,
        "star_count": 11,
    }
    issue_url = f"{url}/-/work_items/1"
    issue = {
        "project_id": 42,
        "iid": 1,
        "confidential": True,
        "issue_type": "issue",
        "web_url": issue_url,
        "title": "Issue",
        "description": "> Steps\n\n- Open the project",
    }
    http.get.side_effect = [
        body_response(json.dumps(project)),
        body_response(json.dumps(issue)),
        body_response(json.dumps(project)),
        body_response(json.dumps({**issue, "confidential": False})),
        body_response(json.dumps(project)),
    ]
    with pytest.raises(ContentUnavailableError):
        await parser.parse(*parser.search_url(issue_url))
    result = await parser.parse(*parser.search_url(issue_url))

    assert result.url == issue_url
    assert result.title == "Issue"
    assert result.favorite_count is None
    (body,) = result.contents
    assert isinstance(body, MarkdownContent) and body.text == issue["description"]
    assert (
        http.get.call_args_list[0].args[0].endswith("/namespace%2Fsubgroup%2Fproject")
    )
    repository = await parser.parse(*parser.search_url(url))
    assert repository.favorite_count == 11
    assert not repository.extra.get("info")


@pytest.fixture
def public_project():
    return {
        "id": 42,
        "path_with_namespace": "namespace/subgroup/project",
        "visibility": "public",
        "web_url": "https://gitlab.com/namespace/subgroup/project",
    }


@pytest.mark.asyncio
async def test_gitlab_text_only_issue_links_resolve_on_gitlab(
    make_parser, http, body_response, public_project
):
    parser = make_parser(GitLabParser)
    url = f"{public_project['web_url']}/-/work_items/1"
    http.get.side_effect = [
        body_response(json.dumps(public_project)),
        body_response(
            json.dumps(
                {
                    "id": 91,
                    "iid": 1,
                    "project_id": 42,
                    "confidential": False,
                    "issue_type": "issue",
                    "web_url": url,
                    "title": "Issue",
                    "description": "[Comment](#note_42) and [related issue](/other/project/-/issues/2)",
                }
            )
        ),
    ]

    post = await parser.parse(*parser.search_url(url))
    (body,) = post.contents
    assert isinstance(body, MarkdownContent)
    rendered = "".join(render_markdown(body.text))
    assert f'href="{url}#note_42"' in rendered
    assert 'href="https://gitlab.com/other/project/-/issues/2"' in rendered


@pytest.mark.asyncio
async def test_gitlab_issue_keeps_images_and_pages_individual_and_threaded_notes(
    make_parser, http, body_response, response, downloader, public_project
):
    parser = make_parser(GitLabParser)
    parser.cfg.collection.max_comments = 2
    project_url = public_project["web_url"]
    url = f"{project_url}/-/work_items/1"
    upload = "uploads/df7bf360bc817608f9e4bd8bc9d23609/issue.png"
    issue = {
        "id": 91,
        "iid": 1,
        "project_id": 42,
        "confidential": False,
        "issue_type": "issue",
        "web_url": url,
        "title": "Issue",
        "description": f"Before\n\n![Screenshot](/{upload})\n\nAfter",
        "user_notes_count": 4,
        "upvotes": 3,
        "updated_at": "2026-01-01T00:00:00Z",
        "author": {
            "name": "Alice",
            "avatar_url": "/uploads/-/system/user/avatar/1/alice.png",
        },
    }
    note = {
        "project_id": 42,
        "noteable_id": 91,
        "noteable_iid": 1,
        "noteable_type": "Issue",
        "author": {"name": "Alice"},
    }
    http.get.side_effect = [
        body_response(json.dumps(public_project)),
        body_response(json.dumps(issue)),
        response(
            [
                {
                    "individual_note": True,
                    "notes": [
                        {**note, "id": 11, "note_html": "<p>First</p>"},
                        {**note, "id": 12, "note_html": "<p>Second</p>"},
                        {
                            **note,
                            "id": 13,
                            "note_html": "<p>Internal</p>",
                            "internal": True,
                        },
                    ],
                },
            ],
            headers={"X-Next-Page-Cursor": "next-cursor"},
        ),
        response(
            [
                {
                    "individual_note": False,
                    "notes": [
                        {**note, "id": 14, "note": "Thread"},
                        {**note, "id": 15, "note": "Reply"},
                        {
                            **note,
                            "id": 16,
                            "noteable_id": 92,
                            "note": "Different issue",
                        },
                    ],
                }
            ]
        ),
    ]

    post = await parser.parse(*parser.search_url(url))
    assert post.url == url
    assert post.author.avatar is not None
    assert post.like_count == 3 and post.comment_count == 4
    assert post.updated_at == 1767225600
    before, image, after = post.contents
    assert before.text == "Before" and after.text == "After"
    assert isinstance(image, ImageContent) and image.alt == "Screenshot"
    assert f"https://gitlab.com/-/project/42/{upload}" in [
        call.args[0] for call in downloader.download.call_args_list
    ]
    assert [c.text.strip() for c in post.comments] == ["First", "Second"]
    assert all(not c.replies for c in post.comments)
    assert post.comment_thread.next_position == "next-cursor"
    assert http.get.call_args.args[0] == f"{project_url}/-/issues/1/discussions.json"
    assert http.get.call_args.kwargs["params"] == {"notes_filter": 1, "per_page": 2}

    page = await parser.get_comment_page(post.comment_thread, "next-cursor")
    assert page.next_position is None
    (root,) = page.items
    (reply,) = root.replies
    assert root.text.strip() == "Thread" and reply.text.strip() == "Reply"
    assert (reply.reply_id, reply.reply_name) == ("14", "Alice")
    assert http.get.call_args.kwargs["params"]["cursor"] == "next-cursor"


@pytest.mark.asyncio
async def test_gitlab_merge_request_reads_inline_review_and_approvals(
    make_parser, http, body_response, response, public_project
):
    parser = make_parser(GitLabParser)
    parser.cfg.collection.max_comments = 2
    url = f"{public_project['web_url']}/-/merge_requests/7"
    mr = {
        "id": 92,
        "iid": 7,
        "project_id": 42,
        "source_project_id": 99,
        "target_project_id": 42,
        "web_url": url,
        "title": "Fix a typo",
        "description": "> Updated description",
        "user_notes_count": 2,
    }
    note = {
        "project_id": 42,
        "noteable_id": 92,
        "noteable_iid": 7,
        "noteable_type": "MergeRequest",
        "author": {"name": "Reviewer"},
    }
    http.get.side_effect = [
        body_response(json.dumps(public_project)),
        body_response(json.dumps(mr)),
        response(
            [
                {
                    "individual_note": False,
                    "diff_discussion": True,
                    "resolved": True,
                    "position": {
                        "old_path": "docs/old.md",
                        "old_line": 17,
                        "new_path": "docs/new.md",
                    },
                    "notes": [
                        {**note, "id": 31, "note": "Check this deletion"},
                        {**note, "id": 32, "note": "Done"},
                    ],
                }
            ]
        ),
        body_response(
            json.dumps(
                {
                    "id": 92,
                    "approved_by": [{"user": {"id": 16}}],
                    "approvals_required": 2,
                }
            )
        ),
    ]

    post = await parser.parse(*parser.search_url(f"{url}?from=chat#note_31"))
    assert post.title == "Fix a typo" and post.url == url
    body, approvals = post.contents
    assert isinstance(body, MarkdownContent) and body.text == mr["description"]
    assert approvals.text == "审查通过 1/2"
    (root,) = post.comments
    assert root.text.strip().splitlines() == [
        "docs/old.md:17 · 已解决",
        "Check this deletion",
    ]
    assert root.replies[0].text.strip() == "Done"
    assert post.comment_thread.state == "end"


@pytest.mark.asyncio
async def test_gitlab_merge_request_keeps_body_when_comments_and_approvals_fail(
    make_parser, http, body_response, response, public_project
):
    parser = make_parser(GitLabParser)
    parser.cfg.collection.max_comments = 2
    url = f"{public_project['web_url']}/-/merge_requests/7"
    mr = {
        "id": 92,
        "iid": 7,
        "project_id": 42,
        "web_url": url,
        "title": "Fix a typo",
        "description": "Public description",
        "user_notes_count": 3,
    }
    http.get.side_effect = [
        body_response(json.dumps(public_project)),
        body_response(json.dumps(mr)),
        response(status=429),
        response(status=404),
    ]

    post = await parser.parse(*parser.search_url(url))
    (body,) = post.contents
    assert body.text == "Public description"
    assert post.comment_count == 3
    assert post.comment_thread.state == "retry_first"


@pytest.mark.asyncio
async def test_gitlab_search_maps_nested_projects_and_sorts_by_stars(
    make_parser, http, response
):
    parser = make_parser(GitLabParser)
    url = "https://gitlab.com/gitlab-org/charts/gitlab-runner"
    http.get.side_effect = None
    http.get.return_value = response(
        [
            {"id": 42, "web_url": url, "description": None, "star_count": 0},
            {"id": 43, "web_url": f"{url}/-/issues/1"},
        ]
    )

    assert parser.supports_search
    assert await parser.search("gitlab-runner", page=2, count=2) == [
        Post(
            Platform("gitlab", "GitLab"),
            contents=None,
            source_id="42",
            title="gitlab-org/charts/gitlab-runner",
            url=url,
            author=Author("gitlab-org/charts"),
            favorite_count=0,
        )
    ]
    assert http.get.call_args.args == ("https://gitlab.com/api/v4/projects",)
    assert http.get.call_args.kwargs["params"] == {
        "search": "gitlab-runner",
        "visibility": "public",
        "simple": "true",
        "order_by": "star_count",
        "sort": "desc",
        "page": 2,
        "per_page": 2,
    }


@pytest.mark.asyncio
async def test_git_search_rejects_unexpected_response(make_parser, http, response):
    parser = make_parser(GitLabParser)
    http.get.side_effect = None
    http.get.return_value = response({"hits": {"total": {"value": 0}}})

    with pytest.raises(ParseException, match="无效结果"):
        await parser.search("example")
