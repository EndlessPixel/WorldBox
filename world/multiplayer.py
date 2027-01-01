"""联机会话：服务端权威校验、消息分发与状态同步。

所有世界变更（方块、聊天、背包、位置、动作、存档）都经过服务端校验后广播；
客户端只发送"请求"，不能直接构造广播或改写世界。网络消息只在 Game.update
里消费，保证 Ursina/Panda3D 对象仅在主线程访问。
"""

import collections
import math
import queue
import threading
import time as py_time

from . import blocks, config, i18n, net
from .player_model import PlayerPose, SKINS, SWING_DURATION

HOST_ID = 'host'
MAX_EDIT_PER_SEC = 12
MAX_CHAT_PER_SEC = 3
MAX_POSE_STEP = 3.0           # 单个位置包允许的最大位移（米）
POSES = (
    'x', 'y', 'z', 'yaw', 'pitch', 'crouching', 'sprinting',
    'speed', 'skin', 'name', 'swing', 'swing_elapsed', 'held_item',
)


def _number(value, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return max(low, min(high, number))


def _pose_from_dict(data):
    """把网络字典还原成 PlayerPose，逐字段钳制，拒绝非法数值。"""
    if not isinstance(data, dict):
        return None
    x = _number(data.get('x'), 0, config.WORLD_SIZE)
    y = _number(data.get('y'), config.MIN_BLOCK_Y - 12, config.MAX_BLOCK_Y + 12)
    z = _number(data.get('z'), 0, config.WORLD_SIZE)
    yaw = _number(data.get('yaw'), -360000, 360000)
    pitch = _number(data.get('pitch'), -89, 89)
    if None in (x, y, z, yaw, pitch):
        return None
    skin = data.get('skin') if data.get('skin') in SKINS else 'classic'
    name = str(data.get('name') or 'Player')[:24]
    swing = data.get('swing') if data.get('swing') in SWING_DURATION else ''
    elapsed = _number(data.get('swing_elapsed'), 0, 5.0) or 0.0
    held = data.get('held_item')
    held = held if isinstance(held, str) and held in blocks.BLOCKS else ''
    return PlayerPose(
        x=x, y=y, z=z, yaw=yaw % 360, pitch=pitch,
        crouching=bool(data.get('crouching')),
        sprinting=bool(data.get('sprinting')),
        speed=_number(data.get('speed'), 0, 30) or 0.0,
        skin=skin, name=name, swing=swing, swing_elapsed=elapsed,
        held_item=held,
    )


class Multiplayer:
    def __init__(self, game):
        self.game = game
        self.mode = 'single'       # single / host / connecting / client
        self.server = None
        self.client = None
        self.beacon = None
        self.scanner = net.LanScanner()
        self.scanner.start()
        self.client_id = None
        self.seq = net.MessageSeq()
        self.clients = {}          # cid -> {'name','skin','pose','hotbar','selected_slot','seq','edits','chats'}
        self._clients_lock = threading.RLock()
        self.lan_config = {
            'port': config.SETTINGS.get('lan_port', net.DEFAULT_PORT),
            'max_players': config.SETTINGS.get('lan_max_players', 8),
            'motd': config.SETTINGS.get('lan_motd', ''),
        }
        self._pose_timer = 0.0
        self._snapshot_timer = 0.0

    # ---------- 生命周期 ----------
    def close(self, reason='host_quit'):
        self.stop_host(reason=reason)
        self.stop_client()
        self.scanner.stop()

    def start_host(self, port=None, max_players=None, motd=None):
        """在当前单人世界开启局域网联机（ws://0.0.0.0:port）。"""
        if self.mode in ('host', 'client', 'connecting'):
            return False, i18n.t('net.already_running')
        port = int(port if port is not None else self.lan_config['port'])
        max_players = int(max_players if max_players is not None
                          else self.lan_config['max_players'])
        motd = str(motd if motd is not None else self.lan_config['motd'])[:64]
        if not (1 <= port <= 65535):
            return False, i18n.t('net.invalid_port')
        max_players = max(1, min(32, max_players))
        self.lan_config = {'port': port, 'max_players': max_players, 'motd': motd}
        config.apply_settings({'lan_port': port, 'lan_max_players': max_players,
                               'lan_motd': motd})
        self.clients.clear()
        server = net.WsServer('0.0.0.0', port, max_players=max_players,
                              motd=motd)
        ok, err = server.start()
        if not ok:
            return False, i18n.t('net.host_failed')
        self.server = server
        self.mode = 'host'
        self.beacon = net.LanBeacon(self.beacon_info, port=port)
        self.beacon.start()
        self._snapshot_timer = 0.0
        return True, ''

    def stop_host(self, reason='host_quit'):
        had = self.mode == 'host'
        if self.beacon is not None:
            self.beacon.stop()
            self.beacon = None
        if self.server is not None:
            # server.stop 会先广播 server_closing 再以 1001 关闭全部连接，客户端立即收到
            self.server.stop(reason=reason)
            self.server = None
        if had or self.mode == 'host':
            with self._clients_lock:
                cids = list(self.clients)
                self.clients.clear()
            for cid in cids:
                self.game._on_player_leave(cid)
            self.mode = 'single'

    def connect(self, address):
        """连接到 IP 或 IP:端口；失败直接返回"无法连接"。"""
        if self.mode != 'single':
            return False, i18n.t('net.already_running')
        try:
            host, port = net.parse_address(address)
        except net.BadAddress:
            return False, i18n.t('net.connect_failed')
        client = net.WsClient(host, port)
        ok, _err = client.connect()
        if not ok:
            client.stop()
            return False, i18n.t('net.connect_failed')
        self.client = client
        self.mode = 'connecting'
        self._send('hello', {
            'name': self.game.player_name,
            'skin': config.SETTINGS.get('skin', 'classic'),
        })
        return True, ''

    def stop_client(self):
        if self.client is not None:
            self.client.stop()
            self.client = None
        self.client_id = None
        if self.mode in ('connecting', 'client'):
            self.mode = 'single'

    def client_count(self):
        with self._clients_lock:
            return len(self.clients)

    def beacon_info(self):
        name = f"{self.game.player_name} 的世界"
        return {
            'name': name,
            'motd': self.lan_config['motd'] or name,
            'max_players': self.lan_config['max_players'],
            'players': 1 + self.client_count() if self.mode == 'host' else 1,
        }

    def _send(self, msg_type, payload=None, exclude=None):
        msg = net.make_message(msg_type, payload, self.seq.next())
        if self.mode == 'client' or self.mode == 'connecting':
            if self.client is not None:
                return self.client.send(msg)
        elif self.mode == 'host' and self.server is not None:
            return self.server.broadcast(msg, exclude=exclude)
        return False

    def _send_to(self, cid, msg_type, payload=None):
        if self.mode == 'host' and self.server is not None:
            return self.server.send(cid, net.make_message(msg_type, payload, self.seq.next()))
        return False

    # ---------- 客户端主动上报 ----------
    def send_pose(self, pose):
        if self.mode not in ('host', 'client'):
            return
        fields = {key: getattr(pose, key) for key in POSES}
        if self.mode == 'host':
            self._send('pose', {'id': HOST_ID, 'pose': fields})
        else:
            self._send('pose', fields)

    def send_chat(self, text):
        if self.mode not in ('host', 'client'):
            return False
        text = str(text)[:100]
        if self.mode == 'host' and text.strip():
            self.game._on_chat(self.game.player_name, text.strip())
        return self._send('chat', {'text': text})

    def send_inventory(self, hotbar, selected_slot):
        if self.mode not in ('host', 'client'):
            return False
        return self._send('inventory', {'hotbar': list(hotbar),
                                        'selected_slot': int(selected_slot)})

    def send_block_edit(self, edit):
        """客户端把操作请求发给服务端；由服务端校验后统一广播。"""
        if self.mode == 'client':
            return self._send('block_edit', edit)
        return False

    def request_snapshot(self):
        if self.mode == 'client':
            return self._send('request_snapshot', {})
        return False

    # ---------- 每帧消费网络队列 ----------
    def poll(self, dt):
        if self.mode == 'host':
            self._poll_host()
        elif self.mode in ('client', 'connecting'):
            self._poll_client()
        if self.mode in ('host', 'client') and self.game.world is not None:
            self._pose_timer += dt
            if self._pose_timer >= 0.1:
                self._pose_timer = 0.0
                self.send_pose(self.game.local_pose())
            self._snapshot_timer += dt
            if self.mode == 'host' and self._snapshot_timer >= 10.0:
                self._snapshot_timer = 0.0
                self._send('world_snapshot', self.snapshot())

    def _poll_host(self):
        server = self.server
        if server is None:
            return
        while True:
            try:
                cid, msg = server.inbound.get_nowait()
            except queue.Empty:
                break
            if msg['t'] == net.DISCONNECT:
                self._on_server_disconnect(cid)
            else:
                self._host_handle(cid, msg)

    def _poll_client(self):
        client = self.client
        if client is None:
            return
        while True:
            try:
                _from, msg = client.inbound.get_nowait()
            except queue.Empty:
                break
            if client is not self.client:
                return          # 旧连接的残留消息，丢弃
            if msg['t'] == net.DISCONNECT:
                payload = msg['p'] if isinstance(msg.get('p'), dict) else {}
                manual = bool(payload.get('manual'))
                self.stop_client()
                if not manual:
                    # 房主关服或异常掉线：立即终止客户端当前游戏会话
                    self.game._on_disconnected(str(payload.get('reason') or ''))
                return
            if msg['t'] == 'server_closing':
                self.stop_client()
                self.game._on_disconnected('host_quit')
                return
            self._client_handle(msg)

    # ---------- 服务端权威处理 ----------
    def _host_handle(self, cid, msg):
        mtype, payload = msg['t'], msg['p']
        player = self.clients.get(cid)
        if mtype != 'hello' and player is None:
            self.server.close_client(cid, 'hello required')
            return
        if mtype == 'hello':
            if player is not None:
                return
            if len(self.clients) >= self.lan_config['max_players']:
                self.server.close_client(cid, 'server full')
                return
            name = str(payload.get('name') or 'Player').strip()[:24] or 'Player'
            skin = payload.get('skin') if payload.get('skin') in SKINS else 'classic'
            spawn = self.game.spawn_point()
            pose = PlayerPose(x=spawn[0], y=spawn[1], z=spawn[2],
                              skin=skin, name=name)
            self.clients[cid] = {
                'name': name, 'skin': skin, 'pose': pose,
                'hotbar': list(self.game.ui.hotbar),
                'selected_slot': 0, 'seq': 0,
                'edits': collections.deque(), 'chats': collections.deque(),
            }
            self._send_to(cid, 'welcome', {
                'client_id': cid,
                'motd': self.lan_config['motd'],
                'max_players': self.lan_config['max_players'],
                'spawn': list(spawn),
                'world': self.snapshot(),
                'you': {'hotbar': list(self.game.ui.hotbar),
                        'selected_slot': self.game.ui.selected_slot},
            })
            self._send('player_join', {
                'id': cid, 'name': name, 'skin': skin,
                'pose': self._pose_dict(pose),
            }, exclude=cid)
            self.game._on_player_join(cid, name, skin, pose)
            return
        seq = msg['seq']
        if seq <= player['seq']:            # 拒绝重放与乱序包
            return
        player['seq'] = seq
        if mtype == 'pose':
            self._host_pose(cid, player, payload)
        elif mtype == 'block_edit':
            self._host_edit(cid, player, payload)
        elif mtype == 'inventory':
            self._host_inventory(cid, player, payload)
        elif mtype == 'chat':
            self._host_chat(cid, player, payload)
        elif mtype == 'request_snapshot':
            self._send_to(cid, 'world_snapshot', self.snapshot())

    def _pose_dict(self, pose):
        return {key: getattr(pose, key) for key in POSES}

    def _host_pose(self, cid, player, payload):
        pose = _pose_from_dict(payload)
        if pose is None:
            return
        old = player['pose']
        step = math.dist((old.x, old.y, old.z), (pose.x, pose.y, pose.z))
        if step > MAX_POSE_STEP:
            self._send_to(cid, 'pose_correct', self._pose_dict(old))
            return
        # 身份字段以 hello / inventory 为准，防止伪造名字或手持物
        pose.name = player['name']
        pose.skin = player['skin']
        held = player['hotbar'][player['selected_slot']] if player['selected_slot'] < len(player['hotbar']) else None
        pose.held_item = held or ''
        player['pose'] = pose
        # 房主端的远端玩家模型也走同一份已校验位姿，避免只广播给客户端而自己看不到移动
        self.game._on_remote_pose(cid, self._pose_dict(pose))
        self._send('pose', {'id': cid, 'pose': self._pose_dict(pose)})

    def _host_inventory(self, cid, player, payload):
        hotbar = payload.get('hotbar')
        slot = payload.get('selected_slot')
        if not isinstance(hotbar, list) or len(hotbar) != config.HOTBAR_SLOTS:
            return
        clean = [item if isinstance(item, str) and item in blocks.BLOCKS else None
                 for item in hotbar]
        try:
            slot = int(slot)
        except (TypeError, ValueError):
            return
        if not (0 <= slot < config.HOTBAR_SLOTS):
            return
        player['hotbar'] = clean
        player['selected_slot'] = slot
        player['pose'].held_item = clean[slot] or ''
        self._send('inventory', {'id': cid, 'hotbar': clean,
                                 'selected_slot': slot})

    def _host_chat(self, cid, player, payload):
        now = py_time.monotonic()
        while player['chats'] and now - player['chats'][0] > 1.0:
            player['chats'].popleft()
        if len(player['chats']) >= MAX_CHAT_PER_SEC:
            return
        text = str(payload.get('text') or '').strip()[:100]
        if not text:
            return
        player['chats'].append(now)
        self._send('chat', {'name': player['name'], 'text': text})

    def _host_edit(self, cid, player, payload):
        """校验操作合理性：距离、边界、方块合法性、放置条件与玩家碰撞。"""
        now = py_time.monotonic()
        while player['edits'] and now - player['edits'][0] > 1.0:
            player['edits'].popleft()
        if len(player['edits']) >= MAX_EDIT_PER_SEC:
            return
        if not self._validate_edit(player, payload):
            return
        player['edits'].append(now)
        edit = {
            'x': int(payload['x']), 'y': int(payload['y']), 'z': int(payload['z']),
            'layer': int(payload['layer']), 'action': payload['action'],
            'block_id': payload.get('block_id') or '',
            'states': payload.get('states') or {},
        }
        self.game._apply_block_edit(edit, from_network=True)
        self._send('block_edit', edit)

    def _validate_edit(self, player, payload):
        if not isinstance(payload, dict):
            return False
        try:
            x, y, z = int(payload['x']), int(payload['y']), int(payload['z'])
            layer = int(payload['layer'])
        except (KeyError, TypeError, ValueError):
            return False
        action = payload.get('action')
        if action not in ('set', 'remove') or layer not in (0, 1):
            return False
        if not (0 <= x < config.WORLD_SIZE and 0 <= z < config.WORLD_SIZE
                and config.MIN_BLOCK_Y <= y < config.MAX_BLOCK_Y):
            return False
        world = self.game.world
        if world is None:
            return False
        pose = player['pose']
        eyes = (pose.x, pose.y + (config.CROUCH_EYE_HEIGHT if pose.crouching
                                  else config.EYE_HEIGHT), pose.z)
        if math.dist(eyes, (x + 0.5, y + 0.5, z + 0.5)) > config.REACH_DISTANCE + 2.0:
            return False
        if action == 'set':
            block_id = payload.get('block_id')
            if not isinstance(block_id, str) or block_id not in blocks.BLOCKS:
                return False
            states = payload.get('states')
            if states is not None and not isinstance(states, dict):
                return False
            if not world.can_place(x, y, z, layer, block_id):
                return False
            if self._any_player_overlaps(x, y, z, block_id, layer):
                return False
        else:
            if layer == 0 and y == config.MIN_BLOCK_Y:
                return False          # 世界最底层的基岩不可破坏
            key = (x, y, z)
            existing = (world.world_blocks.get(key) if layer == 0
                        else world.world_uppers.get(key))
            if existing is None:
                return False
        return True

    def _any_player_overlaps(self, x, y, z, block_id, layer):
        from .blocks import SLAB_HEIGHT, is_slab
        radius = config.PLAYER_RADIUS
        if layer == 1:
            bottom, top = y + SLAB_HEIGHT, y + 1.0
        else:
            height = SLAB_HEIGHT if is_slab(block_id) else 1.0
            bottom, top = y, y + height
        bodies = []
        if self.game.player is not None:
            bodies.append((self.game.player.pos.x, self.game.player.pos.y,
                           self.game.player.pos.z, self.game.player.body_height))
        for info in self.clients.values():
            pose = info['pose']
            bodies.append((pose.x, pose.y, pose.z,
                           config.CROUCH_HEIGHT if pose.crouching else config.PLAYER_HEIGHT))
        for px, py, pz, height in bodies:
            if not (x < px + radius and x + 1 > px - radius
                    and z < pz + radius and z + 1 > pz - radius):
                continue
            if top > py + 0.05 and bottom < py + height - 0.05:
                return True
        return False

    def snapshot(self):
        """服务端权威存档快照：方块改动 + 时间 + 所有玩家快捷栏。"""
        world = self.game.world
        edits = ({f'{x},{y},{z}': value
                  for (x, y, z), value in world.world_edits.items()}
                 if world is not None else {})
        players = [{
            'id': HOST_ID, 'name': self.game.player_name,
            'skin': config.SETTINGS.get('skin', 'classic'),
            'pose': self._pose_dict(self.game.local_pose()),
            'hotbar': list(self.game.ui.hotbar),
            'selected_slot': self.game.ui.selected_slot,
        }]
        for cid, info in self.clients.items():
            players.append({
                'id': cid, 'name': info['name'], 'skin': info['skin'],
                'pose': self._pose_dict(info['pose']),
                'hotbar': list(info['hotbar']),
                'selected_slot': info['selected_slot'],
            })
        return {
            'blocks': edits,
            'day_time': self.game.day_time,
            'players': players,
        }

    def _on_server_disconnect(self, cid):
        with self._clients_lock:
            info = self.clients.pop(cid, None)
        if info is None:
            return
        self._send('player_leave', {'id': cid, 'name': info['name']})
        self.game._on_player_leave(cid)

    # ---------- 客户端处理 ----------
    def _client_handle(self, msg):
        mtype, payload = msg['t'], msg['p']
        game = self.game
        if mtype == 'welcome':
            self.mode = 'client'
            self.client_id = payload.get('client_id')
            game._on_welcome(payload)
        elif mtype == 'world_snapshot':
            game._on_world_snapshot(payload)
        elif mtype == 'block_edit':
            game._apply_block_edit(payload, from_network=True)
        elif mtype == 'pose':
            game._on_remote_pose(payload.get('id'), payload.get('pose'))
        elif mtype == 'player_join':
            game._on_player_join(payload.get('id'), payload.get('name'),
                                 payload.get('skin'), _pose_from_dict(payload.get('pose')))
        elif mtype == 'player_leave':
            game._on_player_leave(payload.get('id'))
        elif mtype == 'inventory':
            game._on_remote_inventory(payload.get('id'), payload.get('hotbar'),
                                      payload.get('selected_slot'))
        elif mtype == 'chat':
            game._on_chat(payload.get('name', ''), payload.get('text', ''))
        elif mtype == 'pose_correct':
            game._on_pose_correct(payload)
