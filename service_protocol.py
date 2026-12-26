"""Public contract for the media-parser service."""

from typing import Literal, NotRequired, Protocol, TypedDict

from astrbot.api.star import service_contract


class PlatformInfo(TypedDict):
    """Identify a parser platform by its stable name and display label."""

    name: str
    display_name: str


class PlatformCapability(PlatformInfo):
    """Describe an enabled platform and whether it supports search."""

    supports_search: bool


class MediaAsset(TypedDict):
    """Describe a media URL and the outcome of any requested download."""

    url: str | None
    path: str | None
    filename: str | None
    format: str | None
    size_bytes: int | None
    error: Literal["limit", "unavailable"] | None


type MediaKind = Literal["audio", "dynamic", "file", "image", "video"]


class PollOptionInfo(TypedDict):
    """Describe a poll option and its reported vote count."""

    text: str
    votes: int | None


class VideoChapterInfo(TypedDict):
    """Describe a named interval on a video timeline in seconds."""

    title: str
    start: float
    end: float | None


class SubtitleTrackInfo(TypedDict):
    """Describe a subtitle rendition available for on-demand loading."""

    language: str
    format: str
    url: str | None
    automatic: bool
    name: str


class ContentItem(TypedDict):
    """Describe an ordered text block, link, or media item."""

    kind: (
        Literal["text", "markdown", "link", "poll", "live_room", "post_reference"]
        | MediaKind
    )
    text: NotRequired[str]
    media: NotRequired[MediaAsset]
    cover: NotRequired[MediaAsset]
    url: NotRequired[str]
    title: NotRequired[str]
    preview: NotRequired[MediaAsset]
    alt: NotRequired[str]
    description: NotRequired[str]
    duration: NotRequired[float]
    width: NotRequired[int]
    height: NotRequired[int]
    transcript: NotRequired[str]
    chapters: NotRequired[list[VideoChapterInfo]]
    subtitle_tracks: NotRequired[list[SubtitleTrackInfo]]
    relation: NotRequired[Literal["repost", "quote", "embed"]]
    post: NotRequired["PostResponse"]
    view_count: NotRequired[int]
    ai_summary: NotRequired[str]
    block: NotRequired[bool]
    options: NotRequired[list[PollOptionInfo]]
    total_votes: NotRequired[int | None]
    total_voters: NotRequired[int | None]
    closed: NotRequired[bool]
    close_at: NotRequired[str | None]
    live_status: NotRequired[Literal["live", "offline", "ended", "unknown"]]
    viewer_count: NotRequired[int | None]
    viewer_label: NotRequired[str]
    categories: NotRequired[list[str]]
    tags: NotRequired[list[str]]
    keyframe: NotRequired[MediaAsset]


class AuthorInfo(TypedDict):
    """Describe an author and their optional avatar."""

    name: str
    description: str
    avatar: MediaAsset | None
    source_id: str | None
    profile_url: str | None


class CommentResponse(TypedDict):
    """Describe a comment, its ordered media, and any replies."""

    author: str
    avatar: MediaAsset | None
    contents: list[ContentItem]
    source_id: str | None
    reply_id: str | None
    reply_name: str
    replies: list["CommentResponse"]
    pinned: bool
    timestamp: int | None
    reply_count: int | None
    like_count: int | None
    location: str
    author_liked: bool
    author_replied: bool
    device: str


class GalleryInfo(TypedDict):
    """Describe a gallery's range in the flat contents list and its soundtrack."""

    start_index: int
    """Zero-based index of the first item in contents."""
    item_count: int
    background_audio: MediaAsset | None
    background_start: float
    """Playback offset in seconds."""


class PostResponse(TypedDict):
    """Describe a post and any available body, media, and references."""

    platform: PlatformInfo
    source_id: str | None
    url: str | None
    title: str
    summary: str
    author: AuthorInfo | None
    timestamp: int | None
    cover: MediaAsset | None
    updated_at: int | None
    tags: list[str]
    contents: list[ContentItem] | None
    """Ordered content, or None if the body has not been loaded."""
    text: str | None
    """Plain text derived from the ordered contents."""
    duration: int | None
    """Duration in seconds."""
    view_count: int | None
    device: NotRequired[str]
    like_count: NotRequired[int]
    favorite_count: NotRequired[int]
    share_count: NotRequired[int]
    approximate_counts: NotRequired[dict[str, str]]
    comments: NotRequired[list[CommentResponse]]
    comment_count: NotRequired[int | None]
    galleries: NotRequired[list[GalleryInfo]]


@service_contract("media-parser")
class MediaParser(Protocol):
    """Discover platforms, search for media, and parse supported links."""

    async def list_platforms(self) -> list[PlatformCapability]:
        """List enabled platforms in configuration order.

        Returns:
            Platform identifiers, display names, and search capabilities.
        """
        ...

    async def search(
        self,
        query: str,
        *,
        platform: str | None = None,
        page: int = 1,
        limit: int = 10,
    ) -> list[PostResponse]:
        """Search the specified platform or return the first non-empty results.

        Args:
            query: Search phrase.
            platform: Platform name, or None to try platforms in configured order.
            page: One-based result page.
            limit: Requested batch size. A platform may return a different number.

        Returns:
            Posts with parseable URLs from the matching platform, or an empty
            list. The body is None when it has not been loaded.

        Raises:
            ValueError: The query is empty, page or limit is below one, or the
                requested platform is unavailable for search.
        """
        ...

    async def parse(
        self,
        url: str,
        *,
        platform: str | None = None,
        download_media: bool = False,
    ) -> PostResponse:
        """Parse a link and optionally download the returned media.

        Args:
            url: Media URL or a parser-supported identifier.
            platform: Platform name to restrict matching, or None for auto-detection.
            download_media: Load media into temporary files, including covers,
                avatars, comment attachments, and shared soundtracks.

        Returns:
            Metadata and ordered content. Media URLs may be absent. Downloaded
            files are temporary and individual download errors are reported on
            the affected assets.

        Raises:
            ValueError: The input is empty or no enabled parser supports it.
            RuntimeError: The platform reports a parsing error.
        """
        ...
