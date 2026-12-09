<div align="center">

<img src="assets/logo.svg" width="96" alt="Amane logo">

# Amane · EE 分支

**插件 API v2 · 下载器与索引器接入**

在 [sqzw-x/amane](https://github.com/sqzw-x/amane) 之上扩展插件能力: 第三方插件可以自带 HTTP 路由、周期任务与页面,
把 qbittorrent、Jackett 这类外部服务接进来, 让"搜索 → 下发 → 下载完成 → 自动扫描入库"成为一条闭环.

本分支基于上游 `v0.33.0`; 上游 `main` 不动, 全部改动只在 `ee`.

</div>

---

## 这个分支加了什么

| 能力 | 说明 |
| ------ | ------ |
| **集成类插件** (插件 API v2) | 新增 `integration` 能力与 `IntegrationPlugin` 基类: 插件自带路由、周期任务、下载器后端与页面, 不进刮削 DAG |
| **路由网关** | `/api/plugin/<插件 ID>/...` 单条网关, 请求期查当前路由表; 鉴权与来源检查完全复用 `/api` 那一套 |
| **插件页面** | `/plugin-ui/<插件 ID>/...` 同源直出插件自带前端; 宿主提供 `/plugin/<插件 ID>` 容器页 (标题 + 返回 + iframe) |
| **下载任务** | 新增 `TaskType.DOWNLOAD`: 下载进入统一的任务列表、日志、重试; 执行体由插件提供 |
| **受限主机能力** | `HostServices` 只开三件事: 读媒体库快照、提交扫描、提交下载 —— 插件拿不到 Repository |
| **示例插件** | `examples/plugins/local.qbjackett`: qbittorrent + Jackett 的完整实现, 含设置页、搜索、下发与完成联动 |

改动全部是**新增面**, v1 插件行为不变: 版本判定从"等于常量"改成"属于集合", 存量插件无需改一行代码.

## 功能

### 集成插件能做什么

- **自带页面**: 插件目录下放 `ui/`, 宿主按 `/plugin-ui/<id>/<descriptor.ui>` 直出, 并在插件卡片上给「打开」入口.
- **跑周期任务**: 由 `PluginJob` 声明间隔与超时, 失败按指数退避, 随配置变更整体重建.
- **提交扫描**: 调 `host.submit_scan(library_id)` 让指定媒体库执行一次"扫描新文件"(`REFRESH`, `scan=add`).
- **提交下载**: 调 `host.submit_download(job)` 落一条 `DOWNLOAD` 任务, 由插件自己的下载器后端执行.

插件拿不到 `Repository` / `Worker` / FastAPI 应用, 因此无法绕过任务系统直接写库 —— 这是刻意划的边界.

### qbittorrent + Jackett 插件

![下载器与映射](docs/assets/screenshots/ee-plugin-settings.webp)

![搜索下发](docs/assets/screenshots/ee-plugin-search.webp)

**下发链**: 插件页搜索 → 服务端按 `key` 取回真实种子链接(浏览器拿不到 Link 与 apikey)→ 落 staging →
`DownloadJob` → `DOWNLOAD` 任务 → qb `/api/v2/torrents/add`(multipart, `autoTMM=false`, 打标签, 指定保存路径).

**联动链**: 插件周期任务拉 qb `torrents/info?filter=completed` → 与本地基线比对 → 命中「标签/分类 → 媒体库」映射
→ `host.submit_scan()` → `REFRESH` 登记新文件并扇出刮削.

关键的几个实现细节:

- **首次只建基线**: 否则一装插件就会把库里所有历史完成的种子当成"新完成", 一次扫爆整库.
- **`autoTMM=false`**: 为 `true` 时 qb 用分类自带的保存路径覆盖 `savepath`, 表现为"任务跑到别的目录而没人扫得到".
- **路径视图可覆盖**: qb 在容器或另一台机时, 它看到的路径与这里不同, 映射项支持单独填"qb 侧路径".
- **`savepath` 是给 qb 的**: 同机同路径且库为 `native` 时, 文件监控本来就会发现新文件 —— 轮询是给跨机/容器/CloudDrive 兜底的.

## 快速开始

```bash
# 1. 装插件: 目录名必须就是插件 ID
cp -r examples/plugins/local.qbjackett "$AMANE_DATA_DIR/plugins/sources/"
#   或打包成 zip 后在「插件」页上传 (plugin.py 需在 zip 根或唯一顶层目录)

# 2. 启动 amane, 打开「插件」页 → 卡片上的「打开」
```

页面里三步配完:

1. **下载器**: 地址与端口、用户名密码(或 qb ≥ 5.2 的 API Key). 有 Key 时完全跳过登录端点 —— qb 不允许 API Key 用于 `/auth/login`.
2. **索引器**: Jackett 地址与端口、API Key(设置页顶部那只, 不是 WebUI 密码).
3. **映射**: 一行一个「标签/分类 → 媒体库」, 选中库后回显路径与视频模板.

每个标签页都有「测试 / 取消 / 保存」, 测试用的是**表单当前值**, 不必先保存. 之后在「搜索下载」里搜关键词、选目标库、行内下发.

## 获取产物

发布由 tag 触发: `git tag v0.33.1 && git push origin v0.33.1` 会并行跑 Windows 打包、CLI 交叉编译与 Docker 构建,
并把产物挂到同一个 Release 上.

| 产物 | 位置 |
| ------ | ------ |
| Windows x64 桌面版 | Release 里的 `Amane-v<版本>-windows-x64.zip` |
| Linux x64 / arm64 | Release 里的 `amane-linux-amd64` / `amane-linux-arm64` (CLI 二进制) |
| Docker (多架构) | `docker pull ghcr.io/veg0s/amane:latest` (linux/amd64 + linux/arm64) |
| 校验和 | 同 Release 的 `SHA256SUMS` |

```bash
# 打一次发布
git tag v0.33.2 && git push origin v0.33.2
```

Android 的 APK 暂未启用(需要签名材料, 见下); macOS 与文档站改为仅手动触发, 不随 tag 自动跑.

## 开发要点

完整版见 [docs/dev/plugin-api-v2.md](docs/dev/plugin-api-v2.md) 与 [docs/dev/plugins.md](docs/dev/plugins.md#集成类插件-api-v2). 摘要:

| 要点 | 结论 |
| ------ | ------ |
| 为什么不是纯插件 | 能力模型封闭、前端是编译产物(`routeTree.gen.ts` 运行期无加载点)、任务类型是封闭枚举 —— 三条都得先改宿主 |
| 路由怎么挂 | 单条网关 + 请求期查表. 不动态挂 `APIRoute`, 否则 openapi 随已装插件浮动, 生成物与 CI 基线不可复现 |
| 页面怎么承载 | 同源 iframe. `SchemaForm` 没有第二个动作槽(放不下"测试")也不支持跨字段联动; **iframe 不能加 `sandbox`**(会变 opaque origin, cookie 不发送、`Sec-Fetch-Site` 变 cross-site, 写请求 403) |
| 静态直出的根 | 插件目录, 但只放行 `ui/` 子树 + 扩展名白名单 —— 否则 `/plugin-ui/x/plugin.py` 能把源码下回来; 另外 `/plugin-ui/` 必须进 `spa.py` 的保留前缀, 不然被 SPA 兜底吃掉 |
| 插件能碰什么 | `HostServices` 三项能力, 不是 `Repository`; 种子只能写主机指定的 `staging_dir`, 提交时按目录归属核对 |
| 下载为什么不扇出 | "完成"只有下载器知道; handler 只落回执, 扫描由插件周期任务提交, 不在下载链上 |
| 生命周期 | `PluginRuntime` 随 rebuild 整体替换, 先起新再停旧(反序会留空窗); routes/jobs/backend **分别容错**, 坏 job 不该让设置页消失 |
| 加一个任务类型 | 要同步 10 处(枚举、handler 注册、结果联合、两处测试守卫、列表标题、web 三处穷举表与 i18n), 漏一处就是硬失败 |

## 验证

```bash
uv run pytest tests -q -n logical      # 5103 passed, 37 skipped
uv run pyright                          # 0 errors (8 warnings 与上游基线一致)
uv run ty check                         # passed
uv run ruff check src tests examples    # passed
cd web && pnpm check                    # oxlint + oxfmt + tsc + i18n
```

- **端到端**: 真 `qbittorrent-nox 4.6.3` + 假 Torznab(只替掉 Jackett 的 HTTP 外壳)+ 真 amane.
  实测 搜索 → 下发 → qb 接受(`save_path`、标签、`progress=1` 全部正确)→ 完成 → `REFRESH` `added=1` → 媒体入库.
- **界面**: playwright + firefox 渲染四个视图, 无 JS 报错.
- **CI**: `ci-static`(含 pyright / ty / openapi diff / 前端检查) · `ci-test` · `ci-windows` 全绿.
- **CI 覆盖本分支**: `ee` 已加入 `ci.yaml` / `cli.yaml` 的 `push.branches`, 推送到这里会跑完整 CI;
  提 PR 到 `main` 同样触发(`pull_request` 的目标分支仍是 `main` / `develop`).

## 已知限制

- **Android APK 未启用**: `android-app.yml` 需要 4 个签名 secrets(`ANDROID_KEYSTORE_BASE64` 等)且只由 `app-*` tag 触发,
  fork 里没有这些材料, 因此这一轮未纳入发布.
- 下载器只有 qbittorrent、索引器只有 Jackett 两种实现, 类型选择框是只读的.
- qb ≥ 5.2 的 API Key 路径只有单测覆盖; 端到端跑的是 4.6.3 的用户名密码登录.
- 真实 Jackett 未做端到端(用的是 Torznab XML 假服务端); Torznab 是 Jackett 对外承诺的稳定层, 风险集中在解析, 已由单测覆盖.
- 插件页与主界面视觉不统一是 iframe 方案的固有代价; 同源也意味着插件页可读宿主 DOM 与 localStorage —— 插件本来进程内可信, 但作者需自负同等责任.
- 搜索结果缓存在进程内, 10 分钟过期; 服务重启后需重新搜索再下发.

## 与上游的关系

- 基线: `v0.33.0` (`22a8a7f`). 本分支的提交都在这之后, 可 `git diff 22a8a7f..ee` 查看全部偏离.
- 全部为新增面, 不改变 v1 行为; 合并上游时冲突集中在 `plugins/{models,api,packaging}.py`、`app/runtime.py`、
  `api/{app,spa}.py`、`api/models/tasks.py`、`web` 的穷举表 —— 上游新增任务类型时前端会先编译报错, 不会静默漏配.
- 升级: `git fetch upstream && git merge upstream/main`, 然后按上面的命令全套过一遍.

## 许可证

[GPL-3.0](LICENSE) —— 与上游一致.
