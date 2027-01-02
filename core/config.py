"""Load and expose the plugin's configuration."""

from __future__ import annotations

import zoneinfo
from collections.abc import Mapping, MutableMapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, get_type_hints

from astrbot.api import logger
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.star.context import Context
from astrbot.core.utils.astrbot_path import (
    get_astrbot_plugin_data_path,
    get_astrbot_plugin_path,
    get_astrbot_temp_path,
)

from .constants import COOKIE_FILE_SUFFIX, COOKIE_SESSION_FILE_SUFFIX


class ConfigNode:
    _SCHEMA_CACHE: dict[type, dict[str, type]] = {}
    _FIELDS_CACHE: dict[type, set[str]] = {}

    @classmethod
    def _schema(cls) -> dict[str, type]:
        return cls._SCHEMA_CACHE.setdefault(cls, get_type_hints(cls))

    @classmethod
    def _fields(cls) -> set[str]:
        return cls._FIELDS_CACHE.setdefault(
            cls,
            {key for key in cls._schema() if not key.startswith("_")},
        )

    def __init__(self, data: MutableMapping[str, Any]):
        object.__setattr__(self, "_data", data)
        object.__setattr__(self, "_children", {})

    def __getattr__(self, key: str) -> Any:
        if key not in self._fields():
            raise AttributeError(key)

        value = self._data.get(key)
        field_type = self._schema()[key]
        if isinstance(field_type, type) and issubclass(field_type, ConfigNode):
            children: dict[str, ConfigNode] = self.__dict__["_children"]
            if key not in children:
                if not isinstance(value, MutableMapping):
                    raise TypeError(
                        f"[{self.__class__.__name__}] "
                        f"key {key} requires a mapping, got {type(value).__name__}"
                    )
                children[key] = field_type(value)
            return children[key]
        return value

    def __setattr__(self, key: str, value: Any) -> None:
        if key in self._fields():
            self._data[key] = value
            return
        object.__setattr__(self, key, value)

    def raw_data(self) -> Mapping[str, Any]:
        return MappingProxyType(self._data)

    def save_config(self) -> None:
        if not isinstance(self._data, AstrBotConfig):
            raise RuntimeError(
                f"{self.__class__.__name__}.save_config() requires AstrBotConfig"
            )
        self._data.save_config()


class ConfigNodeContainer:
    def __init__(
        self,
        nodes: list[dict[str, Any]],
        item_cls: type[ConfigNode],
        key_name="__template_key",
    ):
        self._nodes: dict[str, ConfigNode] = {}
        for node in nodes:
            key = node.get(key_name)
            if not key:
                logger.warning(f"[node] miss {key_name},skipped")
                continue
            if key in self._nodes:
                logger.warning(f"[node] {key} duplicated, covered")
            self._nodes[key] = item_cls(node)

    def __getattr__(self, name: str) -> ConfigNode:
        if name in self._nodes:
            return self._nodes[name]
        raise AttributeError(name)

    def __iter__(self):
        return iter(self._nodes.values())

    def keys(self):
        return self._nodes.keys()

    def items(self):
        return self._nodes.items()


class ParserItem(ConfigNode):
    __template_key: str
    enable: bool
    use_proxy: bool
    cookies: str | None
    user_agent: str | None
    use_original_image: bool | None
    video_codec_list: list | None
    video_quality: str | None
    block_pcdn: bool | None
    nsfw: str | None
    api_id: str | int | None
    api_hash: str | None
    allow_private: bool | None
    respect_single_param: bool | None
    steam_api_key: str | None
    download_source: bool | None
    unpack_scene: bool | None
    login_type: str | None

    @property
    def name(self) -> str:
        return self._data.get("__template_key")


class ParserConfig(ConfigNodeContainer):
    bilibili: ParserItem
    douyin: ParserItem
    kuaishou: ParserItem
    shipinhao: ParserItem
    weishi: ParserItem
    hongguo: ParserItem
    acfun: ParserItem
    tiktok: ParserItem
    youtube: ParserItem
    xiaohongshu: ParserItem
    xiaoheihe: ParserItem
    weibo: ParserItem
    qqchannel: ParserItem
    instagram: ParserItem
    x: ParserItem
    zhihu: ParserItem
    tieba: ParserItem
    douban: ParserItem
    nga: ParserItem
    taptap: ParserItem
    coolapk: ParserItem
    miyoushe: ParserItem
    hupu: ParserItem
    linuxdo: ParserItem
    v2ex: ParserItem
    allcpp: ParserItem
    pixiv: ParserItem
    lofter: ParserItem
    wechat_article: ParserItem
    fanqie: ParserItem
    toutiao: ParserItem
    csdn: ParserItem
    cnblogs: ParserItem
    github: ParserItem
    gitee: ParserItem
    gitlab: ParserItem
    cnb: ParserItem
    steam: ParserItem
    wallpaper: ParserItem
    telegram: ParserItem
    qzone: ParserItem
    threatbook: ParserItem

    def __init__(self, nodes: list[dict[str, Any]]):
        super().__init__(nodes, item_cls=ParserItem)

    def platforms(self) -> list[str]:
        return list(self._nodes.keys())

    def enabled_platforms(self) -> list[str]:
        return [k for k, v in self._nodes.items() if getattr(v, "enable", True)]


class ParseRules(ConfigNode):
    """Configure how chat messages trigger automatic parsing."""

    whitelist: list[str]
    blacklist: list[str]

    arbiter: bool
    require_at_in_group: bool
    enable_reply_parse: bool
    search_card_fallback: bool
    debounce_interval: int


class CollectionConfig(ConfigNode):
    """Configure which content to request when parsing or searching."""

    max_comments: int
    fetch_comment_replies: bool
    search_count: int


class SendConfig(ConfigNode):
    """Configure chat delivery of parsed media and search candidates."""

    single_media_mode: Literal["media_only", "smart", "full"]
    attach_images: bool
    card_page_height: int
    markdown_threshold: int
    forward_threshold: int
    forward_batch_size: int
    show_download_fail_tip: bool
    recall_results: bool


class NetworkConfig(ConfigNode):
    """Configure network requests and media download limits."""

    common_timeout: int
    download_timeout: int
    download_retry_times: int
    source_max_size: int
    source_max_minute: int
    proxy: str


class TranslateConfig(ConfigNode):
    """Configure machine translation for supported parsers."""

    enable: bool
    card_auto: bool
    target_language: str
    foreign_ratio: float
    provider_id: str
    timeout: int
    max_concurrency: int
    max_input_chars: int


class InterpretConfig(ConfigNode):
    """Configure analysis of a single post with a chat provider."""

    enable: bool
    provider_id: str
    system_prompt: str
    timeout: int


class PluginConfig(ConfigNode):
    rules: ParseRules
    collection: CollectionConfig
    send: SendConfig
    network: NetworkConfig
    translate: TranslateConfig
    interpret: InterpretConfig

    parsers_template: list[dict[str, Any]]

    _plugin_name = "astrbot_plugin_parser"

    def __init__(self, config: AstrBotConfig, context: Context):
        super().__init__(config)
        self.context = context
        self.admins_id = self.context.get_config().get("admins_id", [])

        self.max_duration = self.network.source_max_minute * 60
        self.max_size = self.network.source_max_size * 1024 * 1024
        self.result_ttl = 900

        tz = context.get_config().get("timezone")
        self.timezone = (
            zoneinfo.ZoneInfo(tz) if tz else zoneinfo.ZoneInfo("Asia/Shanghai")
        )

        self.data_dir = Path(get_astrbot_plugin_data_path()) / self._plugin_name
        self.plugin_dir = Path(get_astrbot_plugin_path()) / self._plugin_name
        self.temp_dir = Path(get_astrbot_temp_path())
        self.cookie_dir = self.data_dir / "cookies"
        self.cookie_dir.mkdir(parents=True, exist_ok=True)
        self.sample_file = self.plugin_dir / "tests" / "parsers" / "cases.toml"
        self.resource_dir = self.plugin_dir / "resources"
        self.logo_dir = self.plugin_dir / "views" / "parser" / "logos"
        self.astrbot_logo_path = self.resource_dir / "astrbot-logo.svg"
        self.font_path = self.resource_dir / "HYSongYunLangHeiW-1.ttf"
        self._remove_legacy_metube_config()
        self.parser = ParserConfig(self.parsers_template)

    def _remove_legacy_metube_config(self) -> None:
        parser_entries = [
            item
            for item in self.parsers_template
            if (item.get("__template_key") or item.get("template")) != "metube"
        ]
        if len(parser_entries) != len(self.parsers_template):
            self.parsers_template = parser_entries
            try:
                self.save_config()
            except OSError:
                logger.warning("Failed to save configuration after removing MeTube")

    def get_cookies(self, platform: str) -> str:
        """Read the configured credentials for a platform"""
        return getattr(self.parser, platform).cookies or ""

    def set_cookies(
        self, platform: str, cookies: str, *, expected: str | None = None
    ) -> bool:
        """Persist a complete replacement for a platform's credentials"""
        item = getattr(self.parser, platform)
        previous = item.cookies
        if expected is not None and (previous or "") != expected:
            return False
        item.cookies = cookies
        try:
            self.save_config()
        except OSError:
            item.cookies = previous
            raise
        if (previous or "") != cookies:
            for suffix in (COOKIE_FILE_SUFFIX, COOKIE_SESSION_FILE_SUFFIX):
                try:
                    (self.cookie_dir / f"{platform}{suffix}").unlink(missing_ok=True)
                except OSError:
                    logger.warning("Could not remove a saved %s cookie file", platform)
        return True

    def add_blacklist(self, umo: str):
        if umo not in self.rules.blacklist:
            self.rules.blacklist.append(umo)
            self.save_config()

    def remove_blacklist(self, umo: str):
        if umo in self.rules.blacklist:
            self.rules.blacklist.remove(umo)
            self.save_config()
