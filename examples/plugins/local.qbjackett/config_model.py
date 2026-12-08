"""插件配置模型: qbittorrent 与 Jackett 两段, 写入 ``plugins.<id>.config``.

密钥字段名保持 ``password`` / ``api_key``: 主机的任务快照脱敏按字段名匹配这两个词,
改名会让密码以明文进任务记录与导出包.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _normalize_base_url(value: str | None) -> str | None:
    """缺协议补 http://, 去掉结尾斜杠; 允许只给 ``host:port``."""
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if "://" not in normalized:
        normalized = f"http://{normalized}"
    return normalized.rstrip("/")


class Mapping(BaseModel):
    """标签/分类 → 媒体库. qb 的 category 与 tags 都参与匹配, 命中任意一个即可."""

    model_config = ConfigDict(extra="forbid")

    tag: str = Field(default="", description="qb 的分类或标签名")
    library_id: int = Field(description="命中的媒体库", json_schema_extra={"x-widget": "LibraryPicker"})
    savepath_override: str | None = Field(
        default=None,
        description="qb 侧看到的下载目录; 为空则用媒体库路径 (两者路径视图不同时必须填)",
    )

    @field_validator("tag")
    @classmethod
    def _strip_tag(cls, value: str) -> str:
        return value.strip()


class QbConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str | None = Field(default=None, description="qb 的 WebUI 地址, 含端口, 例如 http://192.168.1.10:8080")
    username: str | None = Field(default=None, description="WebUI 用户名; 使用 API Key 时可留空")
    password: str | None = Field(default=None, description="WebUI 密码; 使用 API Key 时可留空")
    api_key: str | None = Field(default=None, description="qb >= 5.2 的 API Key (qbt_ 开头), 优先于用户名密码")
    verify_tls: bool = Field(default=True, description="HTTPS 校验证书; 自签名证书可关闭")
    paused: bool = Field(default=False, description="下发后暂停, 由 qb 侧手动开始")
    mappings: list[Mapping] = Field(default_factory=list, description="标签/分类到媒体库的映射")
    poll_interval_s: float = Field(default=60.0, ge=15, le=3600, description="轮询完成状态的间隔")
    scan_cooldown_s: float = Field(default=120.0, ge=0, le=3600, description="同一媒体库两次扫描的最小间隔")
    scrape_after_scan: bool = Field(default=True, description="扫描后对新文件自动刮削")

    @field_validator("url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return _normalize_base_url(value)

    @field_validator("username", "password", "api_key")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @property
    def enabled(self) -> bool:
        if not self.url:
            return False
        return bool(self.api_key or (self.username and self.password))


class JackettConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str | None = Field(default=None, description="Jackett 地址, 含端口, 例如 http://192.168.1.10:9117")
    api_key: str | None = Field(default=None, description="Jackett 设置页里的 API Key")
    verify_tls: bool = Field(default=True, description="HTTPS 校验证书")

    @field_validator("url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return _normalize_base_url(value)

    @field_validator("api_key")
    @classmethod
    def _strip_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.api_key)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    qb: QbConfig = Field(default_factory=QbConfig)
    jackett: JackettConfig = Field(default_factory=JackettConfig)
