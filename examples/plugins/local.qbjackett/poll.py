"""轮询 qb 的已完成任务, 按标签/分类映射触发媒体库扫描.

关键设计: **首次运行只建基线, 不触发任何扫描**. 否则插件一装上, 库里所有历史完成的种子都会
被当成"新完成", 一次性把整库扫一遍. 之后只处理 ``completion_on`` 晚于基线的条目.

状态落盘在插件自己的 ``data_dir`` 下: rebuild (改配置 / 启停 / 装插件) 会重建 job, 内存状态不能跨
重建, 而落盘状态能保证"不重复触发、也不漏掉"。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .config_model import Config, Mapping

if TYPE_CHECKING:
    from amane.plugin import HostServices

    from .qb import CompletedTorrent, QbClient

logger = logging.getLogger(__name__)

_STATE_FILE = "state.json"
#: ``seen`` 只用于去重, 留太多没有意义; 按完成时间保留最近这些条.
_MAX_SEEN = 5000


@dataclass
class PollState:
    baseline_at: int = 0
    """首次运行的时间戳; ``completion_on`` 早于它的任务一律不触发."""
    seen: dict[str, int] = field(default_factory=dict)
    """hash → completion_on. 同一种子完成后又变过状态时以新时间戳再触发一次."""
    fired: dict[str, float] = field(default_factory=dict)
    """library_id → 上次触发时间, 用于同库节流."""


def _matches(mapping: Mapping, torrent: CompletedTorrent) -> bool:
    """分类与标签都参与匹配, 大小写不敏感; 标签是逗号分隔的多个值, 命中任一即可."""
    wanted = mapping.tag.casefold()
    if not wanted:
        return False
    if torrent.category and torrent.category.casefold() == wanted:
        return True
    return any(tag.casefold() == wanted for tag in torrent.tags)


class Poller:
    """一个插件实例一个 Poller; ``tick`` 由 ``PluginJob`` 按配置间隔调用."""

    def __init__(self, *, data_dir: Path, config: Config, qb: QbClient, host: HostServices) -> None:
        self._data_dir = data_dir
        self._config = config
        self._qb = qb
        self._host = host
        self._state_path = data_dir / _STATE_FILE
        self._lock = asyncio.Lock()

    async def tick(self) -> None:
        """一轮轮询. 未配置下载器时静默返回, 便于插件先装后用."""
        if not self._config.qb.enabled:
            return
        async with self._lock:
            await self._tick_locked()

    async def _tick_locked(self) -> None:
        state = await self._load()
        torrents = await self._qb.completed()
        now = int(time.time())

        if state.baseline_at == 0:
            state.seen = {torrent.hash: torrent.completion_on for torrent in torrents}
            state.baseline_at = now
            await self._save(state)
            logger.info("qb poll baseline established: %d completed torrents, no scan triggered", len(torrents))
            return

        fresh = [
            torrent
            for torrent in torrents
            if torrent.completion_on > state.baseline_at and state.seen.get(torrent.hash) != torrent.completion_on
        ]
        mappings = [mapping for mapping in self._config.qb.mappings if mapping.tag]
        cooldown = self._config.qb.scan_cooldown_s

        for torrent in fresh:
            targets = {mapping.library_id for mapping in mappings if _matches(mapping, torrent)}
            for library_id in sorted(targets):
                last = state.fired.get(str(library_id), 0.0)
                if now - last < cooldown:
                    logger.info(
                        "qb poll: scan skipped by cooldown, library=%s torrent=%s",
                        library_id,
                        torrent.name,
                    )
                    continue
                try:
                    task_id = await self._host.submit_scan(library_id, scrape_pending=self._config.qb.scrape_after_scan)
                except Exception:
                    # 库被删 / 任务入队失败: 记日志继续, 不阻塞其它库, 也不推进 seen,
                    # 下一轮还会再试 (同一轮里该库已按 cooldown 记录, 不会风暴).
                    logger.exception("qb poll: submit scan failed, library=%s", library_id)
                    continue
                state.fired[str(library_id)] = now
                logger.info(
                    "qb poll: scan submitted, library=%s task=%s torrent=%s",
                    library_id,
                    task_id,
                    torrent.name,
                )
            state.seen[torrent.hash] = torrent.completion_on

        self._prune(state, now, cooldown)
        await self._save(state)

    @staticmethod
    def _prune(state: PollState, now: int, cooldown: float) -> None:
        if len(state.seen) > _MAX_SEEN:
            kept = sorted(state.seen.items(), key=lambda item: item[1], reverse=True)[:_MAX_SEEN]
            state.seen = dict(kept)
        horizon = now - max(cooldown * 4, 3600)
        state.fired = {key: value for key, value in state.fired.items() if value >= horizon}

    # --- 落盘 ---

    async def _load(self) -> PollState:
        raw = await asyncio.to_thread(_read_text, self._state_path)
        if not raw:
            return PollState()
        try:
            payload = json.loads(raw)
        except ValueError:
            logger.warning("qb poll: state file is corrupt, starting over")
            return PollState()
        if not isinstance(payload, dict):
            return PollState()
        seen = payload.get("seen")
        fired = payload.get("fired")
        return PollState(
            baseline_at=int(payload.get("baseline_at") or 0),
            seen={str(k): int(v) for k, v in seen.items() if isinstance(v, int | float)}
            if isinstance(seen, dict)
            else {},
            fired={str(k): float(v) for k, v in fired.items() if isinstance(v, int | float)}
            if isinstance(fired, dict)
            else {},
        )

    async def _save(self, state: PollState) -> None:
        payload = json.dumps(
            {"baseline_at": state.baseline_at, "seen": state.seen, "fired": state.fired},
            ensure_ascii=False,
        )
        await asyncio.to_thread(_write_atomic, self._state_path, payload)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except OSError:
        return ""


def _write_atomic(path: Path, text: str) -> None:
    """临时文件必须与目标同目录: 跨文件系统 ``os.replace`` 不成立."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
