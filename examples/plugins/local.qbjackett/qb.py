"""qbittorrent WebAPI 客户端.

两种鉴权: qb >= 5.2 的 API Key (``Authorization: Bearer``) 与经典的 WebUI 登录 (表单换 ``SID``
cookie). 有 Key 就完全跳过登录端点 —— 官方限制 API Key 不能用于 ``/auth/login`` / ``/auth/logout``.

下发时 ``autoTMM`` 必须为 ``false``: 为 true 时 qb 用分类自带的保存路径覆盖 ``savepath``,
表现为「任务跑到别的目录」, 而 amane 永远扫不到新文件.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any

from amane.plugin import PluginHttpError, SourceError, WebClient

from .config_model import QbConfig
from .netutil import use_proxy_for

_TIMEOUT_S = 20.0


@dataclass(frozen=True, slots=True)
class CompletedTorrent:
    """qb 侧一个已完成的任务; 只取识别归属与去重需要的字段."""

    hash: str
    name: str
    category: str | None = None
    tags: tuple[str, ...] = ()
    completion_on: int = 0
    save_path: str | None = None


def _multipart(fields: dict[str, str], file_field: str, filename: str, content: bytes) -> tuple[bytes, str]:
    """手拼 multipart/form-data.

    宿主 ``WebClient.request`` 只透传 ``data``, 没有 ``files`` 参数; curl 会按裸 body 默认补
    ``application/x-www-form-urlencoded``, 因此调用方必须显式覆盖 ``Content-Type``.
    """
    boundary = uuid.uuid4().hex
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
            f"Content-Type: application/x-bittorrent\r\n\r\n"
        ).encode()
    )
    parts.append(content)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class QbClient:
    """一次配置一个实例; ``SID`` 在实例内复用, 403 时重登一次."""

    def __init__(self, config: QbConfig, web: WebClient, *, max_attempts: int | None = None) -> None:
        # 允许未配置: 插件在 rebuild 期就会装配 job/backend, 而用户正是在设置页里填地址.
        # 真正发请求时才要求 address 存在.
        self._base = (config.url or "").rstrip("/")
        self._api_key = config.api_key
        self._username = config.username
        self._password = config.password
        self._paused = config.paused
        self._web = web
        self._sid: str | None = None
        self._use_proxy = use_proxy_for(self._base) if self._base else False
        # 测试连接只发一次: 默认重试 3 次会让「点了测试没反应」变成 8 秒的等待.
        self._max_attempts = max_attempts

    # --- 基础请求 ---

    def _headers(self) -> dict[str, str]:
        headers = {"Referer": self._base, "Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> Any:
        cookies = {"SID": self._sid} if self._sid else None
        if not self._base:
            raise PluginHttpError(400, "下载器地址未配置")
        try:
            return await self._web.request(
                method,
                f"{self._base}{path}",
                headers={**self._headers(), **(headers or {})},
                cookies=cookies,
                use_proxy=self._use_proxy,
                timeout=_TIMEOUT_S,
                max_attempts=self._max_attempts,
                **kwargs,
            )
        except SourceError as exc:
            raise self._translate(exc) from exc

    def _translate(self, exc: SourceError) -> PluginHttpError:
        status = getattr(exc, "http_status", None)
        if status == 403:
            return PluginHttpError(403, "qb 拒绝访问: IP 可能被封禁, 或 WebUI 开启了 Host header 校验")
        if status == 401:
            return PluginHttpError(401, "qb 认证失败: 请检查用户名密码或 API Key")
        if status == 404:
            return PluginHttpError(502, "qb 接口不存在: 请确认地址与端口指向 qbittorrent 而不是别的服务")
        return PluginHttpError(502, f"无法连接 qb: {_reason_text(exc)}")

    # --- 鉴权 ---

    async def login(self) -> None:
        if self._api_key:
            return
        if not (self._username and self._password):
            raise PluginHttpError(400, "未填写用户名密码, 也没有 API Key")
        response = await self._request(
            "POST",
            "/api/v2/auth/login",
            data={"username": self._username, "password": self._password},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        text = (response.text or "").strip()
        if text != "Ok.":
            raise PluginHttpError(401, "qb 用户名或密码错误")
        self._sid = _sid_from(response.headers.get("set-cookie") or "")

    async def _authed(self, method: str, path: str, **kwargs: Any) -> Any:
        # 先判地址: 没地址时"缺凭据"是误导, 真正的原因是还没配置下载器.
        if not self._base:
            raise PluginHttpError(400, "下载器地址未配置")
        if not self._api_key and self._sid is None:
            await self.login()
        try:
            return await self._request(method, path, **kwargs)
        except PluginHttpError as exc:
            # SID 会过期 (qb 重启 / 会话超时): 重登一次再试. API Key 模式不需要重试.
            if exc.status != 403 or self._api_key:
                raise
            self._sid = None
            await self.login()
            return await self._request(method, path, **kwargs)

    # --- 能力 ---

    async def version(self) -> str:
        response = await self._authed("GET", "/api/v2/app/version")
        text = (response.text or "").strip()
        if not text:
            raise PluginHttpError(502, "qb 没有返回版本号")
        webapi = ""
        try:
            api_response = await self._authed("GET", "/api/v2/app/webapiVersion")
            webapi = (api_response.text or "").strip()
        except PluginHttpError:
            webapi = ""
        return f"qbittorrent {text}" + (f" (WebAPI {webapi})" if webapi else "")

    async def completed(self) -> list[CompletedTorrent]:
        response = await self._authed("GET", "/api/v2/torrents/info?filter=completed")
        try:
            payload = json.loads(response.text or "[]")
        except ValueError as exc:
            raise PluginHttpError(502, "qb 返回的任务列表不是 JSON") from exc
        if not isinstance(payload, list):
            raise PluginHttpError(502, "qb 返回的任务列表格式不正确")
        out: list[CompletedTorrent] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            infohash = item.get("hash")
            if not isinstance(infohash, str) or not infohash:
                continue
            tags = item.get("tags")
            out.append(
                CompletedTorrent(
                    hash=infohash.lower(),
                    name=str(item.get("name") or ""),
                    category=(str(item["category"]) or None) if item.get("category") is not None else None,
                    tags=tuple(part.strip() for part in str(tags).split(",") if part.strip()) if tags else (),
                    completion_on=int(item.get("completion_on") or 0),
                    save_path=item.get("save_path"),
                )
            )
        return out

    # --- 下发 ---

    async def add_torrent(
        self,
        *,
        torrent: bytes | None,
        magnet: str | None,
        filename: str,
        savepath: str,
        category: str | None = None,
        tags: tuple[str, ...] = (),
    ) -> str:
        """返回 qb 的应答文本; 成功为 ``Ok.``, 其余情况按失败抛出."""
        fields: dict[str, str] = {
            "savepath": savepath,
            "autoTMM": "false",
            "paused": "true" if self._paused else "false",
            "root_folder": "true",
        }
        if category:
            fields["category"] = category
        if tags:
            fields["tags"] = ",".join(tags)

        if torrent is not None:
            body, content_type = _multipart(fields, "torrents", filename or "download.torrent", torrent)
            response = await self._authed(
                "POST",
                "/api/v2/torrents/add",
                data=body,
                headers={"Content-Type": content_type},
            )
        else:
            if not magnet:
                raise PluginHttpError(400, "既没有种子文件也没有磁力链接")
            fields["urls"] = magnet
            response = await self._authed(
                "POST",
                "/api/v2/torrents/add",
                data=fields,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )

        text = (response.text or "").strip()
        if text == "Ok.":
            return text
        detail = text[:120] or f"HTTP {response.status_code}"
        raise PluginHttpError(502, f"qb 拒绝添加任务: {detail}")


def _sid_from(raw: str) -> str | None:
    if not raw:
        return None
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except Exception:
        return None
    morsel = jar.get("SID")
    return morsel.value if morsel is not None else None


def _reason_text(exc: SourceError) -> str:
    """把失败原因翻译成用户能据以行动的说明. 不暴露上游 URL."""
    status = getattr(exc, "http_status", None)
    if status:
        return f"HTTP {status}"
    reason = str(getattr(exc, "reason", None) or "")
    if "timeout" in reason:
        return "连接超时, 请检查地址与端口"
    if reason in {"network", "http_error"}:
        return "连接被拒绝或超时, 请确认 qb 正在运行且 WebUI 端口可访问"
    if "login_required" in reason:
        return "需要登录, 请检查用户名密码"
    return "网络错误, 请检查地址与端口"
