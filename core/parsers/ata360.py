"""Parse public 360 ATA Cloud sandbox reports without signing in."""

import json
from datetime import datetime, timedelta, timezone
from re import Match
from typing import Any, ClassVar
from urllib.parse import urljoin, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar

from ..config import PluginConfig
from ..downloaders import AiohttpDownloader
from ..exception import ContentUnavailableError, ParseException
from ..models import Content, ImageContent, MarkdownContent, Platform, Post
from ..utils.url import is_trusted_https_url
from ..utils.webpage import fetch_public_page
from .base import BaseParser, handle

_HOST = "ata.360.net"
_ORIGIN = f"https://{_HOST}"
_SHOT_PATH_PREFIX = "/api/v1/task/report/download/shots/"
_JSON_HEADERS = {"Accept": "application/json, text/plain, */*"}
_CHINA_TZ = timezone(timedelta(hours=8))
_STATIC_RISK = {70: "恶意", 50: "可疑", 40: "未检出", 20: "无风险", 10: "无风险"}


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


def _format_seconds(value: object) -> str:
    number = _number(value)
    if number is None or number < 0:
        return ""
    return f"{number:g} 秒"


def _parse_time(value: object) -> int | None:
    if not isinstance(value, str) or not (text := value.strip()):
        return None
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return int(parsed.replace(tzinfo=_CHINA_TZ).timestamp())


def _risk_label(score: float | None) -> str:
    if score is None:
        return "未知"
    if score > 7.4:
        return "恶意"
    if score > 4.9:
        return "可疑"
    return "安全"


def _signature_groups(value: object) -> list[tuple[str, list[str]]]:
    groups: list[tuple[str, list[str]]] = []
    if not isinstance(value, list):
        return groups
    for genre in value:
        if not isinstance(genre, dict):
            continue
        title = (
            _text(genre.get("titlezhcn"))
            or _text(genre.get("titleenus"))
            or _text(genre.get("name"))
        )
        entries: list[str] = []
        for signature in genre.get("data") or []:
            if not isinstance(signature, dict):
                continue
            description = (
                _text(signature.get("descripzhcn"))
                or _text(signature.get("description"))
                or _text(signature.get("name"))
            )
            if not description:
                continue
            count = signature.get("markcount")
            suffix = (
                f"（{count} 个事件）"
                if isinstance(count, int) and not isinstance(count, bool) and count > 0
                else ""
            )
            entries.append(f"{description}{suffix}")
        if title and entries:
            groups.append((title, entries))
    return groups


class ATA360Parser(BaseParser):
    """Read public 360 ATA Cloud sandbox reports."""

    platform: ClassVar[Platform] = Platform("ata360", "360沙箱云")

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
            raise ContentUnavailableError("360沙箱云报告暂不可用") from exc
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise ParseException("360沙箱云报告返回了无效数据") from exc
        if not isinstance(payload, dict):
            raise ParseException("360沙箱云报告返回了无效数据")
        return payload

    async def _optional_data(self, path: str) -> object:
        try:
            payload = await self._get_payload(path)
        except ParseException:
            return None
        if payload.get("code") != 0:
            return None
        return payload.get("data")

    @staticmethod
    def _tag_names(value: object) -> list[str]:
        if not isinstance(value, dict):
            return []
        names: list[str] = []
        for tag in value.get("tags") or []:
            if not isinstance(tag, dict):
                continue
            name = (
                _text(tag.get("tagzhcn"))
                or _text(tag.get("tagenus"))
                or _text(tag.get("name"))
            )
            if name and name not in names:
                names.append(name)
        return names

    @staticmethod
    def _processes(value: object) -> list[str]:
        if not isinstance(value, dict):
            return []
        processes: list[str] = []
        for process in value.get("processes") or []:
            if not isinstance(process, dict):
                continue
            name = _text(process.get("process_name")) or _text(process.get("name"))
            if not name:
                continue
            pid = process.get("pid")
            label = (
                f"{name}（PID {pid}）"
                if isinstance(pid, int) and not isinstance(pid, bool)
                else name
            )
            if label not in processes:
                processes.append(label)
        return processes

    @staticmethod
    def _shot_url(task_id: str, value: object) -> str:
        if not isinstance(value, str):
            return ""
        prefix = f"{_SHOT_PATH_PREFIX}{task_id}/"
        if not value.startswith(prefix):
            return ""
        candidate = urljoin(_ORIGIN, value)
        parsed = urlsplit(candidate)
        if (
            parsed.scheme != "https"
            or parsed.hostname != _HOST
            or parsed.query
            or not parsed.path.startswith(prefix)
            or not parsed.path.removeprefix(prefix)
            or not is_trusted_https_url(candidate, (_HOST,), allow_fragment=False)
        ):
            return ""
        return candidate

    @handle(
        "ata.360.net/report/",
        r"(?<![\w.@/-])https?://ata\.360\.net/report/([1-9]\d{0,19})/?"
        r"(?=$|[\s?#<>\])，。！？])",
    )
    async def _parse_report(self, searched: Match[str]) -> Post:
        task_id = searched[1]
        url = f"{_ORIGIN}/report/{task_id}"
        payload = await self._get_payload(f"/api/v1/task/report/overview/{task_id}")
        if payload.get("code") != 0:
            raise ContentUnavailableError("360沙箱云报告不存在或未公开")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ParseException("360沙箱云报告返回了无效数据")
        info = data.get("info")
        if not isinstance(info, dict) or str(info.get("id")) != task_id:
            raise ContentUnavailableError("360沙箱云报告不存在或未公开")
        if info.get("is_public") is False:
            raise ContentUnavailableError("360沙箱云报告未公开分享")

        tags_data = await self._optional_data(f"/api/v1/task/report/tags/{task_id}")
        tag_names = self._tag_names(tags_data)
        process_data = await self._optional_data(
            f"/api/v1/task/report/behavior/process/{task_id}"
        )
        processes = self._processes(process_data)
        shots_data = await self._optional_data(f"/api/v1/task/report/shots/{task_id}")

        target = data.get("target") if isinstance(data.get("target"), dict) else {}
        target_file = (
            target.get("file") if isinstance(target.get("file"), dict) else {}
        )
        zserver = data.get("zserver") if isinstance(data.get("zserver"), dict) else {}
        filename = (
            _text(info.get("filename"))
            or _text(target_file.get("name"))
            or f"任务 {task_id}"
        )
        file_type = _text(info.get("file_type")) or _text(zserver.get("filetype"))
        size = _format_size(
            zserver.get("filesize")
            if zserver.get("filesize") is not None
            else target_file.get("size")
        )
        combined = _number(info.get("score_combined"))
        if combined is None:
            combined = _number(info.get("score"))
        dynamic_score = _number(info.get("dynamic_score"))
        risk = _risk_label(combined)
        static_level = _number(zserver.get("threat_level"))
        static_label = (
            _STATIC_RISK.get(int(static_level), "未检出")
            if static_level is not None
            else ""
        )
        added_on = _text(info.get("added_on"))
        detect_duration = info.get("detect_duration")
        if detect_duration is None:
            detect_duration = info.get("duration")
        duration = _format_seconds(detect_duration)
        dynamic_duration = _format_seconds(info.get("duration"))

        lines = [f"- **判定**：{risk}"]
        if combined is not None:
            lines.append(f"- **综合评分**：{combined:.1f}/10")
        if dynamic_score is not None:
            lines.append(f"- **动态评分**：{dynamic_score:.1f}/10")
        if static_label:
            lines.append(f"- **静态引擎**：{static_label}")
        file_detail = "，".join(part for part in (file_type, size) if part)
        lines.append(
            f"- **样本文件**：{filename}"
            + (f"（{file_detail}）" if file_detail else "")
        )
        if os_env := _text(info.get("os_env")):
            lines.append(f"- **检测环境**：{os_env}")
        if added_on:
            lines.append(f"- **提交时间**：{added_on}")
        timing = "；".join(
            part
            for part in (
                f"持续时间 {duration}" if duration else "",
                f"动态检测 {dynamic_duration}" if dynamic_duration else "",
            )
            if part
        )
        if timing:
            lines.append(f"- **耗时**：{timing}")
        if tag_names:
            lines.append(f"- **标签**：{'、'.join(tag_names)}")

        hashes: list[tuple[str, str]] = []
        for label, key in (("MD5", "md5"), ("SHA1", "sha1"), ("SHA256", "sha256")):
            value = _text(zserver.get(key)) or _text(target_file.get(key))
            if value:
                hashes.append((label, value))
        if hashes:
            lines.extend(("", "**文件哈希**"))
            lines.extend(f"- {label}：`{value}`" for label, value in hashes)

        static_groups = _signature_groups(data.get("static_signatures_genre"))
        if static_groups:
            lines.extend(("", "**静态指标**"))
            for title, entries in static_groups:
                text = "；".join(entries)
                lines.append(f"- {text}" if title == "静态指标" else f"- {title}：{text}")

        behavior_groups = _signature_groups(data.get("behavior_signatures_genre"))
        if behavior_groups:
            lines.extend(("", "**行为特征**"))
            for title, entries in behavior_groups:
                lines.append(f"- {title}：{'；'.join(entries)}")

        if processes:
            lines.extend(("", f"**进程列表（{len(processes)}）**"))
            lines.append("、".join(processes))

        contents: list[Content] = [MarkdownContent("\n".join(lines))]
        if isinstance(shots_data, dict) and isinstance(
            shots := shots_data.get("shots"), list
        ):
            valid_shots = list(
                dict.fromkeys(
                    shot_url
                    for shot in shots
                    if (shot_url := self._shot_url(task_id, shot))
                )
            )
            for index, shot_url in enumerate(valid_shots, start=1):
                contents.append(
                    ImageContent(
                        self.downloader.download(shot_url, default_suffix=".jpg"),
                        description=f"运行截图 {index}/{len(valid_shots)}",
                        alt="360 沙箱云运行截图",
                    )
                )

        summary_parts = [
            risk,
            f"综合评分 {combined:.1f}/10" if combined is not None else "",
            filename,
            _text(info.get("os_env")),
            " / ".join(tag_names[:3]),
        ]
        return Post(
            platform=self.platform,
            source_id=task_id,
            url=url,
            title=f"360沙箱云报告：{filename}",
            summary=" · ".join(part for part in summary_parts if part),
            timestamp=_parse_time(added_on),
            tags=tuple(tag_names),
            contents=contents,
        )
