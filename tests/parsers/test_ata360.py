"""Exercise the 360 ATA Cloud public report parser."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp import ClientConnectionError
from data.plugins.astrbot_plugin_parser.core.exception import (
    ContentUnavailableError,
)
from data.plugins.astrbot_plugin_parser.core.models import ImageContent, MarkdownContent
from data.plugins.astrbot_plugin_parser.core.parsers import ATA360Parser

TASK_ID = "905471083288576"
REPORT_URL = f"https://ata.360.net/report/{TASK_ID}"
CHINA_TZ = timezone(timedelta(hours=8))


def report_payload() -> dict:
    return {
        "code": 0,
        "message": "Success",
        "data": {
            "info": {
                "id": 905471083288576,
                "is_public": True,
                "filename": "ToDesk_Ins.zip",
                "file_type": "zip",
                "os_env": "Windows,10 Ent LTSC 2021,64位",
                "added_on": "2027-01-02 14:11:16",
                "duration": 166,
                "detect_duration": 231.0,
                "score": 8.2,
                "score_combined": 8.2,
                "dynamic_score": 8.2,
            },
            "target": {
                "file": {
                    "md5": "target-md5",
                    "sha1": "target-sha1",
                    "sha256": "target-sha256",
                    "size": 59373529,
                }
            },
            "zserver": {
                "filesize": 59373529,
                "filetype": "zip",
                "threat_level": 40,
                "md5": "c5d6fb9344b7a2b06936b10e04c10b38",
                "sha1": "525ea010c9eedf5e6045b4366af0ab5d4b203ef2",
                "sha256": (
                    "e5f61ad157922be64fbb3590ce410f9c31aa38b870bb599a91851f0c25c83318"
                ),
            },
            "static_signatures_genre": [
                {
                    "name": "static",
                    "titlezhcn": "静态指标",
                    "data": [
                        {
                            "name": "static_hunting_yara",
                            "descripzhcn": "目标文件命中静态狩猎规则",
                            "markcount": 1,
                        }
                    ],
                }
            ],
            "behavior_signatures_genre": [
                {
                    "name": "browser",
                    "titlezhcn": "浏览器",
                    "data": [
                        {
                            "name": "browser_registry_settings_create",
                            "descripzhcn": "在注册表中修改 Internet Settings 设置",
                            "markcount": 10,
                        }
                    ],
                },
                {
                    "name": "evasion",
                    "titlezhcn": "防御逃避",
                    "data": [
                        {
                            "name": "evasion_process_regsvr32",
                            "descripzhcn": "通过 RegSvr32 命令注册模块",
                            "markcount": 1,
                        }
                    ],
                },
            ],
        },
    }


def tags_payload() -> dict:
    return {
        "code": 0,
        "message": "Success",
        "data": {
            "tags": [
                {"name": "regsvr32", "tagenus": "REGSVR32", "tagzhcn": "REGSVR32"},
                {
                    "name": "http_download",
                    "tagenus": "HTTP DOWNLOAD",
                    "tagzhcn": "HTTP 下载",
                },
                {"name": "outer_net", "tagenus": "OUTER NETWORK", "tagzhcn": "连接外网"},
            ]
        },
    }


def process_payload() -> dict:
    return {
        "code": 0,
        "message": "Success",
        "data": {
            "processes": [
                {"process_name": "ToDesk_Ins.exe", "pid": 2708},
                {"process_name": "ToDesk_Installer.exe", "pid": 4768},
            ]
        },
    }


def shots_payload(*paths: str) -> dict:
    return {"code": 0, "message": "success", "data": {"shots": list(paths)}}


def report_responses(body_response, *shots: str):
    return [
        body_response(json.dumps(report_payload())),
        body_response(json.dumps(tags_payload())),
        body_response(json.dumps(process_payload())),
        body_response(json.dumps(shots_payload(*shots))),
    ]


def test_ata360_enabled_by_default(plugin_dir):
    schema = json.loads(
        (plugin_dir / "_conf_schema.json").read_text(encoding="utf-8-sig")
    )
    template = schema["parsers_template"]["templates"]["ata360"]
    assert template["name"] == "360沙箱云"
    assert template["items"]["enable"]["default"] is True
    entry = next(
        item
        for item in schema["parsers_template"]["default"]
        if item["__template_key"] == "ata360"
    )
    assert entry == {
        "__template_key": "ata360",
        "enable": True,
        "use_proxy": True,
    }


@pytest.mark.asyncio
async def test_ata360_parses_public_report(
    make_parser, http, body_response, downloader
):
    shot_a = f"/api/v1/task/report/download/shots/{TASK_ID}/shot-a"
    shot_b = f"/api/v1/task/report/download/shots/{TASK_ID}/shot-b"
    http.get.side_effect = report_responses(
        body_response, shot_a, shot_a, shot_b
    )
    parser = make_parser(ATA360Parser)

    result = await parser.parse(*parser.search_url(REPORT_URL))

    assert result.platform.name == "ata360"
    assert result.source_id == TASK_ID
    assert result.url == REPORT_URL
    assert result.title == "360沙箱云报告：ToDesk_Ins.zip"
    assert "恶意" in result.summary
    assert "综合评分 8.2/10" in result.summary
    assert "ToDesk_Ins.zip" in result.summary
    assert result.tags == ("REGSVR32", "HTTP 下载", "连接外网")
    assert result.timestamp == int(
        datetime(2027, 1, 2, 14, 11, 16, tzinfo=CHINA_TZ).timestamp()
    )
    assert len(result.contents) == 3
    body, first, second = result.contents
    assert isinstance(body, MarkdownContent)
    assert "判定**：恶意" in body.text
    assert "静态引擎**：未检出" in body.text
    assert "持续时间 231 秒；动态检测 166 秒" in body.text
    assert "c5d6fb9344b7a2b06936b10e04c10b38" in body.text
    assert "目标文件命中静态狩猎规则（1 个事件）" in body.text
    assert "防御逃避：通过 RegSvr32 命令注册模块（1 个事件）" in body.text
    assert "ToDesk_Ins.exe（PID 2708）" in body.text
    assert isinstance(first, ImageContent) and isinstance(second, ImageContent)
    assert first.description == "运行截图 1/2"
    assert second.description == "运行截图 2/2"
    assert [call.args[0] for call in downloader.download.call_args_list] == [
        f"https://ata.360.net{shot_a}",
        f"https://ata.360.net{shot_b}",
    ]
    assert [call.args[0] for call in http.get.call_args_list] == [
        f"https://ata.360.net/api/v1/task/report/overview/{TASK_ID}",
        f"https://ata.360.net/api/v1/task/report/tags/{TASK_ID}",
        f"https://ata.360.net/api/v1/task/report/behavior/process/{TASK_ID}",
        f"https://ata.360.net/api/v1/task/report/shots/{TASK_ID}",
    ]


@pytest.mark.asyncio
async def test_ata360_rejects_missing_report(make_parser, http, body_response):
    http.get.side_effect = [
        body_response(
            json.dumps({"code": 9, "message": "Task not found in es", "data": None})
        )
    ]
    parser = make_parser(ATA360Parser)

    with pytest.raises(ContentUnavailableError, match="不存在或未公开"):
        await parser.parse(*parser.search_url(REPORT_URL))


@pytest.mark.asyncio
async def test_ata360_rejects_private_report(make_parser, http, body_response):
    payload = report_payload()
    payload["data"]["info"]["is_public"] = False
    http.get.side_effect = [body_response(json.dumps(payload))]
    parser = make_parser(ATA360Parser)

    with pytest.raises(ContentUnavailableError, match="未公开分享"):
        await parser.parse(*parser.search_url(REPORT_URL))


@pytest.mark.asyncio
async def test_ata360_keeps_report_when_optional_requests_fail(
    make_parser, http, body_response, downloader
):
    http.get.side_effect = [
        body_response(json.dumps(report_payload())),
        ClientConnectionError(),
        body_response(json.dumps({"code": 9, "message": "missing", "data": None})),
        ClientConnectionError(),
    ]
    parser = make_parser(ATA360Parser)

    result = await parser.parse(*parser.search_url(REPORT_URL))

    assert len(result.contents) == 1
    assert isinstance(result.contents[0], MarkdownContent)
    assert result.tags == ()
    assert "进程列表" not in result.contents[0].text
    assert "REGSVR32" not in result.contents[0].text
    downloader.download.assert_not_called()


@pytest.mark.asyncio
async def test_ata360_filters_untrusted_shot_paths(
    make_parser, http, body_response, downloader
):
    valid = f"/api/v1/task/report/download/shots/{TASK_ID}/valid"
    invalid = [
        "https://evil.example/photo.jpg",
        f"/api/v1/task/report/download/shots/123456/other",
        f"/api/v1/task/report/download/shots/{TASK_ID}/../../secret",
        "//evil.example/photo.jpg",
    ]
    http.get.side_effect = report_responses(
        body_response, invalid[0], valid, *invalid[1:]
    )
    parser = make_parser(ATA360Parser)

    result = await parser.parse(*parser.search_url(REPORT_URL))

    assert len(result.contents) == 2
    assert isinstance(result.contents[1], ImageContent)
    assert result.contents[1].description == "运行截图 1/1"
    assert [call.args[0] for call in downloader.download.call_args_list] == [
        f"https://ata.360.net{valid}"
    ]
