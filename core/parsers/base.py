"""Parser base class definition"""

from abc import ABC
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import AsyncExitStack
from re import Match, Pattern, compile
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar, cast

from aiohttp import ClientSession, ClientTimeout

from ..cache import Page, PagePosition
from ..config import PluginConfig
from ..exception import ParseException
from ..models import Comment, CommentThread, LoginEvent, Platform, Post
from ..models.login import LoginCredential
from ..utils.redirect import resolve_redirect

T = TypeVar("T", bound="BaseParser")
HandlerFunc = Callable[[T, Match[str]], Coroutine[Any, Any, Post]]
KeyPatterns = list[tuple[str, Pattern[str]]]
LoginFlow = Callable[[], AsyncGenerator[LoginEvent | LoginCredential, None]]

_KEY_PATTERNS = "_key_patterns"


def handle(keyword: str, pattern: str):
    """注册处理器装饰器"""

    def decorator(func: HandlerFunc[T]) -> HandlerFunc[T]:
        if not hasattr(func, _KEY_PATTERNS):
            setattr(func, _KEY_PATTERNS, [])
        key_patterns: KeyPatterns = getattr(func, _KEY_PATTERNS)
        key_patterns.append((keyword, compile(pattern)))
        return func

    return decorator


class BaseParser:
    """所有平台 Parser 的抽象基类

    子类必须实现：
    - platform: 平台信息（包含名称和显示名称)
    """

    _registry: ClassVar[list[type["BaseParser"]]] = []
    """存储所有已注册的 Parser  """

    platform: ClassVar[Platform]
    """平台信息（包含名称和显示名称）"""

    login_flow: LoginFlow | None = None
    """可选的登录事件流"""

    check_login: Callable[[str], Awaitable[bool | None]] | None = None
    """Optionally verify cookie text. None indicates an inconclusive check."""

    if TYPE_CHECKING:
        _key_patterns: ClassVar[KeyPatterns]
        _handlers: ClassVar[dict[str, HandlerFunc]]

    def __init__(self, config: PluginConfig):
        self.cfg = config
        self.data_dir = self.cfg.data_dir
        self._session: ClientSession | None = None
        self._resources = AsyncExitStack()

    @property
    def proxy(self) -> str | None:
        try:
            parser_cfg = getattr(self.cfg.parser, self.__class__.platform.name)
            return self.cfg.network.proxy if parser_cfg.use_proxy else None
        except AttributeError:
            return None

    def __init_subclass__(cls, **kwargs):
        """自动注册子类到 _registry, 跳过抽象类, 按关键字长度降序排序"""
        super().__init_subclass__(**kwargs)
        if ABC not in cls.__bases__:
            BaseParser._registry.append(cls)
        cls._handlers = {}
        cls._key_patterns = []
        for attr_name in dir(cls):
            attr = getattr(cls, attr_name, None)
            if callable(attr) and hasattr(attr, _KEY_PATTERNS):
                key_patterns: KeyPatterns = getattr(attr, _KEY_PATTERNS)
                handler = cast(HandlerFunc, attr)
                for keyword, pattern in key_patterns:
                    cls._handlers[keyword] = handler
                    cls._key_patterns.append((keyword, pattern))
        cls._key_patterns.sort(key=lambda x: -len(x[0]))

    @classmethod
    def get_all_subclass(cls) -> list[type["BaseParser"]]:
        """获取所有已注册的 Parser 类"""
        return cls._registry

    @property
    def session(self) -> ClientSession:
        """获取当前实例的会话，惰性创建"""
        if self._session is None or self._session.closed:
            self._session = ClientSession(
                proxy=self.proxy,
                timeout=ClientTimeout(total=self.cfg.network.common_timeout),
            )
        return self._session

    async def close_session(self):
        """关闭当前实例的会话"""
        try:
            if self._session and not self._session.closed:
                await self._session.close()
        finally:
            self._session = None
            await self._resources.aclose()

    async def parse(self, keyword: str, searched: Match[str]) -> Post:
        """解析 URL 提取信息

        Args:
            keyword: 关键词
            searched: 正则表达式匹配对象，由平台对应的模式匹配得到

        Returns:
            Post: 解析结果

        Raises:
            ParseException: 解析失败时抛出
        """
        return await self._handlers[keyword](self, searched)

    async def search(
        self, keyword: str, *, page: int = 1, count: int = 10
    ) -> list[Post]:
        """Search platform items when the parser implements search support.

        Args:
            keyword: Text to search for.
            page: One-based result page.
            count: Requested batch size if supported by the platform.

        Returns:
            Posts in search order with their available metadata.

        Raises:
            NotImplementedError: The parser does not support search.
        """
        raise NotImplementedError(f"{self.platform.name} does not support search")

    @property
    def supports_search(self) -> bool:
        """Whether this parser provides search."""
        return type(self).search is not BaseParser.search

    async def get_comment_page(
        self, thread: CommentThread, position: PagePosition | None
    ) -> Page[Comment]:
        """Read a page from a thread advertised by this parser.

        Args:
            thread: Platform resource returned with the parsed post.
            position: Continuation position, or None for the first page.

        Returns:
            The comments in platform order and their continuation position.

        Raises:
            ParseException: The parser does not provide comment pagination.
        """
        raise ParseException(
            f"{self.platform.name} does not provide comment pagination"
        )

    async def _initial_comments(
        self, kind: str, source_id: str
    ) -> tuple[list[Comment], int | None, CommentThread | None]:
        if self.cfg.collection.max_comments <= 0:
            return [], None, None
        thread = CommentThread(kind, source_id, state="retry_first")
        try:
            page = await self.get_comment_page(thread, None)
        except ParseException:
            return [], None, thread
        return (
            list(page.items),
            page.total,
            CommentThread.from_page(kind, source_id, page),
        )

    async def parse_with_redirect(
        self,
        url: str,
        headers: dict[str, str] | None = None,
    ) -> Post:
        """先重定向再解析"""
        redirect_url = await resolve_redirect(
            self.session,
            url,
            headers=headers,
            proxy=self.proxy,
            retries=self.cfg.network.download_retry_times,
        )

        if redirect_url == url:
            raise ParseException(f"无法重定向 URL: {url}")

        keyword, searched = self.search_url(redirect_url)
        return await self.parse(keyword, searched)

    @classmethod
    def search_url(cls, url: str) -> tuple[str, Match[str]]:
        """搜索 URL 匹配模式"""
        for keyword, pattern in cls._key_patterns:
            if keyword not in url:
                continue
            if searched := pattern.search(url):
                return keyword, searched
        raise ParseException(f"无法匹配 {url}")
