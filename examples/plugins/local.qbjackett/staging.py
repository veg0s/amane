"""种子暂存与 infohash 计算.

种子文件由插件写入主机的 ``download_staging`` 目录, 再由 ``HostServices.submit_download`` 核对归属.
文件名不用标题 (标题里可能有 ``/`` 或超长字符), 只用内容哈希.
"""

from __future__ import annotations

import base64
import hashlib
import re
import uuid
from pathlib import Path

_CHUNK = 64 * 1024


def write_torrent(staging_dir: Path, payload: bytes) -> Path:
    """原子写入; 返回落盘路径. 同名先写临时文件再 ``os.replace``."""
    staging_dir.mkdir(parents=True, exist_ok=True)
    name = f"{hashlib.sha1(payload).hexdigest()[:16]}-{uuid.uuid4().hex[:8]}.torrent"
    target = staging_dir / name
    tmp = staging_dir / f".{name}.tmp"
    tmp.write_bytes(payload)
    tmp.replace(target)
    return target


def cleanup(staging_dir: Path, *, keep: int = 200) -> int:
    """保留最近 ``keep`` 个种子, 其余删掉. 返回值是删除数量."""
    if not staging_dir.is_dir():
        return 0
    files = sorted(
        (path for path in staging_dir.iterdir() if path.is_file() and path.suffix == ".torrent"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    removed = 0
    for path in files[keep:]:
        try:
            path.unlink()
            removed += 1
        except OSError:
            continue
    return removed


# --- bencode: 只为取 info 字典的字节区间算 infohash ---


def _skip(data: bytes, index: int) -> int:
    marker = data[index : index + 1]
    if marker == b"i":
        return data.index(b"e", index) + 1
    if marker == b"l":
        index += 1
        while data[index : index + 1] != b"e":
            index = _skip(data, index)
        return index + 1
    if marker == b"d":
        index += 1
        while data[index : index + 1] != b"e":
            index = _skip(data, index)  # key
            index = _skip(data, index)  # value
        return index + 1
    colon = data.index(b":", index)
    length = int(data[index:colon])
    return colon + 1 + length


def infohash(payload: bytes) -> str | None:
    """按 bencode 顶层 ``info`` 的原始字节算 sha1 (BitTorrent v1).

    解析失败返回 ``None`` 而不是抛错: 这里只是给展示与去重用的补充信息, 种子能否入库由 qb 决定.
    """
    if payload[:1] != b"d":
        return None
    try:
        index = 1
        while payload[index : index + 1] != b"e":
            key_start = index
            key_end = _skip(payload, key_start)
            colon = payload.index(b":", key_start)
            key = payload[colon + 1 : key_end]
            value_end = _skip(payload, key_end)
            if key == b"info":
                return hashlib.sha1(payload[key_end:value_end]).hexdigest()
            index = value_end
    except ValueError, IndexError:
        return None
    return None


_BTIH = re.compile(r"urn:btih:([0-9a-fA-F]{40}|[A-Za-z2-7]{32})")


def infohash_from_magnet(magnet: str) -> str | None:
    """从磁力链接里取 infohash (统一成 40 位小写十六进制).

    磁力里的 btih 可能是 40 位十六进制, 也可能是 32 位 base32. 取不到返回 ``None``:
    和 :func:`infohash` 一样只是补充信息, 不阻断下发 (qb 自己认得磁力).
    """
    match = _BTIH.search(magnet)
    if match is None:
        return None
    raw = match.group(1)
    if len(raw) == 40:
        return raw.lower()
    try:
        return base64.b32decode(raw.upper()).hex()
    except ValueError:
        return None
