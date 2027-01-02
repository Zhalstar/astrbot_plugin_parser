"""Parse public ThreatBook Cloud Sandbox reports without signing in."""

import json
from datetime import datetime, timedelta, timezone
from re import Match, fullmatch, search
from typing import Any, ClassVar
from urllib.parse import urljoin, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar

from ..config import PluginConfig
from ..constants import COMMON_HEADER
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError, ParseException
from ..models import Content, ImageContent, MarkdownContent, Platform, Post
from ..utils.url import is_trusted_https_url
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle

_HOST = "s.threatbook.com"
_ORIGIN = f"https://{_HOST}"
_API_PREFIX = "/apis/sample"
_JSON_HEADERS = {
    **COMMON_HEADER,
    "Accept": "application/json, text/plain, */*",
}
_CHINA_TZ = timezone(timedelta(hours=8))
_MAX_LIST_ITEMS = 10
_LEVEL_LABELS = {
    "malicious": "恶意",
    "suspicious": "可疑",
    "clean": "安全",
    "safe": "安全",
    "unknown": "未知",
    "whitelist": "白名单",
}


def _text(value: object) -> str:
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    return value.strip() if isinstance(value, str) else ""


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _format_size(value: object) -> str:
    number = _number(value)
    if number is None or number < 0:
        return ""
    if number < 1024:
        return f"{int(number)} B"
    if number < 1024 * 1024:
        return f"{number / 1024:.1f} KiB"
    return f"{number / (1024 * 1024):.1f} MiB"


def _parse_time(value: object) -> int | None:
    if not isinstance(value, str) or not (text := value.strip()):
        return None
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return int(parsed.replace(tzinfo=_CHINA_TZ).timestamp())
    return None


def _level_label(value: object) -> str:
    text = _text(value)
    if not text:
        return ""
    return _LEVEL_LABELS.get(text.lower(), text)


def _localized_description(value: object) -> str:
    text = _text(value)
    if not text:
        return ""
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except ValueError:
            return " ".join(text.split())
        if isinstance(parsed, dict):
            text = _text(parsed.get("cn")) or _text(parsed.get("en"))
    return " ".join(text.split())


def _count_pair(data: object, summary: object) -> tuple[str, str]:
    if isinstance(data, dict):
        total = _text(data.get("total"))
        detected = _text(data.get("report_num"))
    else:
        total = detected = ""
    if isinstance(summary, dict):
        total = _text(summary.get("engineCount")) or total
        detected = _text(summary.get("detectionCount")) or detected
    return detected, total


def _sandbox_info(
    status: object, summary: object
) -> tuple[str, str]:
    sandbox_type = ""
    display = ""
    if isinstance(status, dict) and isinstance(
        sandboxes := status.get("sandboxes"), list
    ):
        valid = [item for item in sandboxes if isinstance(item, dict)]
        finished = [item for item in valid if item.get("status") == "finished"]
        for item in (*finished, *valid):
            candidate = _text(item.get("type"))
            if candidate:
                sandbox_type = candidate
                display = _text(item.get("display"))
                break
    if isinstance(summary, dict) and isinstance(
        types := summary.get("sandbox_types"), list
    ):
        display = display or next(
            (name for item in types if (name := _text(item))), ""
        )
    return sandbox_type, display


def _unique_texts(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    names: list[str] = []
    for item in value:
        name = _text(item)
        if name and name not in names:
            names.append(name)
    return names


class ThreatBookParser(BaseParser):
    """Read public ThreatBook Cloud Sandbox file reports."""

    platform: ClassVar[Platform] = Platform("threatbook", "微步云沙箱")

    def __init__(self, config: PluginConfig):
        super().__init__(config)
        self.downloader = AiohttpDownloader(
            config, proxy=self.proxy, trusted_hosts=(_HOST,)
        )
        self._resources.push_async_callback(self.downloader.close)

    @property
    def session(self) -> ClientSession:
        """Use an anonymous session that never stores response cookies."""
        if self._session is None or self._session.closed:
            self._session = ClientSession(
                proxy=self.proxy,
                timeout=ClientTimeout(total=self.cfg.network.common_timeout),
                cookie_jar=DummyCookieJar(),
            )
        return self._session

    async def _get_payload(self, path: str) -> dict[str, Any]:
        try:
            raw, _ = await fetch_public_page(
                self.session,
                f"{_ORIGIN}{path}",
                (_HOST,),
                headers=_JSON_HEADERS,
            )
        except (ClientError, TimeoutError, ParseException) as exc:
            raise ContentUnavailableError("微步云沙箱报告暂不可用") from exc
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise ParseException("微步云沙箱报告返回了无效数据") from exc
        if not isinstance(payload, dict):
            raise ParseException("微步云沙箱报告返回了无效数据")
        return payload

    async def _optional_payload(self, path: str) -> dict[str, Any] | None:
        try:
            return await self._get_payload(path)
        except ParseException:
            return None

    async def _optional_data(self, path: str) -> object:
        payload = await self._optional_payload(path)
        if payload is None or payload.get("response_code") != 0:
            return None
        return payload.get("data")

    @staticmethod
    def _shot_url(sha256: str, value: object) -> str:
        if not isinstance(value, str) or not sha256:
            return ""
        path = value.strip()
        prefix = f"/image/{sha256}-"
        if not path.startswith(prefix):
            return ""
        candidate = urljoin(_ORIGIN, f"{_API_PREFIX}{path}")
        parsed = urlsplit(candidate)
        if (
            parsed.scheme != "https"
            or parsed.hostname != _HOST
            or parsed.query
            or parsed.fragment
            or not is_trusted_https_url(candidate, (_HOST,), allow_fragment=False)
            or not fullmatch(
                r"[A-Za-z0-9_-]+",
                parsed.path.removeprefix(f"{_API_PREFIX}{prefix}"),
            )
        ):
            return ""
        return candidate

    @staticmethod
    def _shot_order(value: object) -> int:
        if not isinstance(value, str):
            return 0
        matched = search(r"-(\d+)$", value)
        return int(matched[1]) if matched else 0

    @staticmethod
    def _engine_names(data: object) -> list[str]:
        if not isinstance(data, dict):
            return []
        names: list[str] = []
        for entry in data.get("engine_result") or []:
            if not isinstance(entry, dict):
                continue
            result = _text(entry.get("result"))
            if not result or result.lower() == "safe":
                continue
            engine = _text(entry.get("engine_desc")) or _text(entry.get("engine"))
            line = f"{engine}：{result}" if engine else result
            if line not in names:
                names.append(line)
        return names

    @staticmethod
    def _static_lines(data: object) -> list[str]:
        if not isinstance(data, dict):
            return []
        lines: list[str] = []
        base = data.get("baseInfo") if isinstance(data.get("baseInfo"), dict) else {}
        details: list[str] = []
        magic = _text(base.get("文件类型(Magic)")) or _text(base.get("文件格式"))
        if magic:
            details.append(f"- 文件类型：{magic}")
        tags = _text(base.get("Tags"))
        if tags:
            details.append(f"- 文件标签：{tags.replace(',', '、')}")
        password = _text(base.get("password"))
        if base.get("IsEncrypted") is True or password:
            suffix = f"（密码：{password}）" if password else ""
            details.append(f"- 压缩包：加密{suffix}")
        if details:
            lines.extend(("", "**静态分析**", *details))

        zip_data = data.get("zip") if isinstance(data.get("zip"), dict) else {}
        raw_files = zip_data.get("subFile")
        files = [item for item in raw_files if isinstance(item, dict)] if isinstance(
            raw_files, list
        ) else []
        if files:
            lines.extend(("", f"**压缩包内文件（{len(files)}）**"))
            for item in files[:_MAX_LIST_ITEMS]:
                name = (
                    _text(item.get("Path"))
                    or _text(item.get("file_name"))
                    or "未命名文件"
                )
                parts: list[str] = []
                if level := _level_label(item.get("threat_level")):
                    parts.append(level)
                if ratio := _text(item.get("me_ratio")):
                    parts.append(f"引擎检出 {ratio}")
                if size := _format_size(item.get("Size")):
                    parts.append(size)
                line = f"- {name}" + (f"（{'，'.join(parts)}）" if parts else "")
                if file_type := _text(item.get("file_type")):
                    line += f"：{file_type}"
                if digest := _text(item.get("SHA256")):
                    line += f"；SHA256：`{digest}`"
                lines.append(line)
            if len(files) > _MAX_LIST_ITEMS:
                lines.append(
                    f"- 其余 {len(files) - _MAX_LIST_ITEMS} 个内嵌文件未展示"
                )
        return lines

    @staticmethod
    def _behavior_lines(data: object) -> list[str]:
        if not isinstance(data, dict):
            return []
        groups: dict[str, list[str]] = {"高危": [], "可疑": [], "一般": []}
        for flow in data.get("process_flow") or []:
            if not isinstance(flow, dict):
                continue
            for signature in flow.get("signatures") or []:
                if not isinstance(signature, dict):
                    continue
                description = _localized_description(
                    signature.get("description")
                ) or _text(signature.get("name"))
                if not description:
                    continue
                severity = signature.get("severity")
                group = "高危" if severity == 3 else "可疑" if severity == 2 else "一般"
                if description not in groups[group]:
                    groups[group].append(description)
        lines: list[str] = []
        for group in ("高危", "可疑", "一般"):
            if groups[group]:
                if not lines:
                    lines.extend(("", "**行为特征**"))
                lines.append(
                    f"- {group}（{len(groups[group])}）：{'；'.join(groups[group])}"
                )
        return lines

    @staticmethod
    def _process_lines(data: object) -> list[str]:
        if not isinstance(data, dict) or not isinstance(
            details := data.get("process_details"), list
        ):
            return []
        processes: list[str] = []
        for item in details:
            if not isinstance(item, dict):
                continue
            name = _text(item.get("process_name")) or _text(item.get("process_path"))
            if not name:
                continue
            meta: list[str] = []
            for key, label in (("pid", "PID"), ("ppid", "PPID")):
                value = item.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    meta.append(f"{label} {value}")
            line = f"- {name}" + (f"（{'，'.join(meta)}）" if meta else "")
            if path := _text(item.get("process_path")):
                line += f"：{path}"
            processes.append(line)
        if not processes:
            return []
        lines = ["", f"**进程列表（{len(processes)}）**", *processes[:_MAX_LIST_ITEMS]]
        if len(processes) > _MAX_LIST_ITEMS:
            lines.append(f"- 其余 {len(processes) - _MAX_LIST_ITEMS} 个进程未展示")
        return lines

    @staticmethod
    def _file_lines(title: str, data: object) -> list[str]:
        if not isinstance(data, dict) or not isinstance(
            items := data.get("items"), list
        ):
            return []
        entries = [item for item in items if isinstance(item, dict)]
        if not entries:
            return []
        total = data.get("total")
        total_count = (
            total
            if isinstance(total, int) and not isinstance(total, bool)
            else len(entries)
        )
        shown = entries[:_MAX_LIST_ITEMS]
        lines = ["", f"**{title}（{total_count}）**"]
        for item in shown:
            name = (
                _text(item.get("file_name"))
                or _text(item.get("Path"))
                or "未命名文件"
            )
            parts: list[str] = []
            if level := _level_label(item.get("threat_level")):
                parts.append(level)
            if ratio := _text(item.get("multi_engines")):
                parts.append(f"引擎检出 {ratio}")
            if size := _format_size(item.get("size")):
                parts.append(size)
            line = f"- {name}" + (f"（{'，'.join(parts)}）" if parts else "")
            if path := _text(item.get("file_path")):
                line += f"：{path}"
            if note := _text(item.get("detected_type")) or _text(item.get("file_type")):
                line += f"；类型：{note}" if path else f"：{note}"
            if digest := _text(item.get("sha256")):
                line += f"；SHA256：`{digest}`"
            lines.append(line)
        if (
            isinstance(total, int)
            and not isinstance(total, bool)
            and total > len(shown)
        ):
            lines.append(f"- 仅展示前 {len(shown)} 个，共 {total} 个")
        elif len(entries) > len(shown):
            lines.append(f"- 其余 {len(entries) - len(shown)} 个未展示")
        return lines

    @handle(
        "s.threatbook.com/report/file/",
        r"(?<![\w.@/-])https?://s\.threatbook\.com/report/file/"
        r"((?:[0-9a-fA-F]{64}|[0-9a-fA-F]{40}|[0-9a-fA-F]{32}))"
        r"/?(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_report(self, searched: Match[str]) -> Post:
        file_hash = searched[1].lower()
        report_url = f"{_ORIGIN}/report/file/{file_hash}"
        payload = await self._get_payload(f"{_API_PREFIX}/summary/{file_hash}")
        if payload.get("response_code") != 0:
            raise ContentUnavailableError("微步云沙箱报告不存在或未公开")
        summary = payload.get("data")
        if not isinstance(summary, dict):
            raise ParseException("微步云沙箱报告返回了无效数据")

        status_payload = await self._optional_payload(
            f"{_API_PREFIX}/status/{file_hash}"
        )
        if status_payload is not None and status_payload.get("response_code") != 0:
            if _text(status_payload.get("verbose_msg")) in {
                "NO_REPORT_FOUND",
                "SAMPLE_NOT_FOUND",
            }:
                raise ContentUnavailableError("微步云沙箱报告不存在或未公开")
        status_data = (
            status_payload.get("data")
            if status_payload is not None and status_payload.get("response_code") == 0
            else None
        )

        sha256 = (
            _text(summary.get("sample_sha256"))
            or _text(summary.get("sha256"))
            or (file_hash if len(file_hash) == 64 else "")
        )
        canonical_hash = sha256 or file_hash
        if canonical_hash != file_hash:
            report_url = f"{_ORIGIN}/report/file/{canonical_hash}"
        sandbox_type, sandbox_display = _sandbox_info(status_data, summary)

        engines = await self._optional_data(f"{_API_PREFIX}/multi_engines/{file_hash}")
        static_data = await self._optional_data(f"{_API_PREFIX}/static/{file_hash}")
        process_data: object = None
        dropped_data: object = None
        memdump_data: object = None
        if sandbox_type and fullmatch(r"[A-Za-z0-9_-]+", sandbox_type):
            process_data = await self._optional_data(
                f"{_API_PREFIX}/process/{file_hash}-{sandbox_type}"
            )
            dropped_data = await self._optional_data(
                f"{_API_PREFIX}/dropped/{file_hash}-{sandbox_type}"
                "?current_page=1&page_items=20"
            )
            memdump_data = await self._optional_data(
                f"{_API_PREFIX}/memdump/{file_hash}-{sandbox_type}"
                "?current_page=1&page_items=20"
            )
        else:
            sandbox_type = ""

        filename = _text(summary.get("file_name")) or canonical_hash
        file_type = _text(summary.get("file_type"))
        size = _format_size(summary.get("file_size"))
        risk = _level_label(summary.get("threat_level")) or "未知"
        detected, total = _count_pair(engines, summary)
        engine_count = " / ".join(part for part in (detected, total) if part)
        scene = _unique_texts(summary.get("scene"))
        virus_type = _text(summary.get("virusType"))
        virus_family = _text(summary.get("virusFamily"))
        description = _text(summary.get("description"))
        first_submit = _text(summary.get("firstSubmitTime"))
        last_submit = _text(summary.get("lastSubmitTime"))
        last_detection = _text(summary.get("lastDetectionTime"))

        lines = [f"- **判定**：{risk}"]
        if engine_count:
            lines.append(f"- **引擎检出**：{engine_count}")
        if description:
            lines.append(f"- **判定说明**：{description}")
        file_detail = "，".join(part for part in (file_type, size) if part)
        lines.append(
            f"- **样本文件**：{filename}"
            + (f"（{file_detail}）" if file_detail else "")
        )
        if virus_type:
            lines.append(f"- **威胁分类**：{virus_type}")
        if virus_family:
            lines.append(f"- **木马家族**：{virus_family}")
        if scene:
            lines.append(f"- **场景标签**：{'、'.join(scene)}")
        if sandbox_display:
            lines.append(f"- **分析环境**：{sandbox_display}")
        if first_submit:
            lines.append(f"- **首次提交**：{first_submit}")
        if last_submit:
            lines.append(f"- **末次提交**：{last_submit}")
        if last_detection:
            lines.append(f"- **末次分析**：{last_detection}")

        hashes: list[tuple[str, str]] = []
        if md5 := _text(summary.get("md5")):
            hashes.append(("MD5", md5))
        if sha1 := _text(summary.get("sha1")):
            hashes.append(("SHA1", sha1))
        if sha256:
            hashes.append(("SHA256", sha256))
        if hashes:
            lines.extend(("", "**文件哈希**"))
            lines.extend(f"- {label}：`{value}`" for label, value in hashes)

        detections = self._engine_names(engines)
        if detections or isinstance(engines, dict):
            lines.extend(("", "**引擎检测**"))
            if detections:
                lines.extend(f"- {item}" for item in detections)
            else:
                lines.append("- 暂无引擎检出")

        lines.extend(self._static_lines(static_data))
        lines.extend(self._behavior_lines(process_data))
        lines.extend(self._process_lines(process_data))
        lines.extend(self._file_lines("释放文件", dropped_data))
        lines.extend(self._file_lines("内存文件", memdump_data))

        contents: list[Content] = [MarkdownContent("\n".join(lines))]
        if isinstance(process_data, dict) and isinstance(
            shots := process_data.get("screen_shots"), list
        ):
            shot_urls: dict[str, int] = {}
            for shot in shots:
                if not isinstance(shot, dict):
                    continue
                raw_path = shot.get("path")
                shot_url = self._shot_url(sha256, raw_path)
                if shot_url and shot_url not in shot_urls:
                    shot_urls[shot_url] = self._shot_order(raw_path)
            ordered = sorted(shot_urls.items(), key=lambda item: item[1])
            for index, (shot_url, _) in enumerate(ordered, start=1):
                contents.append(
                    ImageContent(
                        self.downloader.download(shot_url, default_suffix=".jpg"),
                        description=f"运行截图 {index}/{len(ordered)}",
                        alt="微步云沙箱运行截图",
                    )
                )

        summary_parts = [
            risk,
            f"引擎检出 {engine_count}" if engine_count else "",
            filename,
            sandbox_display,
            " / ".join(scene[:3]),
        ]
        return Post(
            platform=self.platform,
            source_id=canonical_hash,
            url=report_url,
            title=f"微步云沙箱报告：{filename}",
            summary=" · ".join(part for part in summary_parts if part),
            timestamp=_parse_time(first_submit) or _parse_time(last_submit),
            tags=tuple(scene),
            contents=contents,
        )
