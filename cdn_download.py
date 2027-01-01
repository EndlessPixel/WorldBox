#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cdn-assets.json 资源下载器

读取 cdn-assets.json（url -> 相对路径 映射，可选顶层 "id" 字段标明资源包
命名空间），按从上到下的顺序下载文件；带 id 时会把形如
"assets/<旧命名空间>/..." 的目标路径重定向到 "assets/<id>/..."。

用法：
    python cdn_download.py
    python cdn_download.py -F                  # 强制覆盖
    python cdn_download.py -f my.json -r dist  # 指定文件与根目录
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CONFIG_FILE = "config/resource_packs/minecraft.json"
USER_AGENT = "Mozilla/5.0 (compatible; cdn-assets-downloader/1.0)"


# ---------- 解析配置 ----------

def parse_entry(url, dest):
    """标准化一条映射。"""
    if not isinstance(url, str) or not isinstance(dest, str):
        return None
    url, dest = url.strip(), dest.strip()
    if not url or not dest:
        return None
    return url, dest


def extract_from_list(items):
    mapping = {}
    for item in items:
        if isinstance(item, dict):
            url = item.get("url") or item.get("src") or item.get("from")
            dest = item.get("path") or item.get("dest") or item.get("to") or item.get("file")
            pair = parse_entry(url, dest)
            if pair:
                mapping[pair[0]] = pair[1]
        elif isinstance(item, str) and "->" in item:
            url, dest = item.split("->", 1)
            pair = parse_entry(url, dest)
            if pair:
                mapping[pair[0]] = pair[1]
    return mapping


def extract_from_dict(obj):
    mapping = {}
    for k, v in obj.items():
        if k == 'id':          # 资源包命名空间字段，不是下载条目
            continue
        if isinstance(v, str):
            pair = parse_entry(k, v)
            if pair:
                mapping[pair[0]] = pair[1]
        elif isinstance(v, dict):
            url = v.get("url") or v.get("src") or k
            dest = v.get("path") or v.get("dest") or v.get("to") or v.get("file")
            pair = parse_entry(url, dest)
            if pair:
                mapping[pair[0]] = pair[1]
    return mapping


def remap_namespace(dest, pack_id):
    """带 id 的资源包：把 dest 里的命名空间段（assets/<ns>/...）替换为 pack_id。"""
    if not pack_id:
        return dest
    parts = dest.split('/')
    if len(parts) >= 2 and parts[0] == 'assets':
        parts[1] = pack_id
        return '/'.join(parts)
    return dest


def load_pack(path):
    """读取资源包配置，返回 (pack_id, [(url, dest), ...])。

    顺序保持文件里从上到下的定义顺序（后加载的覆盖先加载的）。
    """
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    pack_id = None
    if isinstance(data, dict):
        raw_id = data.get("id")
        if isinstance(raw_id, str) and raw_id.strip():
            pack_id = raw_id.strip()
        # 解包一层常见包装
        for key in ("assets", "files", "entries", "items"):
            if key in data and isinstance(data[key], (dict, list)):
                data = data[key]
                break

    if isinstance(data, list):
        pairs = list(extract_from_list(data).items())
    elif isinstance(data, dict):
        pairs = list(extract_from_dict(data).items())
    else:
        raise ValueError("无法识别的 JSON 结构")

    entries = [(url, remap_namespace(dest, pack_id)) for url, dest in pairs]
    if not entries:
        raise ValueError("没有解析出任何 URL -> 路径 映射")
    return pack_id, entries


def load_mapping(path):
    """兼容旧接口：只返回 url -> dest 的有序映射。"""
    return dict(load_pack(path)[1])


def read_pack_id(path):
    """只读资源包 id；解析失败返回 None。"""
    try:
        return load_pack(path)[0]
    except Exception:
        return None


def is_valid_png(path):
    """快速本地判断：文件存在且是 PNG（只看大小与魔数，不发网络请求）。"""
    try:
        if not path.is_file() or path.stat().st_size < 64:
            return False
        with open(path, "rb") as f:
            return f.read(8) == b"\x89PNG\r\n\x1a\n"
    except OSError:
        return False


def missing_entries(entries, root=Path("."), check_magic=False):
    """本地缺失或损坏的条目；默认只 stat 不读文件头，启动扫描极快。"""
    root = Path(root)
    out = []
    for url, dest in entries:
        target = root / dest
        if check_magic:
            if not is_valid_png(target):
                out.append((url, dest))
        else:
            try:
                if not target.is_file() or target.stat().st_size < 64:
                    out.append((url, dest))
            except OSError:
                out.append((url, dest))
    return out


def ensure_pack(path, root=Path("."), force=False,
                timeout=10, retries=2, log=True, workers=8):
    """程序化接口：并发补齐资源包缺失纹理到 root（同步等待全部完成）。

    返回 (成功数, 失败数)。已存在且是 PNG 的文件跳过；游戏启动请用
    world.packs 的后台非阻塞接口，不要直接调用本函数卡住主线程。
    """
    from concurrent.futures import ThreadPoolExecutor

    pack_id, entries = load_pack(path)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    todo = [(url, dest) for url, dest in entries
            if force or not is_valid_png(root / dest)]
    if log:
        print(f"[资源包] {pack_id or '(未命名)'}: 共 {len(entries)} 项，需下载 {len(todo)} 项")
    ok = len(entries) - len(todo)
    fail = 0
    if todo:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(todo)))) as pool:
            results = list(pool.map(
                lambda item: download_one(item[0], item[1], root, force,
                                          timeout, retries, log=False),
                todo))
        ok += sum(1 for r in results if r)
        fail = sum(1 for r in results if not r)
    if log:
        print(f"[资源包] {pack_id or '(未命名)'}: 可用 {ok} 项，失败 {fail} 项")
    return ok, fail


# ---------- 下载 ----------

def fmt_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def normalize_url(url: str) -> str:
    p = urllib.parse.urlparse(url)
    return urllib.parse.urlunparse((
        p.scheme, p.netloc,
        urllib.parse.quote(p.path, safe="/%:@&=+$,~"),
        p.params, p.query, p.fragment,
    ))


def download_one(url: str, dest: str, root: Path, force: bool,
                 timeout: int, retries: int, log=True) -> bool:
    def say(msg):
        if log:
            print(msg)

    target = (root / dest).resolve()
    root_resolved = root.resolve()

    # 安全校验：不允许跳出 root
    try:
        target.relative_to(root_resolved)
    except ValueError:
        say(f"  ✗ 拒绝越界路径: {dest}")
        return False

    if target.exists() and not force:
        try:
            with open(target, "rb") as f:
                head = f.read(8)
        except OSError:
            head = b""
        if head.startswith(b"\x89PNG\r\n\x1a\n"):
            say(f"  ↷ 已存在，跳过 ({fmt_size(target.stat().st_size)})")
            return True
        say("  ! 已存在但不是 PNG，重新下载")

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.part")
    real_url = normalize_url(url)

    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(real_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                with open(tmp, "wb") as f:
                    while True:
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if log:
                            if total:
                                pct = done * 100 // total
                                sys.stdout.write(
                                    f"\r  ↓ {pct:3d}%  {fmt_size(done)}/{fmt_size(total)}"
                                )
                            else:
                                sys.stdout.write(f"\r  ↓ {fmt_size(done)}")
                            sys.stdout.flush()
            if log:
                sys.stdout.write("\r" + " " * 60 + "\r")
            # 有些域名会返回 HTML 错误页，扩展名却是 .png；校验 PNG 魔数避免写入坏纹理
            with open(tmp, "rb") as f:
                head = f.read(8)
            if not head.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("下载内容不是 PNG（可能是 HTML 错误页）")
            tmp.replace(target)
            say(f"  ✓ 完成 → {dest}  ({fmt_size(target.stat().st_size)})")
            return True
        except urllib.error.HTTPError as e:
            say(f"  ✗ HTTP {e.code}: {e.reason}  (第 {attempt}/{retries} 次)")
        except Exception as e:
            say(f"  ✗ {type(e).__name__}: {e}  (第 {attempt}/{retries} 次)")

        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        if attempt < retries:
            time.sleep(min(2 ** attempt, 10))

    say(f"  ✗ 放弃: {url}")
    return False


# ---------- 主流程 ----------

def main():
    ap = argparse.ArgumentParser(description="按 cdn-assets.json 下载 CDN 资源")
    ap.add_argument("-f", "--file", default=CONFIG_FILE, help="配置文件（默认 %(default)s）")
    ap.add_argument("-r", "--root", default=".", help="下载根目录（默认当前目录）")
    ap.add_argument("-F", "--force", action="store_true", help="已存在也强制重新下载")
    ap.add_argument("-t", "--timeout", type=int, default=30, help="单次请求超时秒数")
    ap.add_argument("--retries", type=int, default=3, help="失败重试次数")
    args = ap.parse_args()

    cfg_path = Path(args.file)
    if not cfg_path.is_file():
        print(f"✗ 找不到配置文件: {cfg_path.resolve()}")
        sys.exit(1)

    try:
        pack_id, mapping_list = load_pack(cfg_path)
        mapping = dict(mapping_list)
        if pack_id:
            print(f"资源包 id: {pack_id}（命名空间 assets/{pack_id}/）")
    except Exception as e:
        print(f"✗ 解析 {cfg_path} 失败: {e}")
        sys.exit(1)

    root = Path(args.root)
    root.mkdir(parents=True, exist_ok=True)

    print(f"共 {len(mapping)} 个资源待处理，根目录: {root.resolve()}\n")

    ok = fail = 0
    for i, (url, dest) in enumerate(mapping.items(), 1):
        print(f"[{i}/{len(mapping)}] {url}")
        if download_one(url, dest, root, args.force, args.timeout, args.retries):
            ok += 1
        else:
            fail += 1
        print()

    print(f"结束：成功 {ok}，失败 {fail}")
    sys.exit(0 if fail == 0 else 2)


if __name__ == "__main__":
    main()