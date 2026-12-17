"""``examples/plugins/local.qbjackett`` 的行为测试.

插件按宿主的方式加载 (``plugin.py`` 作为包根, 相对导入其它模块), 因此这里复用
``importlib.util.spec_from_file_location`` 而不是把示例目录塞进 sys.path.
网络层用假 WebClient: 要验证的是"发什么请求、怎么解析", 不是 curl 本身.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from amane.plugin import PluginHttpError

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "plugins" / "local.qbjackett"


def _load(name: str) -> ModuleType:
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(
        name, EXAMPLE / "plugin.py", submodule_search_locations=[str(EXAMPLE)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def qbj() -> ModuleType:
    return _load("qbj_under_test")


class FakeResponse:
    def __init__(self, status: int = 200, text: str = "", content: bytes = b"", headers: dict[str, str] | None = None):
        self.status_code = status
        self.text = text
        self.content = content or text.encode()
        self.headers = headers or {}


class FakeWeb:
    """按 (method, path) 返回预置响应, 并记录每次调用的参数."""

    def __init__(self, responses: dict[tuple[str, str], FakeResponse] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((method, url, kwargs))
        path = url.split("://", 1)[-1]
        path = path[path.find("/") :] if "/" in path else "/"
        for (want_method, want_path), response in self.responses.items():
            if method.upper() == want_method.upper() and path.startswith(want_path):
                return response
        return FakeResponse(status=404, text="not found")

    async def get_bytes(self, url: str, **_kwargs: Any) -> bytes:  # pragma: no cover - 用例里替换
        raise AssertionError(f"unexpected get_bytes: {url}")


# --- staging ---


def test_infohash_is_sha1_of_raw_info_dict(qbj: ModuleType) -> None:
    info = b"d4:name4:teste"
    payload = b"d4:info" + info + b"e"
    assert qbj.staging.infohash(payload) == hashlib.sha1(info).hexdigest()


def test_infohash_returns_none_on_garbage(qbj: ModuleType) -> None:
    assert qbj.staging.infohash(b"not a torrent") is None


def test_infohash_from_magnet(qbj: ModuleType) -> None:
    hex_hash = "0123456789abcdef0123456789abcdef01234567"
    assert qbj.staging.infohash_from_magnet(f"magnet:?xt=urn:btih:{hex_hash}&dn=x") == hex_hash
    b32 = base64.b32encode(bytes.fromhex(hex_hash)).decode()
    assert qbj.staging.infohash_from_magnet(f"magnet:?xt=urn:btih:{b32}") == hex_hash
    assert qbj.staging.infohash_from_magnet("magnet:?xt=urn:btih:zzz") is None


# --- qb 客户端 ---


def test_add_torrent_sets_auto_tmm_false_and_metadata(qbj: ModuleType) -> None:
    web = FakeWeb({("POST", "/api/v2/torrents/add"): FakeResponse(text="Ok.")})
    config = qbj.config_model.QbConfig(url="http://127.0.0.1:8080", username="u", password="p")
    client = qbj.qb.QbClient(config, web)

    async def run() -> None:
        client._sid = "sid-value"  # 跳过登录, 只验证下发请求本身的形状
        await client.add_torrent(
            torrent=b"d4:infoe",
            magnet=None,
            filename="ABP-123.torrent",
            savepath="/media/movies",
            category=None,
            tags=("amane",),
        )

    asyncio.run(run())

    method, url, kwargs = web.calls[-1]
    assert method == "POST"
    assert url.endswith("/api/v2/torrents/add")
    body: bytes = kwargs["data"]
    assert b'name="autoTMM"\r\n\r\nfalse' in body
    assert b'name="savepath"\r\n\r\n/media/movies' in body
    assert b'name="tags"\r\n\r\namane' in body
    assert kwargs["headers"]["Content-Type"].startswith("multipart/form-data; boundary=")
    assert kwargs["cookies"] == {"SID": "sid-value"}


def test_login_extracts_sid(qbj: ModuleType) -> None:
    web = FakeWeb(
        {
            ("POST", "/api/v2/auth/login"): FakeResponse(
                text="Ok.", headers={"set-cookie": "SID=abc123; HttpOnly; path=/"}
            )
        }
    )
    config = qbj.config_model.QbConfig(url="http://127.0.0.1:8080", username="u", password="p")
    client = qbj.qb.QbClient(config, web)

    asyncio.run(client.login())
    assert client._sid == "abc123"
    assert client._sid_name == "SID"


def test_login_accepts_qb5_session_cookie(qbj: ModuleType) -> None:
    """qb 5.x: 登录成功是 204 + 空 body, 会话 cookie 名为 ``QBT_SID_<端口>``.

    按 4.x 的 ``200 "Ok."`` 判定会误报"用户名或密码错误" —— 容器里默认端口映射就会踩到.
    """
    web = FakeWeb(
        {
            ("POST", "/api/v2/auth/login"): FakeResponse(
                status=204, text="", headers={"set-cookie": "QBT_SID_8181=xyz789; HttpOnly; path=/"}
            )
        }
    )
    config = qbj.config_model.QbConfig(url="http://127.0.0.1:8181", username="u", password="p")
    client = qbj.qb.QbClient(config, web)

    asyncio.run(client.login())
    assert client._sid == "xyz789"
    assert client._sid_name == "QBT_SID_8181"

    async def run() -> None:
        await client._authed("GET", "/api/v2/app/version")

    web.responses[("GET", "/api/v2/app/version")] = FakeResponse(text="v5.1.0")
    asyncio.run(run())
    # 后续请求必须带上面那个 cookie 名, 否则 qb 不认
    assert web.calls[-1][2]["cookies"] == {"QBT_SID_8181": "xyz789"}


def test_login_tolerates_missing_set_cookie(qbj: ModuleType) -> None:
    """宿主 WebClient 的 cookie 仓在进程内共享: 已登录过时 qb 回 204 且不再重发 cookie.

    这种情况要按"已认证"处理, 否则同一进程里第二个 QbClient(下载 backend / 轮询 job)
    会被误判成密码错误 —— 容器端到端就是卡在这里.
    """
    web = FakeWeb(
        {
            ("POST", "/api/v2/auth/login"): FakeResponse(status=204, text=""),
            ("GET", "/api/v2/app/version"): FakeResponse(text="v5.3.1"),
        }
    )
    config = qbj.config_model.QbConfig(url="http://127.0.0.1:8181", username="admin", password="pw")
    client = qbj.qb.QbClient(config, web)

    asyncio.run(client.login())
    # 没有显式会话, 依赖共享 cookie 仓
    assert client._sid is None


def test_add_torrent_accepts_qb5_json_response(qbj: ModuleType) -> None:
    """5.x 的 add 回 JSON 而不是 ``Ok.``, 只认文本会把成功当拒绝."""
    body = '{"added_torrent_ids":["abc"],"failure_count":0,"pending_count":0,"success_count":1}'
    web = FakeWeb({("POST", "/api/v2/torrents/add"): FakeResponse(text=body)})
    config = qbj.config_model.QbConfig(url="http://127.0.0.1:8181", username="u", password="p")
    client = qbj.qb.QbClient(config, web)

    async def run() -> str:
        client._sid = "x"
        return await client.add_torrent(
            torrent=b"d4:infoe", magnet=None, filename="a.torrent", savepath="/downloads", tags=("amane",)
        )

    assert "success_count" in asyncio.run(run())


def test_add_torrent_reports_qb5_json_failure(qbj: ModuleType) -> None:
    body = '{"added_torrent_ids":[],"failure_count":1,"pending_count":0,"success_count":0}'
    web = FakeWeb({("POST", "/api/v2/torrents/add"): FakeResponse(text=body)})
    config = qbj.config_model.QbConfig(url="http://127.0.0.1:8181", username="u", password="p")
    client = qbj.qb.QbClient(config, web)

    async def run() -> None:
        client._sid = "x"
        await client.add_torrent(torrent=b"d4:infoe", magnet=None, filename="a.torrent", savepath="/downloads")

    with pytest.raises(PluginHttpError, match="拒绝添加任务"):
        asyncio.run(run())


def test_login_rejects_bad_credentials(qbj: ModuleType) -> None:
    web = FakeWeb({("POST", "/api/v2/auth/login"): FakeResponse(text="Fails.")})
    config = qbj.config_model.QbConfig(url="http://127.0.0.1:8080", username="u", password="p")
    client = qbj.qb.QbClient(config, web)

    with pytest.raises(PluginHttpError, match="用户名或密码"):
        asyncio.run(client.login())


def test_api_key_skips_login_endpoint(qbj: ModuleType) -> None:
    """qb >= 5.2 的 API Key 不能用于 /auth/login; 有 key 就必须完全不走登录."""
    web = FakeWeb({("GET", "/api/v2/app/version"): FakeResponse(text="v5.2.0")})
    config = qbj.config_model.QbConfig(url="http://127.0.0.1:8080", api_key="qbt_secret")
    client = qbj.qb.QbClient(config, web)

    assert asyncio.run(client.version()).startswith("qbittorrent v5.2.0")
    assert all("/auth/login" not in url for _, url, _ in web.calls)
    assert web.calls[0][2]["headers"]["Authorization"] == "Bearer qbt_secret"


def test_unconfigured_client_reports_readable_error(qbj: ModuleType) -> None:
    client = qbj.qb.QbClient(qbj.config_model.QbConfig(), FakeWeb())

    with pytest.raises(PluginHttpError, match="地址未配置"):
        asyncio.run(client.version())


def test_completed_parses_tags_and_category(qbj: ModuleType) -> None:
    body = (
        '[{"hash":"ABCDEF","name":"ABP-123","category":"movies","tags":"amane, 4k",'
        '"completion_on":1700000000,"save_path":"/media/movies"}]'
    )
    web = FakeWeb({("GET", "/api/v2/torrents/info"): FakeResponse(text=body)})
    config = qbj.config_model.QbConfig(url="http://127.0.0.1:8080", api_key="k")
    client = qbj.qb.QbClient(config, web)

    torrents = asyncio.run(client.completed())
    assert len(torrents) == 1
    assert torrents[0].hash == "abcdef"
    assert torrents[0].category == "movies"
    assert torrents[0].tags == ("amane", "4k")


# --- Jackett ---

TORZNAB_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:torznab="http://torznab.com/schemas/2015/feed">
  <channel>
    <item>
      <title>ABP-123 测试标题</title>
      <guid isPermaLink="false">abc-guid</guid>
      <link>http://jackett.local/dl/1?apikey=SECRET</link>
      <pubDate>Mon, 01 Dec 2025 10:00:00 +0000</pubDate>
      <size>1234567890</size>
      <jackettindexer>mteam</jackettindexer>
      <torznab:attr name="seeders" value="12"/>
      <torznab:attr name="peers" value="34"/>
      <torznab:attr name="category" value="2000"/>
      <torznab:attr name="infohash" value="ABCDEF0123"/>
    </item>
    <item>
      <title>没有下载地址的条目</title>
      <guid>x</guid>
    </item>
  </channel>
</rss>
"""


def test_jackett_search_parses_torznab(qbj: ModuleType) -> None:
    web = FakeWeb({("GET", "/api/v2.0/indexers/all/results/torznab/api"): FakeResponse(content=TORZNAB_XML.encode())})
    client = qbj.jackett.JackettClient(base_url="http://jackett.local:9117", api_key="SECRET", web=web)

    results = asyncio.run(client.search("ABP-123"))
    # 聚合搜索要等 Jackett 问完所有索引器, 实测 40s+: 单次超时不能沿用 30s 那档
    assert web.calls[0][2]["timeout"] == qbj.jackett.SEARCH_TIMEOUT_S == 120.0
    assert len(results) == 1
    found = results[0]
    assert found.title == "ABP-123 测试标题"
    assert found.key == "abc-guid"
    assert found.size == 1234567890
    assert found.seeders == 12
    assert found.peers == 34
    assert found.indexer == "mteam"
    assert found.infohash == "ABCDEF0123"
    # 前端拿到的字段里不能出现 link / apikey
    public = found.public()
    assert "link" not in public and "magnet" not in public
    assert "SECRET" not in str(public)
    assert public["has_torrent"] is True


def test_fetch_link_returns_torrent_bytes(qbj: ModuleType) -> None:
    torrent = b"d4:infoe"
    web = FakeWeb({("GET", "/dl/1337x/"): FakeResponse(content=torrent)})
    content, magnet = asyncio.run(qbj.routes._fetch_torrent_or_magnet(web, "http://jackett.local:9117/dl/1337x/?a=1"))
    assert content == torrent and magnet is None
    # 手动跟跳: 不能开自动跟随, 否则 302 到 magnet: 时 curl 直接报 Unsupported URL scheme
    assert web.calls[0][2]["allow_redirects"] is False


def test_fetch_link_treats_magnet_redirect_as_result(qbj: ModuleType) -> None:
    magnet = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=x"
    web = FakeWeb({("GET", "/dl/1337x/"): FakeResponse(status=302, headers={"Location": magnet})})
    content, got = asyncio.run(qbj.routes._fetch_torrent_or_magnet(web, "http://jackett.local:9117/dl/1337x/?a=1"))
    assert content is None and got == magnet


def test_fetch_link_follows_http_redirects(qbj: ModuleType) -> None:
    torrent = b"d4:infoe"
    web = FakeWeb(
        {
            ("GET", "/dl/1337x/"): FakeResponse(status=302, headers={"Location": "http://cdn.local/t.torrent"}),
            ("GET", "/t.torrent"): FakeResponse(content=torrent),
        }
    )
    content, magnet = asyncio.run(qbj.routes._fetch_torrent_or_magnet(web, "http://jackett.local:9117/dl/1337x/?a=1"))
    assert content == torrent and magnet is None
    assert len(web.calls) == 2


def test_jackett_search_rejects_empty_query(qbj: ModuleType) -> None:
    client = qbj.jackett.JackettClient(base_url="http://jackett.local:9117", api_key="k", web=FakeWeb())

    with pytest.raises(PluginHttpError, match="关键词"):
        asyncio.run(client.search("   "))


# --- 轮询 ---


class FakeQb:
    def __init__(self, torrents: list[Any]) -> None:
        self.torrents = torrents

    async def completed(self) -> list[Any]:
        return list(self.torrents)


class FakeHost:
    def __init__(self) -> None:
        self.scans: list[tuple[int, bool]] = []

    async def submit_scan(self, library_id: int, *, scrape_pending: bool = True) -> int:
        self.scans.append((library_id, scrape_pending))
        return len(self.scans)


def _torrent(qbj: ModuleType, *, hash_: str, category: str = "", tags: tuple[str, ...] = (), completion_on: int = 0):
    return qbj.qb.CompletedTorrent(
        hash=hash_, name=f"name-{hash_}", category=category, tags=tags, completion_on=completion_on
    )


def test_poll_first_run_only_builds_baseline(qbj: ModuleType, tmp_path: Path) -> None:
    config = qbj.config_model.Config.model_validate(
        {"qb": {"url": "http://qb:8080", "api_key": "k", "mappings": [{"tag": "amane", "library_id": 1}]}}
    )
    host = FakeHost()
    qb = FakeQb([_torrent(qbj, hash_="a", tags=("amane",), completion_on=1000)])
    poller = qbj.poll.Poller(data_dir=tmp_path, config=config, qb=qb, host=host)

    asyncio.run(poller.tick())
    assert host.scans == []
    state = __import__("json").loads((tmp_path / "state.json").read_text())
    assert state["baseline_at"] > 0
    assert state["seen"]["a"] == 1000


def test_poll_triggers_scan_once_for_new_completion(qbj: ModuleType, tmp_path: Path) -> None:
    config = qbj.config_model.Config.model_validate(
        {
            "qb": {
                "url": "http://qb:8080",
                "api_key": "k",
                "scan_cooldown_s": 0,
                "mappings": [{"tag": "amane", "library_id": 3}],
            }
        }
    )
    host = FakeHost()
    qb = FakeQb([])
    poller = qbj.poll.Poller(data_dir=tmp_path, config=config, qb=qb, host=host)

    asyncio.run(poller.tick())  # 基线: 空
    qb.torrents = [_torrent(qbj, hash_="b", tags=("amane",), completion_on=9_999_999_999)]
    asyncio.run(poller.tick())

    assert host.scans == [(3, True)]
    # 同一完成项再出现一次不重复触发
    asyncio.run(poller.tick())
    assert host.scans == [(3, True)]


def test_poll_matches_category_as_well_as_tag(qbj: ModuleType, tmp_path: Path) -> None:
    config = qbj.config_model.Config.model_validate(
        {
            "qb": {
                "url": "http://qb:8080",
                "api_key": "k",
                "scan_cooldown_s": 0,
                "mappings": [{"tag": "Movies", "library_id": 7}],
            }
        }
    )
    host = FakeHost()
    qb = FakeQb([])
    poller = qbj.poll.Poller(data_dir=tmp_path, config=config, qb=qb, host=host)

    asyncio.run(poller.tick())
    qb.torrents = [_torrent(qbj, hash_="c", category="movies", completion_on=9_999_999_999)]
    asyncio.run(poller.tick())

    assert host.scans == [(7, True)]


def test_poll_respects_cooldown_per_library(qbj: ModuleType, tmp_path: Path) -> None:
    config = qbj.config_model.Config.model_validate(
        {
            "qb": {
                "url": "http://qb:8080",
                "api_key": "k",
                "scan_cooldown_s": 600,
                "mappings": [{"tag": "amane", "library_id": 5}],
            }
        }
    )
    host = FakeHost()
    qb = FakeQb([])
    poller = qbj.poll.Poller(data_dir=tmp_path, config=config, qb=qb, host=host)

    asyncio.run(poller.tick())
    qb.torrents = [_torrent(qbj, hash_="d", tags=("amane",), completion_on=9_999_999_999)]
    asyncio.run(poller.tick())
    qb.torrents.append(_torrent(qbj, hash_="e", tags=("amane",), completion_on=9_999_999_998))
    asyncio.run(poller.tick())

    assert host.scans == [(5, True)]


def test_poll_noop_when_qb_unconfigured(qbj: ModuleType, tmp_path: Path) -> None:
    config = qbj.config_model.Config.model_validate({"qb": {}})
    host = FakeHost()
    poller = qbj.poll.Poller(data_dir=tmp_path, config=config, qb=FakeQb([]), host=host)

    asyncio.run(poller.tick())
    assert host.scans == []
    assert not (tmp_path / "state.json").exists()


# --- 搜索缓存 (落盘 ≤1 MiB + 最近一次回显) ---


def test_search_cache_persists_latest_and_keeps_secret_server_side(qbj: ModuleType, tmp_path: Path) -> None:
    cache_path = tmp_path / "search-cache.json"
    cache = qbj.routes.SearchCache(cache_path)
    results = [
        qbj.jackett.JackettResult(
            key="k1",
            title="ABP-123 结果",
            size=100,
            seeders=3,
            link="http://jackett.local/dl/x?apikey=SECRET",
            infohash="aa",
            indexer="1337x",
        )
    ]
    asyncio.run(cache.put("ABP-123", "all", results))

    reloaded = qbj.routes.SearchCache(cache_path)
    latest = reloaded.latest()
    assert latest["query"] == "ABP-123"
    assert latest["count"] == 1
    assert latest["items"][0]["title"] == "ABP-123 结果"
    # 对外回显不能带 link / apikey
    assert "link" not in latest["items"][0] and "SECRET" not in str(latest)
    # 服务端按 key 还能取回真实链接
    found = asyncio.run(reloaded.get("k1"))
    assert found is not None and "SECRET" in found.link


def test_search_cache_caps_file_at_one_mib(qbj: ModuleType, tmp_path: Path) -> None:
    cache_path = tmp_path / "search-cache.json"
    cache = qbj.routes.SearchCache(cache_path)
    results = [
        qbj.jackett.JackettResult(key=f"k{i}", title=f"{i}-" + "x" * 60_000, link=f"http://j/dl?i={i}")
        for i in range(40)
    ]
    asyncio.run(cache.put("big", "all", results))

    assert cache_path.stat().st_size <= 1024 * 1024
    reloaded = qbj.routes.SearchCache(cache_path)
    assert 0 < reloaded.latest()["count"] < len(results)


def test_routes_search_persists_and_latest_reads_back(qbj: ModuleType, tmp_path: Path) -> None:
    web = FakeWeb({("GET", "/api/v2.0/indexers/all/results/torznab/api"): FakeResponse(content=TORZNAB_XML.encode())})
    config = qbj.config_model.Config.model_validate(
        {"jackett": {"url": "http://jackett.local:9117", "api_key": "SECRET"}}
    )
    routes = qbj.routes.Routes(
        context=None,  # type: ignore[arg-type]
        config=config,
        web_client=web,
        staging_dir=tmp_path / "staging",
        data_dir=tmp_path,
    )

    data = asyncio.run(routes.search({"query": "ABP-123"}))
    assert data["query"] == "ABP-123" and data["count"] == 1
    assert (tmp_path / "search-cache.json").is_file()

    # 模拟"重启后重建 Routes": 新实例从磁盘读回最近一次结果
    rebuilt = qbj.routes.Routes(
        context=None,  # type: ignore[arg-type]
        config=config,
        web_client=FakeWeb(),
        staging_dir=tmp_path / "staging",
        data_dir=tmp_path,
    )
    latest = asyncio.run(rebuilt.search_latest())
    assert latest["query"] == "ABP-123"
    assert [item["title"] for item in latest["items"]] == ["ABP-123 测试标题"]


# --- 下发: 链接失败时回退 magneturl ---


def test_download_falls_back_to_magnet_when_link_fails(qbj: ModuleType, tmp_path: Path) -> None:
    from types import SimpleNamespace

    class Lib:
        id = 1
        path = "/media/lib"

    class Host:
        def __init__(self) -> None:
            self.job = None

        async def libraries(self) -> list[Lib]:
            return [Lib()]

        async def submit_download(self, job: Any) -> int:
            self.job = job
            return 42

    host = Host()
    config = qbj.config_model.Config.model_validate({})
    # link 取回 200 但空内容; 结果里带 magneturl 时应回退, 不能直接 502
    web = FakeWeb({("GET", "/dl/x"): FakeResponse(status=200, content=b"")})
    routes = qbj.routes.Routes(
        context=SimpleNamespace(host=host),  # type: ignore[arg-type]
        config=config,
        web_client=web,
        staging_dir=tmp_path / "staging",
        data_dir=tmp_path,
    )
    magnet = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=x"
    result = qbj.jackett.JackettResult(key="k1", title="t", link="http://jackett.local/dl/x", magnet=magnet)
    asyncio.run(routes._cache.put("q", "all", [result]))

    out = asyncio.run(routes.download({"key": "k1", "library_id": 1}))
    assert out["task_id"] == 42
    assert host.job is not None
    assert host.job.magnet == magnet
    assert host.job.infohash == "0123456789abcdef0123456789abcdef01234567"


def test_download_reports_fetch_error_when_no_magnet_fallback(qbj: ModuleType, tmp_path: Path) -> None:
    from types import SimpleNamespace

    class Lib:
        id = 1
        path = "/media/lib"

    class Host:
        async def libraries(self) -> list[Lib]:
            return [Lib()]

        async def submit_download(self, job: Any) -> int:  # pragma: no cover - 不应走到这里
            raise AssertionError("不应提交")

    config = qbj.config_model.Config.model_validate({})
    web = FakeWeb({("GET", "/dl/x"): FakeResponse(status=200, content=b"")})
    routes = qbj.routes.Routes(
        context=SimpleNamespace(host=Host()),  # type: ignore[arg-type]
        config=config,
        web_client=web,
        staging_dir=tmp_path / "staging",
        data_dir=tmp_path,
    )
    result = qbj.jackett.JackettResult(key="k1", title="t", link="http://jackett.local/dl/x")
    asyncio.run(routes._cache.put("q", "all", [result]))

    with pytest.raises(PluginHttpError, match="取回种子失败"):
        asyncio.run(routes.download({"key": "k1", "library_id": 1}))
