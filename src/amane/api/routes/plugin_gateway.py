"""插件路由网关: ``/api/plugin/<插件 ID>/<子路径>``.

不动态往 ``app.router`` 上挂插件的 ``APIRoute``: 那样 ``/api/docs/openapi.json`` 的内容会随已安装
插件浮动, ``just generate`` 与 CI 的 diff 基线随之变得不可判定; 卸载时还要精确摘除路由. 这里固定
一条路由, 在请求期查当前 ``PluginRuntime`` 的路由表 —— 路由表随 rebuild 整体替换, 安装/禁用立刻生效.

鉴权完全复用 ``/api`` 那一套 (Bearer 或同值 cookie, 写方法另做来源检查), 不需要登记豁免.
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from ...plugins.api import PluginHttpError, PluginRequest, PluginResponse
from ..deps import RuntimeDep

logger = structlog.get_logger("amane.plugin_gateway")

router = APIRouter(prefix="/plugin", tags=["plugin-gateway"])

_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]

#: 插件路由的请求体上限: 种子文件走 staging 落盘, 不从 HTTP body 过; 这里只收 JSON 指令.
MAX_PLUGIN_BODY_BYTES = 256 * 1024

#: 单次插件处理的时间上限. 插件在事件循环上跑, 卡住会连带拖慢整个服务端.
#: 集成类插件可能同步等外部聚合搜索 (Jackett 全索引器实测 40s+), 留到 3 分钟.
PLUGIN_ROUTE_TIMEOUT_S = 180.0


@router.api_route("/{plugin_id}", methods=_METHODS, include_in_schema=False)
@router.api_route("/{plugin_id}/{subpath:path}", methods=_METHODS, include_in_schema=False)
async def dispatch(plugin_id: str, request: Request, runtime: RuntimeDep, subpath: str = "") -> Response:
    table = runtime.plugin_runtime.route_table(plugin_id) if runtime.plugin_runtime is not None else None
    if table is None:
        raise HTTPException(status_code=404, detail="插件不存在或未提供路由")

    matched = table.match(request.method, subpath)
    if matched is None:
        raise HTTPException(status_code=404, detail="插件路由不存在")

    body = await request.body()
    if len(body) > MAX_PLUGIN_BODY_BYTES:
        raise HTTPException(status_code=413, detail="请求体过大")

    plugin_request = PluginRequest(
        method=request.method,
        subpath=subpath,
        query=dict(request.query_params),
        headers={key.lower(): value for key, value in request.headers.items()},
        body=body,
    )

    async with table.gate:
        try:
            async with asyncio.timeout(PLUGIN_ROUTE_TIMEOUT_S):
                outcome = await matched.route.handler(plugin_request)
        except PluginHttpError as exc:
            # 插件写给用户看的话, 原样透出; 不含密钥是插件契约的一部分.
            raise HTTPException(status_code=exc.status, detail=exc.detail) from None
        except TimeoutError:
            logger.warning("plugin route timed out", plugin=plugin_id, path=subpath)
            raise HTTPException(status_code=504, detail="插件处理超时") from None
        except Exception:
            # 异常文本可能带上游地址或配置, 不进响应体; 只留日志.
            logger.exception("plugin route failed", plugin=plugin_id, path=subpath)
            raise HTTPException(status_code=500, detail="插件处理失败") from None

    return _to_response(outcome)


def _to_response(outcome: Any) -> Response:
    if isinstance(outcome, PluginResponse):
        headers = dict(outcome.headers)
        if outcome.text is not None:
            return Response(content=outcome.text, status_code=outcome.status, headers=headers, media_type="text/plain")
        if outcome.json is None:
            return Response(status_code=outcome.status or 204, headers=headers)
        return JSONResponse(outcome.json, status_code=outcome.status, headers=headers)
    if outcome is None:
        return Response(status_code=204)
    if isinstance(outcome, dict | list):
        return JSONResponse(outcome)
    logger.error("plugin route returned unsupported type", type=type(outcome).__name__)
    raise HTTPException(status_code=500, detail="插件返回了不受支持的类型")
