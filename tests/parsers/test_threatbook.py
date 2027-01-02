"""Exercise the ThreatBook Cloud Sandbox public report parser."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp import ClientConnectionError
from data.plugins.astrbot_plugin_parser.core.exception import ContentUnavailableError
from data.plugins.astrbot_plugin_parser.core.models import ImageContent, MarkdownContent
from data.plugins.astrbot_plugin_parser.core.parsers import ThreatBookParser

SHA256 = "e5f61ad157922be64fbb3590ce410f9c31aa38b870bb599a91851f0c25c83318"
REPORT_URL = f"https://s.threatbook.com/report/file/{SHA256}"
SANDBOX_TYPE = "win10_1903_enx64_office2016"
CHINA_TZ = timezone(timedelta(hours=8))


def summary_payload() -> dict:
    return {
        "response_code": 0,
        "verbose_msg": "OK",
        "data": {
            "file_name": "ToDesk_Ins.zip",
            "threat_level": "malicious",
            "threat_score": 0,
            "detectionCount": "4",
            "engineCount": "28",
            "md5": "c5d6fb9344b7a2b06936b10e04c10b38",
            "sha1": "525ea010c9eedf5e6045b4366af0ab5d4b203ef2",
            "sample_sha256": SHA256,
            "description": "属CobaltStrike木马。",
            "scene": ["网络黑产"],
            "virusType": "恶意软件",
            "virusFamily": "Cybercrime",
            "file_size": 59373529,
            "file_type": "Zip",
            "firstSubmitTime": "2027/01/02",
            "lastSubmitTime": "2027/01/02",
            "lastDetectionTime": "2027/01/02 14:17:52",
            "sandbox_types": ["Win10(1903 64bit,Office2016)"],
        },
    }


def status_payload() -> dict:
    return {
        "response_code": 0,
        "verbose_msg": "OK",
        "data": {
            "sandboxes": [
                {
                    "type": SANDBOX_TYPE,
                    "status": "finished",
                    "msg": "OK",
                    "display": "Win10(1903 64bit,Office2016)",
                }
            ]
        },
    }


def engines_payload() -> dict:
    return {
        "response_code": 0,
        "verbose_msg": "OK",
        "data": {
            "total": 28,
            "report_num": 4,
            "engine_result": [
                {
                    "result": "Trojan.Win32.Shellcode.xzx",
                    "engine": "Kaspersky",
                    "engine_desc": "卡巴斯基（Kaspersky）",
                },
                {"result": "safe", "engine": "Avast", "engine_desc": "Avast"},
                {
                    "result": "QD:Trojan.GenericKDQ.EA53220BD9",
                    "engine": "GDATA",
                    "engine_desc": "GDATA",
                },
            ],
        },
    }


def static_payload() -> dict:
    return {
        "response_code": 0,
        "verbose_msg": "OK",
        "data": {
            "baseInfo": {
                "文件类型(Magic)": "Zip archive data, compression method=AES Encrypted",
                "Tags": "zip,contains_pe",
                "IsEncrypted": True,
                "password": "123",
            },
            "zip": {
                "subFile": [
                    {
                        "Path": "ToDesk_Ins.exe",
                        "file_type": (
                            "PE32 executable (GUI) Intel 80386, UPX compressed"
                        ),
                        "Size": "59433655",
                        "SHA256": (
                            "4ec55437beb3c19bfd917db669054e1f69146852e56f2e8"
                            "cdb17c5f22059b519"
                        ),
                        "threat_level": "malicious",
                        "me_ratio": "8/28",
                    }
                ]
            },
        },
    }


def process_payload(*shots: str) -> dict:
    return {
        "response_code": 0,
        "verbose_msg": "OK",
        "data": {
            "process_flow": [
                {
                    "process_name": "ToDesk_Ins.exe",
                    "signatures": [
                        {
                            "name": "create_file_intemp",
                            "severity": 1,
                            "description": json.dumps(
                                {"en": "Creates a file", "cn": "在临时目录中创建文件"},
                                ensure_ascii=False,
                            ),
                        },
                        {
                            "name": "antivm_queries_computername",
                            "severity": 1,
                            "description": '{"en": "Queries for the computername"}',
                        },
                    ],
                },
                {
                    "process_name": "regsvr32.exe",
                    "signatures": [
                        {
                            "name": "suspicious_dll_reflective",
                            "severity": 3,
                            "description": '{"cn": "疑似DLL反射加载"}',
                        }
                    ],
                },
            ],
            "process_details": [
                {
                    "process_name": "ToDesk_Ins.exe",
                    "pid": 3596,
                    "ppid": 4080,
                    "process_path": (
                        r"C:\Users\Administrator\Desktop\ToDesk_Ins\ToDesk_Ins.exe"
                    ),
                },
                {
                    "process_name": "regsvr32.exe",
                    "pid": 6780,
                    "ppid": 3596,
                    "process_path": r"C:\Windows\System32\regsvr32.exe",
                },
            ],
            "screen_shots": [{"path": path} for path in shots],
        },
    }


def dropped_payload() -> dict:
    return {
        "response_code": 0,
        "verbose_msg": "OK",
        "data": {
            "total": 1,
            "items": [
                {
                    "file_name": "11安装.exe",
                    "file_path": r"C:\Users\Administrator\AppData\Local\Temp\11安装.exe",
                    "size": 15403891,
                    "multi_engines": "11/28",
                    "threat_level": "malicious",
                    "sha256": (
                        "c872f523515a75a73e7025db64bc38e2bd0e823d8bfd470"
                        "70e446795d493ca83"
                    ),
                }
            ],
        },
    }


def memdump_payload() -> dict:
    return {
        "response_code": 0,
        "verbose_msg": "OK",
        "data": {
            "total": 1,
            "items": [
                {
                    "file_name": "788_1200_1_01dd9a808674dd08",
                    "size": 1431552,
                    "multi_engines": "5/28",
                    "threat_level": "malicious",
                    "detected_type": "Unpacked PE Image: 64-bit DLL",
                }
            ],
        },
    }


def report_responses(body_response, *shots: str):
    return [
        body_response(json.dumps(summary_payload())),
        body_response(json.dumps(status_payload())),
        body_response(json.dumps(engines_payload())),
        body_response(json.dumps(static_payload())),
        body_response(json.dumps(process_payload(*shots))),
        body_response(json.dumps(dropped_payload())),
        body_response(json.dumps(memdump_payload())),
    ]


def test_threatbook_enabled_by_default(plugin_dir):
    schema = json.loads(
        (plugin_dir / "_conf_schema.json").read_text(encoding="utf-8-sig")
    )
    template = schema["parsers_template"]["templates"]["threatbook"]
    assert template["name"] == "微步云沙箱"
    assert template["items"]["enable"]["default"] is True
    entry = next(
        item
        for item in schema["parsers_template"]["default"]
        if item["__template_key"] == "threatbook"
    )
    assert entry == {
        "__template_key": "threatbook",
        "enable": True,
        "use_proxy": False,
    }


@pytest.mark.asyncio
async def test_threatbook_parses_public_report(
    make_parser, http, body_response, downloader
):
    first = f"/image/{SHA256}-win10_1903_x64_2016-0001"
    second = f"/image/{SHA256}-win10_1903_x64_2016-0002"
    http.get.side_effect = report_responses(body_response, second, first, second)
    parser = make_parser(ThreatBookParser)

    result = await parser.parse(*parser.search_url(REPORT_URL))

    assert result.platform.name == "threatbook"
    assert result.source_id == SHA256
    assert result.url == REPORT_URL
    assert result.title == "微步云沙箱报告：ToDesk_Ins.zip"
    assert "恶意" in result.summary
    assert "引擎检出 4 / 28" in result.summary
    assert "ToDesk_Ins.zip" in result.summary
    assert result.tags == ("网络黑产",)
    assert result.timestamp == int(
        datetime(2027, 1, 2, tzinfo=CHINA_TZ).timestamp()
    )
    assert len(result.contents) == 3
    body, first_shot, second_shot = result.contents
    assert isinstance(body, MarkdownContent)
    assert "判定**：恶意" in body.text
    assert "样本文件**：ToDesk_Ins.zip（Zip，56.6 MiB）" in body.text
    assert "威胁分类**：恶意软件" in body.text
    assert "木马家族**：Cybercrime" in body.text
    assert "场景标签**：网络黑产" in body.text
    assert "分析环境**：Win10(1903 64bit,Office2016)" in body.text
    assert "引擎检出**：4 / 28" in body.text
    assert "卡巴斯基（Kaspersky）：Trojan.Win32.Shellcode.xzx" in body.text
    assert "GDATA：QD:Trojan.GenericKDQ.EA53220BD9" in body.text
    assert "Avast" not in body.text
    assert "压缩包：加密（密码：123）" in body.text
    assert "压缩包内文件（1）" in body.text
    assert "ToDesk_Ins.exe（恶意，引擎检出 8/28，56.7 MiB）" in body.text
    assert "高危（1）：疑似DLL反射加载" in body.text
    assert "一般（2）：在临时目录中创建文件；Queries for the computername" in body.text
    assert "进程列表（2）" in body.text
    assert "ToDesk_Ins.exe（PID 3596，PPID 4080）" in body.text
    assert "释放文件（1）" in body.text
    assert "11安装.exe（恶意，引擎检出 11/28，14.7 MiB）" in body.text
    assert "内存文件（1）" in body.text
    assert "788_1200_1_01dd9a808674dd08（恶意，引擎检出 5/28，1.4 MiB）" in body.text
    assert isinstance(first_shot, ImageContent)
    assert isinstance(second_shot, ImageContent)
    assert first_shot.description == "运行截图 1/2"
    assert second_shot.description == "运行截图 2/2"
    assert [call.args[0] for call in downloader.download.call_args_list] == [
        f"https://s.threatbook.com/apis/sample{first}",
        f"https://s.threatbook.com/apis/sample{second}",
    ]
    base = "https://s.threatbook.com/apis/sample"
    assert [call.args[0] for call in http.get.call_args_list] == [
        f"{base}/summary/{SHA256}",
        f"{base}/status/{SHA256}",
        f"{base}/multi_engines/{SHA256}",
        f"{base}/static/{SHA256}",
        f"{base}/process/{SHA256}-{SANDBOX_TYPE}",
        f"{base}/dropped/{SHA256}-{SANDBOX_TYPE}?current_page=1&page_items=20",
        f"{base}/memdump/{SHA256}-{SANDBOX_TYPE}?current_page=1&page_items=20",
    ]


@pytest.mark.asyncio
async def test_threatbook_rejects_missing_report(make_parser, http, body_response):
    http.get.side_effect = [
        body_response(json.dumps({"response_code": -1, "verbose_msg": "PARAM_ERROR"}))
    ]
    parser = make_parser(ThreatBookParser)

    with pytest.raises(ContentUnavailableError, match="不存在或未公开"):
        await parser.parse(*parser.search_url(REPORT_URL))


@pytest.mark.asyncio
async def test_threatbook_rejects_status_no_report(make_parser, http, body_response):
    payload = summary_payload()
    payload["data"].update({"threat_level": "unknown", "md5": "", "sha1": ""})
    http.get.side_effect = [
        body_response(json.dumps(payload)),
        body_response(
            json.dumps({"response_code": -1, "verbose_msg": "NO_REPORT_FOUND"})
        ),
    ]
    parser = make_parser(ThreatBookParser)

    with pytest.raises(ContentUnavailableError, match="不存在或未公开"):
        await parser.parse(*parser.search_url(REPORT_URL))


@pytest.mark.asyncio
async def test_threatbook_keeps_report_when_optional_requests_fail(
    make_parser, http, body_response, downloader
):
    http.get.side_effect = [
        body_response(json.dumps(summary_payload())),
        ClientConnectionError(),
        ClientConnectionError(),
        body_response(json.dumps({"response_code": -1, "verbose_msg": "SYSTEM_ERROR"})),
    ]
    parser = make_parser(ThreatBookParser)

    result = await parser.parse(*parser.search_url(REPORT_URL))

    assert len(result.contents) == 1
    assert isinstance(result.contents[0], MarkdownContent)
    assert result.tags == ("网络黑产",)
    assert "判定**：恶意" in result.contents[0].text
    assert "引擎检测" not in result.contents[0].text
    assert "进程列表" not in result.contents[0].text
    downloader.download.assert_not_called()


@pytest.mark.asyncio
async def test_threatbook_filters_untrusted_shot_paths(
    make_parser, http, body_response, downloader
):
    valid = f"/image/{SHA256}-win10_1903_x64_2016-0001"
    invalid = [
        "https://evil.example/photo.jpg",
        f"/image/{SHA256}-../secret",
        f"/image/{SHA256}-photo/extra",
        "//evil.example/photo.jpg",
        f"/image/otherhash-win10_1903_x64_2016-0001",
    ]
    http.get.side_effect = report_responses(
        body_response, invalid[0], valid, *invalid[1:]
    )
    parser = make_parser(ThreatBookParser)

    result = await parser.parse(*parser.search_url(REPORT_URL))

    assert len(result.contents) == 2
    assert isinstance(result.contents[1], ImageContent)
    assert result.contents[1].description == "运行截图 1/1"
    assert [call.args[0] for call in downloader.download.call_args_list] == [
        f"https://s.threatbook.com/apis/sample{valid}"
    ]


@pytest.mark.asyncio
async def test_threatbook_skips_dynamic_requests_for_unsafe_sandbox_type(
    make_parser, http, body_response, downloader
):
    status = status_payload()
    status["data"]["sandboxes"][0]["type"] = "../evil"
    http.get.side_effect = [
        body_response(json.dumps(summary_payload())),
        body_response(json.dumps(status)),
        body_response(json.dumps(engines_payload())),
        body_response(json.dumps(static_payload())),
    ]
    parser = make_parser(ThreatBookParser)

    result = await parser.parse(*parser.search_url(REPORT_URL))

    assert len(result.contents) == 1
    assert "进程列表" not in result.contents[0].text
    downloader.download.assert_not_called()
    assert len(http.get.call_args_list) == 4
