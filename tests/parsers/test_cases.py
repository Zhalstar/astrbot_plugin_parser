"""Check every maintained input with its platform's registered matchers."""

import pytest

from data.plugins.astrbot_plugin_parser.core.exception import ParseException
from data.plugins.astrbot_plugin_parser.tests.parsers.cases import CASES, PARSERS, Case


@pytest.mark.parametrize(
    ("platform", "case"),
    [
        pytest.param(platform, case, id=f"{platform}.{name}")
        for platform, entries in CASES.items()
        for name, case in entries.items()
    ],
)
def test_platform_accepts_input(platform: str, case: Case):
    PARSERS[platform].search_url(case.url)


@pytest.mark.parametrize(
    ("platform", "case_name"),
    [("github", "repository"), ("gitee", "issue"), ("gitlab", "work_item")],
)
def test_repository_links_must_be_sent_on_their_own(platform: str, case_name: str):
    parser = PARSERS[platform]
    url = CASES[platform][case_name].url
    parser.search_url(f"  {url}?source=chat#details  ")
    with pytest.raises(ParseException):
        parser.search_url(f"See {url}")
    with pytest.raises(ParseException):
        parser.search_url(f"{url} for details")
