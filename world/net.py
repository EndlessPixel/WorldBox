"""联机传输层：WebSocket 服务端/客户端、消息信封、地址解析与局域网广播发现。

网络线程只负责收发 JSON 并把消息投进 queue.Queue；世界状态与 Ursina 对象
只在 Game.update 主线程里访问。服务端默认监听 0.0.0.0:19630（ws 协议，
无路径前缀），局域网发现使用 UDP 广播端口 19631。
"""

import asyncio
import json
import queue
import socket
import threading
import time as py_time

import websockets.asyncio.client as ws_client
import websockets.asyncio.server as ws_server
from websockets.exceptions import ConnectionClosed

PROTOCOL_VERSION = 1
DEFAULT_PORT = 19630
LAN_DISCOVERY_PORT = 19631
LAN_BEACON_INTERVAL = 2.0
LAN_ENTRY_TTL = 6.5
MAX_MESSAGE_BYTES = 2 * 1024 * 1024
CONNECT_TIMEOUT = 4.0
DISCONNECT = '__disconnected__'


class BadAddress(ValueError):
    """地址格式不合法（含协议前缀、路径或非法端口）。"""


def parse_address(raw):
    """把用户输入的 IP 或 IP:端口 解析成 (host, port)；缺省端口为 19630。

    按 issue #1 要求：不输入 ws:// 前缀或路径，直接输入 IP 即可。
    """
    text = str(raw or '').strip()
    if not text or '://' in text or '/' in text or '\\' in text or any(c.isspace() for c in text):
        raise BadAddress('invalid address')
    if text.startswith('['):                    # 允许 [IPv6]:端口
        end = text.find(']')
        if end < 0:
            raise BadAddress('invalid ipv6')
        host = text[1:end]
        rest = text[end + 1:]
        if rest and not rest.startswith(':'):
            raise BadAddress('invalid ipv6 port')
        port_text = rest[1:] if rest else ''
    elif text.count(':') > 1:                   # 裸 IPv6 不带端口
        host, port_text = text, ''
    elif ':' in text:
        host, port_text = text.rsplit(':', 1)
    else:
        host, port_text = text, ''
    if not host or any(c in host for c in '<>"'):
        raise BadAddress('invalid host')
    if not port_text:
        return host, DEFAULT_PORT
    if not port_text.isdigit():
        raise BadAddress('invalid port')
    port = int(port_text)
    if not (1 <= port <= 65535):
        raise BadAddress('port out of range')
    return host, port


def format_address(host, port):
    """把 (host, port) 格式化成地址输入框使用的 IP:端口。"""
    return f'[{host}]:{port}' if ':' in host else f'{host}:{port}'


def make_message(msg_type, payload=None, seq=0):
    """统一消息信封：协议版本 + 发送方单调序号 + 类型 + 负载。"""
    return {'v': PROTOCOL_VERSION, 'seq': int(seq),
            't': msg_type, 'p': payload if payload is not None else {}}


def encode(msg):
    return json.dumps(msg, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def decode(raw):
    """解析并校验消息信封；非法消息返回 None。"""
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get('v') != PROTOCOL_VERSION:
        return None
    if not isinstance(data.get('t'), str) or not isinstance(data.get('p'), dict):
        return None
    if not isinstance(data.get('seq'), int):
        return None
    return data


def local_ip():
    """取本机局域网 IP（不产生实际外网连接）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(('8.8.8.8', 80))
        return sock.getsockname()[0]
    except OSError:
        return '127.0.0.1'
    finally:
        sock.close()


class MessageSeq:
    """单调序号生成器，供接收方识别重放/乱序消息。"""

    def __init__(self):
        self._value = 0
        self._lock = threading.Lock()

    def next(self):
        with self._lock:
            self._value += 1
            return self._value


class WsServer:
    """WebSocket 服务端：主线程投递消息，网络线程只做收发。"""

    def __init__(self, host='0.0.0.0', port=DEFAULT_PORT, max_players=8,
                 motd=''):
        self.host = host
        self.port = port
        self.max_players = max_players
        self.motd = motd
        self.inbound = queue.Queue()
        self.clients = {}              # client_id -> WebSocket
        self._clients_lock = threading.RLock()
        self._ids = {}
        self._next_id = 0
        self._loop = None
        self._server = None
        self._started = threading.Event()
        self._error = ''
        self._thread = None
        self._stopping = threading.Event()
        self._stop_lock = threading.Lock()

    def start(self):
        self._thread = threading.Thread(target=self._run, name='WorldBox-WsServer',
                                        daemon=True)
        self._thread.start()
        self._started.wait(timeout=5.0)
        return (True, '') if self._server is not None else (False, self._error or 'bind failed')

    async def _serve(self):
        self._server = await ws_server.serve(
            self._handler, self.host, self.port,
            max_size=MAX_MESSAGE_BYTES, ping_interval=20, ping_timeout=20)
        self._started.set()
        await self._server.wait_closed()

    def _run(self):
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._serve())
        except Exception as exc:
            self._error = str(exc)
            self._started.set()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            loop.close()

    async def _handler(self, conn):
        self._next_id += 1
        cid = f'c{self._next_id}'
        with self._clients_lock:
            self.clients[cid] = conn
            self._ids[conn] = cid
        try:
            async for raw in conn:
                msg = decode(raw)
                if msg is not None:
                    self.inbound.put((cid, msg))
        except Exception:
            pass
        finally:
            with self._clients_lock:
                self.clients.pop(cid, None)
                self._ids.pop(conn, None)
            # 断线事件只投队列，由 Game.update 在主线程消费，避免跨线程改场景
            self.inbound.put((cid, {'t': DISCONNECT, 'p': {}, 'seq': 0,
                                    'v': PROTOCOL_VERSION}))

    def _schedule(self, coro):
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            pass

    def send(self, client_id, msg):
        with self._clients_lock:
            conn = self.clients.get(client_id)
        if conn is None:
            return False
        self._schedule(conn.send(encode(msg)))
        return True

    def broadcast(self, msg, exclude=None):
        data = encode(msg)
        with self._clients_lock:
            targets = [conn for cid, conn in self.clients.items() if cid != exclude]
        for conn in targets:
            self._schedule(conn.send(data))

    def close_client(self, client_id, reason=''):
        with self._clients_lock:
            conn = self.clients.get(client_id)
        if conn is not None:
            self._schedule(conn.close(code=1000, reason=reason))
            return True
        return False

    async def _shutdown(self, reason):
        # 先发出显式关服消息并等它写进 socket，再发 close 帧，避免只关 TCP 时消息丢失
        notice = encode(make_message('server_closing', {'reason': reason}))
        with self._clients_lock:
            targets = list(self.clients.values())
        if notice:
            await asyncio.gather(*(self._safe_send(conn, notice) for conn in targets),
                                 return_exceptions=True)
        await asyncio.gather(*(self._safe_close(conn, reason) for conn in targets),
                             return_exceptions=True)
        if self._server is not None:
            self._server.close()

    @staticmethod
    async def _safe_send(conn, data):
        try:
            await conn.send(data)
        except Exception:
            pass

    @staticmethod
    async def _safe_close(conn, reason):
        try:
            await conn.close(code=1001, reason=reason or 'host_quit')
        except Exception:
            pass

    def stop(self, reason='host_quit'):
        with self._stop_lock:
            if self._stopping.is_set():
                already = True
            else:
                already = False
                self._stopping.set()
        if not already:
            loop = self._loop
            if loop is not None and not loop.is_closed():
                try:
                    future = asyncio.run_coroutine_threadsafe(
                        self._shutdown(reason), loop)
                    future.result(timeout=2.0)
                except Exception:
                    if self._server is not None:
                        self._server.close()
            if self._thread is not None and self._thread.is_alive():
                self._thread.join(timeout=3.0)
        elif self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def _stopped(self):
        return self._stopping.is_set() and (self._thread is None or not self._thread.is_alive())


class WsClient:
    """WebSocket 客户端：连接握手在后台线程完成，结果由 wait_connected 获取。"""

    def __init__(self, host, port, timeout=CONNECT_TIMEOUT):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.inbound = queue.Queue()
        self._loop = None
        self._thread = None
        self._conn = None
        self._conn_lock = threading.RLock()
        self._ready = threading.Event()
        self._error = ''
        self._closed = threading.Event()
        self._manual_stop = False
        self._close_code = None
        self._close_reason = ''

    def connect(self):
        self._thread = threading.Thread(target=self._run, name='WorldBox-WsClient',
                                        daemon=True)
        self._thread.start()
        self._ready.wait(timeout=self.timeout + 2.0)
        return (True, '') if self._conn is not None else (False, self._error or '无法连接')

    async def _open(self):
        uri = f'ws://{self.host}:{self.port}/'
        conn = await ws_client.connect(
            uri, open_timeout=self.timeout, max_size=MAX_MESSAGE_BYTES,
            ping_interval=20, ping_timeout=20, proxy=None)
        with self._conn_lock:
            self._conn = conn
        self._ready.set()

    def _run(self):
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._open())
            loop.run_until_complete(self._recv_loop())
        except Exception as exc:
            self._error = str(exc)
            self._ready.set()
        finally:
            self.inbound.put((None, {
                't': DISCONNECT,
                'p': {'reason': self._close_reason or self._error,
                      'code': self._close_code,
                      'manual': self._manual_stop},
                'seq': 0, 'v': PROTOCOL_VERSION,
            }))
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            loop.close()
            self._closed.set()

    async def _recv_loop(self):
        try:
            async for raw in self._conn:
                msg = decode(raw)
                if msg is not None:
                    self.inbound.put((None, msg))
        except ConnectionClosed as exc:
            self._close_code = exc.code
            self._close_reason = exc.reason or ''
        except Exception as exc:
            self._close_reason = str(exc)
        else:
            # 对端正常 close 帧结束 async for 时不抛异常，也要保留 close code/reason
            self._close_code = getattr(self._conn, 'close_code', None)
            self._close_reason = getattr(self._conn, 'close_reason', '') or ''

    def send(self, msg):
        with self._conn_lock:
            loop, conn = self._loop, self._conn
        if loop is None or conn is None or loop.is_closed():
            return False
        try:
            asyncio.run_coroutine_threadsafe(conn.send(encode(msg)), loop)
            return True
        except RuntimeError:
            return False

    def stop(self):
        self._manual_stop = True
        if self._closed.is_set():
            return
        loop, conn = self._loop, self._conn
        if loop is not None and conn is not None and not loop.is_closed():
            try:
                asyncio.run_coroutine_threadsafe(conn.close(code=1000), loop)
            except RuntimeError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)


class LanBeacon:
    """局域网广播：定时广播主机信息，并回应客户端的 PING。"""

    def __init__(self, get_info, port=DEFAULT_PORT, discovery_port=LAN_DISCOVERY_PORT):
        self.get_info = get_info
        self.port = port
        self.discovery_port = discovery_port
        self._sock = None
        self._thread = None
        self._stop = threading.Event()
        self._error = ''

    def start(self):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(('', self.discovery_port))
            sock.settimeout(0.4)
            self._sock = sock
        except OSError as exc:
            self._error = str(exc)
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='WorldBox-LanBeacon',
                                        daemon=True)
        self._thread.start()
        return True

    def _payload(self):
        return {'t': 'beacon', 'port': self.port, 'info': self.get_info()}

    def _run(self):
        next_send = 0.0
        while not self._stop.is_set():
            now = py_time.monotonic()
            if now >= next_send:
                next_send = now + LAN_BEACON_INTERVAL
                try:
                    self._sock.sendto(encode(self._payload()),
                                      ('255.255.255.255', self.discovery_port))
                except OSError:
                    pass
            try:
                raw, addr = self._sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                data = json.loads(raw)
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(data, dict) and data.get('t') == 'ping':
                try:
                    self._sock.sendto(encode(self._payload()), addr)
                except OSError:
                    pass

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None


class LanScanner:
    """监听局域网广播，维护最近发现的服务器列表。"""

    def __init__(self, discovery_port=LAN_DISCOVERY_PORT):
        self.discovery_port = discovery_port
        self._sock = None
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._found = {}          # (host, port) -> (info, 过期时间)

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return True
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(('', self.discovery_port))
            sock.settimeout(0.3)
            self._sock = sock
        except OSError:
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='WorldBox-LanScanner',
                                        daemon=True)
        self._thread.start()
        return True

    def ping(self):
        """主动发一次 PING，让主机立即回应（打开服务器列表时调用）。"""
        if self._sock is None:
            return
        try:
            self._sock.sendto(encode({'t': 'ping'}),
                              ('255.255.255.255', self.discovery_port))
        except OSError:
            pass

    def _run(self):
        while not self._stop.is_set():
            try:
                raw, addr = self._sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                data = json.loads(raw)
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(data, dict) or data.get('t') != 'beacon':
                continue
            info = data.get('info')
            port = data.get('port')
            if not isinstance(info, dict) or not isinstance(port, int):
                continue
            if not (1 <= port <= 65535):
                continue
            host = addr[0]
            with self._lock:
                self._found[(host, port)] = (dict(info), py_time.monotonic() + LAN_ENTRY_TTL)

    def servers(self):
        now = py_time.monotonic()
        with self._lock:
            expired = [key for key, (_info, until) in self._found.items() if until <= now]
            for key in expired:
                del self._found[key]
            out = []
            for (host, port), (info, _until) in self._found.items():
                name = str(info.get('name') or host)
                out.append({
                    'name': name,
                    'address': format_address(host, port),
                    'host': host,
                    'port': port,
                    'motd': str(info.get('motd') or ''),
                    'max_players': info.get('max_players', 0),
                    'players': info.get('players', 0),
                    'source': 'lan',
                })
        return sorted(out, key=lambda s: (s['name'], s['address']))

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
