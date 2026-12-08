"""Public interface for third-party source plugins.

Plugin drop-ins should import only from this module. Host code uses
``amane.plugins.*`` implementation modules and must not import ``amane.plugin``.
This is a documentation and import-path boundary, not a runtime sandbox.
"""

from ..crawlers.http import HttpClient
from ..crawlers.models import FetchOptions, FilmActor, MediaMetadata, SearchQuery, film_actors
from ..enums import Language
from ..net.connectivity import ConnectivityOutcome, ConnectivityStatus, SkipReason
from ..net.errors import FailureReason, RequestError, SourceError
from ..net.http import WebClient
from ..parsing.file_info import ContentType
from ..plugins.api import (
    DownloadBackend,
    DownloadJob,
    DownloadOutcome,
    EmptyPluginConfig,
    FilePlaybackTarget,
    FilmSourcePlugin,
    FilmSourceProvider,
    HlsLocator,
    HlsPlaybackTarget,
    HlsPlaylist,
    HostServices,
    IntegrationPlugin,
    PlaybackMediaFile,
    PlaybackOffer,
    PlaybackPlugin,
    PlaybackProvider,
    PlaybackQuery,
    PluginContext,
    PluginHttpError,
    PluginJob,
    PluginLibrary,
    PluginRequest,
    PluginResponse,
    PluginRoute,
    RelativeHlsLocator,
    SubtitleTrack,
    UpstreamPlaybackTarget,
)
from ..plugins.models import (
    PLUGIN_API_VERSION,
    RESERVED_SOURCE_NAMESPACES,
    SUPPORTED_PLUGIN_API_VERSIONS,
    SourceCapability,
    SourceDescriptor,
    SourceId,
    SourceTrait,
    is_external_source_id,
    validate_external_source_id,
)

__all__ = [
    "PLUGIN_API_VERSION",
    "RESERVED_SOURCE_NAMESPACES",
    "SUPPORTED_PLUGIN_API_VERSIONS",
    "ConnectivityOutcome",
    "ConnectivityStatus",
    "ContentType",
    "DownloadBackend",
    "DownloadJob",
    "DownloadOutcome",
    "EmptyPluginConfig",
    "FailureReason",
    "FetchOptions",
    "FilePlaybackTarget",
    "FilmActor",
    "FilmSourcePlugin",
    "FilmSourceProvider",
    "HlsLocator",
    "HlsPlaybackTarget",
    "HlsPlaylist",
    "HostServices",
    "HttpClient",
    "IntegrationPlugin",
    "Language",
    "MediaMetadata",
    "PlaybackMediaFile",
    "PlaybackOffer",
    "PlaybackPlugin",
    "PlaybackProvider",
    "PlaybackQuery",
    "PluginContext",
    "PluginHttpError",
    "PluginJob",
    "PluginLibrary",
    "PluginRequest",
    "PluginResponse",
    "PluginRoute",
    "RelativeHlsLocator",
    "RequestError",
    "SearchQuery",
    "SkipReason",
    "SourceCapability",
    "SourceDescriptor",
    "SourceError",
    "SourceId",
    "SourceTrait",
    "SubtitleTrack",
    "UpstreamPlaybackTarget",
    "WebClient",
    "film_actors",
    "is_external_source_id",
    "validate_external_source_id",
]
