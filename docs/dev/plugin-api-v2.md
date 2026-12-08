# 集成插件 (插件 API v2) 实现笔记

> 对外契约看 [plugins.md](plugins.md#集成类插件-api-v2), 用户视角看 [../user/plugins.md](../user/plugins.md#集成类插件).
> 本文只记**实现**: 边界取舍、数据流、必须同步的穷举表、测试策略与踩过的坑.

## 范围

v1 把插件限制在"元数据来源"与"播放源"两种能力里, 二者都挂在刮削 DAG 上. v2 增加第三种能力 `integration`:
插件不进聚合链, 而是自带 HTTP 路由、周期任务与页面, 并通过受限主机能力提交扫描与下发.

| 新增 | 改动 |
| ------ | ------ |
| `plugins/host.py` (受限主机能力) | `plugins/models.py` (版本集合 / `INTEGRATION` / `descriptor.ui`) |
| `plugins/runtime.py` (路由表 + job + backend 聚合) | `plugins/api.py` (`IntegrationPlugin` 与全部新契约) |
| `api/routes/plugin_gateway.py` (单条网关) | `plugins/packaging.py` (版本判定改集合 / 能力双向校验) |
| `api/routes/plugin_ui.py` (静态直出) | `app/runtime.py` · `app/bootstrap.py` (生命周期) |
| `handlers/download.py` (`DOWNLOAD`) | `api/{app,spa}.py` · `api/routes/__init__.py` (挂载与保留前缀) |
| `examples/plugins/local.qbjackett/` | `db/models.py` · `handlers/{models,__init__}.py` (任务类型) |
| `web/src/routes/plugin.$pluginId.tsx` | `web/` 的穷举表与 i18n · `plugin/__init__.py` 导出面 |

## 为什么"只写插件"不行

三条硬约束, 任一条都足以否掉纯插件方案:

1. **能力模型是封闭的.** v1 插件进程内虽然可信, 但契约只给 `PluginContext`(http/web_client/data_dir);
   拿不到 `Repository`、`Worker`, 也没有任何"挂路由"的入口 —— 路由要先进 `app.router`.
2. **前端是编译产物.** `web/src/routeTree.gen.ts` 由 vite 插件扫 `web/src/routes/` 生成, 运行期没有加载点.
   插件无法往 React 树里注入组件, 页面只能由插件自带、宿主用 iframe 承载.
3. **任务类型是封闭枚举.** worker 只认 `build_handlers()` 里的键; 插件建不了自己的任务类型,
   也就无法让"下载"这类操作进入统一的任务列表、日志与重试.

## 四处边界取舍

### 路由: 单一网关, 不动态挂 `APIRoute`

`/api/plugin/{plugin_id}/{subpath:path}` 一条路由, 请求期查当前 `PluginRuntime` 的路由表.

动态 `app.router.routes.extend(...)` 也能跑通, 但代价是 `/api/docs/openapi.json` 的内容随**已装插件**浮动:
`just generate` 的产物不可复现, CI 的 `git diff --exit-code -- web/openapi.json web/src/client` 失去基线,
卸载时还要按对象身份精确摘除路由. 单条网关把这些都变成运行期查表, 卸载即 404.

网关自身 `include_in_schema=False`, 因此**不进 openapi**; 插件路由的形状不参与前端 SDK 生成.

### 页面: iframe, 不用 `SchemaForm`

`SchemaForm` 能渲染出字段, 但没有第二个动作槽(放不下"测试连接"), 也不支持跨字段联动回显
(选中媒体库后回显路径与模板). 硬撑等于在核心再造一套表单 DSL, 而插件本来就该自由排版.
iframe 的代价是视觉不统一 —— 插件页自带一套中性 CSS 变量, 初值读宿主 `localStorage` 的配色.

### 能力: `HostServices`, 不给 `Repository`

插件拿到 `Repository` 就能绕过任务系统直接写库, 也能自己派发后继任务, 之后没有任何一致性与审计.
`HostServices` 只开三件事: 读媒体库快照、提交扫描、提交下载. 需要新能力时应扩展这个接口并写清权限边界.

`staging_dir` 是同一逻辑的延伸: 插件写种子文件的位置由主机指定, `submit_download` 按目录归属核对路径,
而不是信任插件传来的绝对路径.

### 下载: 核心 handler + 插件 backend

`DOWNLOAD` 是核心任务类型, 执行体由插件提供. 反过来(插件自己起任务/自己调下载器)就不进任务树,
失败无从重试、日志无处归集.

handler **不派发后继任务**: 「下载完成后扫描」需要知道完成时刻, 而这只有下载器知道(qb 的 `completion_on`),
所以由插件自己的周期任务在做, 不在下载链上. 这也避免了"下载 handler 里 create_task"这种隐式扇出.

## 数据流

下发:

```
插件页(iframe) ──POST /api/plugin/<id>/download {key, library_id}──▶ 插件 routes
                                                                     │ 查 TTL 缓存拿真实 Link
                                                                     ▼
                                                        服务端取 .torrent ──▶ staging_dir
                                                                     │ host.submit_download(DownloadJob)
                                                                     ▼
                                                     TaskType.DOWNLOAD ──▶ 插件 DownloadBackend.add()
                                                                     │  multipart + autoTMM=false
                                                                     ▼
                                                                  qb /api/v2/torrents/add
```

联动:

```
插件 job(每 poll_interval_s) ──▶ qb /torrents/info?filter=completed
                                     │ 与 state.json 的基线/seen 比对
                                     ▼
                    命中「标签或分类 → library_id」 ──▶ host.submit_scan(lib)
                                                          │ scan={add}
                                                          ▼
                                                TaskType.REFRESH ──▶ 登记 MediaFile, 扇出 SCRAPE
```

## 生命周期

`PluginRuntime` 与 `PlaybackFactory` 同级: 每次 `rebuild` 构造一份新实例, 路由表 / job 列表 / backend 全在里面.

- 构建在**同步段**完成(只装配对象), `start()` 在异步段起 task.
- `_apply_rebuild_unlocked` 里**先 `start()` 新的再 `aclose()` 旧的** —— 反序会在两次 tick 之间留空窗.
- `routes` / `jobs` / `download_backend` 三项**分别容错**: 一个坏 job 不该把设置页一起摘掉,
  用户正是靠那个页面把配置改对.
- job 失败按 `interval × 2^n` 退避, 上限 `max(interval × 8, 1h)`; 每 tick 套 `asyncio.timeout(job.timeout_s)`.
  插件在事件循环上跑, 一个卡死的 job 会拖住整个服务端.
- 跨 rebuild 的状态必须自己落盘(插件 `data_dir`), 内存状态不保留.

## 新增任务类型的必改清单

`TaskType` 是封闭枚举, 加一个值要同步 10 处; 漏任何一处都是编译期或运行期硬失败:

| 位置 | 作用 | 漏了会怎样 |
| ------ | ------ | ------ |
| `db/models.py::TaskType` | 枚举值 | 无法建任务 |
| `app/runtime.py::build_handlers` | 注册 handler | worker 启动时缺键, 认领到该类型的任务直接崩 |
| `api/models/tasks.py::TaskResultPayload` | 判别联合加结果模型 | 详情接口 500(联合校验失败) |
| `tests/handlers/test_protocol.py::RESULT_CASES` | 落库契约用例 | `test_every_result_model_has_a_case` 失败 |
| `tests/api/test_tasks.py` 的提交守卫 | `TaskSubmission` 与 `TaskType` 对账 | 测试失败; 内部类型要显式登记豁免 |
| `api/routes/tasks.py::_LIBRARY_TASK_TYPES` | 列表标题取库名 | 标题空; 若要自定义标题需另加分支 |
| `web/src/lib/exhaustive-maps.ts::TASK_TYPES` | 前端类型清单 | `pnpm check` 编译期报错 |
| `web/src/lib/task/display.ts::TASK_ICONS` | 图标映射 | 同上 |
| `web/src/components/task/task-result-panel.tsx` | 结果面板分支 | 同上(联合收窄到 `never`) |
| `web/src/i18n/locales/*/tasks.json` | `filters.<type>` 等文案 | 界面显示原始 key |

`DOWNLOAD` 是**内部类型**: 不进 `TaskSubmission`, 因此不开放 `POST /tasks`. 载荷含下载器侧保存路径与
staging 文件名, 让客户端手搓既没有意义, 也多一条不受控的写入面.

## 测试策略

- **单测用假 `WebClient`**: 宿主网络层是 `curl_cffi` 封装, 没有 httpx 那种 `MockTransport`;
  直接给一个只实现 `request()` 的替身, 断言"发了什么请求、怎么解析".
- **装配测试**写临时插件目录, 走 `PluginManager.discover()` 全流程(含能力校验与 `ui` 入口存在性).
- **端到端**用真 `qbittorrent-nox` + 假 Torznab: Jackett 只替掉 HTTP 外壳(Torznab XML 是它对外承诺的稳定层),
  种子落盘、infohash、multipart、savepath、标签、完成事件与扫描触发全是真的.
- **界面**用 playwright + firefox 截图四视图. 注意:**截图脚本要手动塞 `amane_token` cookie**,
  真实路径是 SPA 用 Bearer 请求成功后由中间件下发(path=`/api`).
- 本地等价的 CI 门槛: `ruff check` / `ruff format --check` / `pyright` / `ty check` / `pytest`.
  **pyright 必跑** —— 本次就是只跑了 ruff + pytest, 漏掉 pyright 让 CI 挂掉(见下).

## 踩坑

| 现象 | 原因 | 修法 |
| ------ | ------ | ------ |
| `/plugin-ui/...` 返回 SPA 首页 | `_SPAFallbackMiddleware` 的 catch-all 先命中 | 把 `/plugin-ui/` 加进 `api/spa.py::_RESERVED_PREFIXES` |
| iframe 里写请求全 403 | 加了 `sandbox`, 变 opaque origin, cookie 不发送且 `Sec-Fetch-Site: cross-site` | 不加 `sandbox`; 同源是其前提 |
| 能从 `/plugin-ui/x/plugin.py` 下到源码 | 静态根取成了插件目录 | 根仍为插件目录, 但只放行 `ui/` 子树 + 扩展名白名单 |
| qb 任务跑到别的目录 | `autoTMM=true` 时分类自带保存路径覆盖 `savepath` | 显式 `autoTMM=false` |
| 存插件配置 422 `EmptyPluginConfig` | `Plugin` 漏声明 `config_model` | `config_model = Config` |
| 下载任务永远"插件未启用或不可用" | `_rebuild()` 里 `build_handlers()` 没传 `plugin_runtime=` | 传进去(默认值 None 掩盖了问题) |
| 启动即崩 `TypeError: _log() got unexpected keyword` | stdlib `logging` 不吃 structlog 那种 kwargs | 改 `%s` 占位或 `extra={}` |
| CI pyright 5 errors | `Library.id` / `Task.id` 是 `int \| None` | 提交时用入参(已是 int); 返回值判空后抛错, 不硬转 |
| 一装插件就扫爆整库 | 首次轮询把历史完成任务当"新完成" | 首跑只建基线, 只处理 `completion_on > baseline_at` |

## 与上游的关系

改动**全部是新增面**, v1 行为不变: 版本判定从"等于常量"改成"属于集合", 存量插件因为 `api_version`
默认值就是这个常量而自动通过; `SourceDescriptor.ui` 有默认值, `PluginContext.host` 有默认值.

合并上游时可能冲突的文件集中在:

- `plugins/models.py` · `plugins/api.py` · `plugins/packaging.py` · `plugins/manager.py`
- `app/runtime.py`(`_rebuild` / `build_handlers`) · `app/bootstrap.py`
- `api/app.py` · `api/spa.py::_RESERVED_PREFIXES` · `api/routes/__init__.py`
- `api/models/tasks.py::TaskResultPayload` · `api/routes/tasks.py::_LIBRARY_TASK_TYPES`
- `tests/handlers/test_protocol.py::RESULT_CASES` · `tests/api/test_tasks.py` 的提交守卫
- `web/src/lib/{exhaustive-maps,task/display}.ts` · `components/task/task-result-panel.tsx`

上游新增 `TaskType` 时会先在 web 的穷举表上报编译错 —— 这正好充当提醒, 不会静默漏配.
升级步骤: `git fetch upstream && git merge upstream/main`, 然后跑一遍全套检查.
