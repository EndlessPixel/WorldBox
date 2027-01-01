"""资源包管理：扫描 config/resource_packs/ 里的资源包定义，按需补齐纹理。

- 默认世界不下载任何纹理：缺失文件由 BlockMaterials 按方块颜色生成噪声材质。
- 启动和切换资源包绝不阻塞主线程下载：本地（或安装包内置）已有的贴图直接用，
  缺失的用颜色噪声兜底，同时放后台线程池并发下载，完成后由主线程热刷新材质。
"""

import queue
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config

DEFAULT_PACK_ID = 'worldbox'
DOWNLOAD_WORKERS = 8
DOWNLOAD_TIMEOUT = 8
DOWNLOAD_RETRIES = 1

# 延迟导入顶层 cdn_download（app.py 从项目根启动，root 一定在 sys.path）
_cdn = None
_dl_lock = threading.Lock()
_dl_running = set()                # 正在后台下载的 pack_id
_dl_results = queue.Queue()        # 下载完成事件队列（仅主线程 poll_downloads 消费）


def _downloader():
    global _cdn
    if _cdn is None:
        # 打包模式下 cdn_download 已随应用分发，由打包器的导入器提供
        if not config.IS_PACKAGED and str(config.ROOT_DIR) not in sys.path:
            sys.path.insert(0, str(config.ROOT_DIR))
        import cdn_download
        _cdn = cdn_download
    return _cdn


def available_packs():
    """返回 [(pack_id, config_path), ...]；只扫描 config/resource_packs/*.json。"""
    downloader = _downloader()
    packs = []
    seen = set()
    if config.RESOURCE_PACK_DIR.is_dir():
        for path in sorted(config.RESOURCE_PACK_DIR.glob('*.json')):
            pack_id = downloader.read_pack_id(path)
            if not pack_id or pack_id in seen:
                continue
            seen.add(pack_id)
            packs.append((pack_id, path))
    return packs


def pack_exists(pack_id):
    return any(pid == pack_id for pid, _ in available_packs())


def _pack_entries(pack_id):
    for pid, path in available_packs():
        if pid == pack_id:
            try:
                _pack_id, entries = _downloader().load_pack(path)
                return entries
            except Exception:
                return []
    return []


def _bundle_texture_path(dest):
    """安装包内附带的贴图路径（仅打包模式 BUNDLE_DIR 非空时存在）。"""
    if config.BUNDLE_DIR is None:
        return None
    candidate = Path(config.BUNDLE_DIR) / dest
    return candidate if candidate.is_file() else None


def local_pack_missing(pack_id, seed_bundle=True):
    """纯本地检查缺失纹理（不联网、不打印）。

    seed_bundle=True 时先把安装包内置的贴图复制到可写数据目录，通常直接清零缺失项。
    """
    entries = _pack_entries(pack_id)
    if not entries:
        return []
    root = config.ROOT_DIR
    downloader = _downloader()
    missing = downloader.missing_entries(entries, root=root)
    if missing and seed_bundle and config.BUNDLE_DIR is not None:
        for url, dest in missing:
            bundled = _bundle_texture_path(dest)
            if bundled is None:
                continue
            target = root / dest
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bundled, target)
            except OSError:
                pass
        missing = downloader.missing_entries(entries, root=root)
    return missing


def is_downloading(pack_id=None):
    with _dl_lock:
        if pack_id is None:
            return bool(_dl_running)
        return pack_id in _dl_running


def start_background_download(pack_id, manual=False):
    """后台补齐缺失纹理；立即返回状态：'ready' / 'started' / 'running' / 'unknown'。"""
    if not pack_id or pack_id == DEFAULT_PACK_ID:
        return 'ready'
    missing = local_pack_missing(pack_id)
    if not missing:
        return 'ready'
    with _dl_lock:
        if pack_id in _dl_running:
            return 'running'
        _dl_running.add(pack_id)
    thread = threading.Thread(target=_download_worker,
                              args=(pack_id, list(missing), bool(manual)),
                              name=f'WorldBox-PackDL-{pack_id}', daemon=True)
    thread.start()
    return 'started'


def _download_worker(pack_id, missing, manual):
    downloader = _downloader()
    ok = fail = 0
    try:
        with ThreadPoolExecutor(max_workers=min(DOWNLOAD_WORKERS, len(missing))) as pool:
            flags = list(pool.map(
                lambda item: downloader.download_one(
                    item[0], item[1], config.ROOT_DIR, False,
                    DOWNLOAD_TIMEOUT, DOWNLOAD_RETRIES, False),
                missing))
        ok = sum(1 for flag in flags if flag)
        fail = sum(1 for flag in flags if not flag)
    except Exception:
        fail = len(missing) - ok
    finally:
        with _dl_lock:
            _dl_running.discard(pack_id)
        _dl_results.put({
            'pack_id': pack_id, 'ok': ok, 'fail': fail,
            'total': len(missing), 'manual': manual,
        })


def poll_downloads():
    """主线程每帧调用：取出已完成的后台下载结果（不阻塞）。"""
    out = []
    while True:
        try:
            out.append(_dl_results.get_nowait())
        except queue.Empty:
            break
    return out


def ensure_pack(pack_id, log=True):
    """同步确保某个资源包纹理齐全（仅用于脚本/手动强制下载，不要在启动路径调用）。"""
    for pid, path in available_packs():
        if pid == pack_id:
            ok, fail = _downloader().ensure_pack(path, root=config.ROOT_DIR, log=log)
            if log and fail:
                print(f'[资源包] {pack_id} 有 {fail} 个文件下载失败，缺失处用颜色噪声兜底')
            return fail == 0
    if log:
        print(f'[资源包] 没有找到 id 为 {pack_id} 的资源包定义')
    return False


def ensure_active(log=True):
    """启动入口（非阻塞）：只复制本地内置贴图，缺的放后台下载，立即返回。"""
    active = config.SETTINGS.get('resource_pack')
    if active and active != DEFAULT_PACK_ID:
        status = start_background_download(active, manual=False)
        if status == 'started' and log:
            print(f'[资源包] {active} 缺少部分纹理，已在后台并发下载，游戏正常启动')
