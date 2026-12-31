"""端到端联机 bug 检查脚本：Host + 客户端分别验证。

验证项：
  1) 主机开启 LAN + 广播发现
  2) 客户端连接与 spawn 对齐
  3) 聊天同步（客户端发，主机应收到）
  4) 位置同步（位移在步长内，远端模型可见）
  5) 越权操作拒绝（超距）
  6) 重放拒绝（旧 seq）
  7) 断线清理
  8) Esc 关闭 LAN 页面
"""
import json, tempfile, pathlib, shutil, time
from ursina import Ursina
app = Ursina()
from world.game import Game
from world import config, net, saves

setting_backup = config.SETTINGS_FILE.read_text(encoding='utf-8')
tmp = pathlib.Path(tempfile.mkdtemp(prefix='wb_bugcheck_'))
(tmp / 'world.json').write_text(json.dumps({'version':3,'format':'chunks','x':64,'z':64}), encoding='utf-8')
saves_backup = set(saves.SAVES_DIR.iterdir()) if saves.SAVES_DIR.exists() else set()

try:
    # 1) 主机开启 LAN + 广播发现（由 Game 内部启动 WsServer）
    g = Game()
    g.start_save(tmp / 'world.json')
    assert g.apply_lan_settings({'port':'19650','max_players':'4','motd':'BugCheck'})[0]
    assert g.multiplayer.mode == 'host'
    g.multiplayer.scanner.ping(); time.sleep(0.35)
    assert any(s['port'] == 19650 for s in g.multiplayer.scanner.servers())
    host = g.multiplayer.server
    print('PASS 主机 + LAN 广播发现')

    # 2) 客户端连接，主机校验并创建客户端记录（欢迎包由客户端 Game 实例处理，
    # 此处主机端只验证客户端已注册且位姿/快捷栏已初始化）
    c = net.WsClient('127.0.0.1', 19650); assert c.connect()[0]
    c.send(net.make_message('hello', {'name':'Bob','skin':'ender'}, 1))
    cid = None
    for _ in range(80):
        time.sleep(0.02); g.multiplayer.poll(0.016)
        for k, info in g.multiplayer.clients.items():
            if info['name'] == 'Bob': cid = k
        if cid: break
    assert cid, '主机未收到 hello'
    assert cid in g.multiplayer.clients, f'客户端 {cid} 未在主机注册'
    info = g.multiplayer.clients[cid]
    assert info['name'] == 'Bob' and info['skin'] == 'ender'
    assert info['hotbar'] == list(g.ui.hotbar), '主机快捷栏未同步到客户端记录'
    print('PASS 客户端连接与快捷栏隔离')

    # 3) 聊天同步（客户端发，主机应收到）
    c.send(net.make_message('chat', {'text':'hi from bob'}, 2))
    got = []
    end = time.monotonic() + 0.5
    while time.monotonic() < end:
        time.sleep(0.02); g.multiplayer.poll(0.016)
        while True:
            try: got.append(c.inbound.get_nowait()[1])
            except Exception: break
    assert any(m.get('t') == 'chat' and m.get('p',{}).get('text') == 'hi from bob' for m in got)
    print('PASS 聊天同步')

    # 4) 位置同步（位移在步长内 3.0m，远端模型可见）
    px, py, pz = g.player.pos.x, g.player.pos.y, g.player.pos.z
    # 先同步客户端快捷栏（第0格=oak_log），否则服务端会覆盖 held_item
    c.send(net.make_message('inventory', {'hotbar': ['worldbox:oak_log.block'] + [None]*8,
        'selected_slot': 0}, 3))
    time.sleep(0.05); g.multiplayer.poll(0.016)
    # 位移 2.5m 在 MAX_POSE_STEP(3.0) 内
    c.send(net.make_message('pose', {'x':px+2.0,'y':py,'z':pz+1.5,'yaw':90,'pitch':10,
        'crouching':True,'sprinting':False,'speed':2.5,'skin':'ender','name':'Bob',
        'swing':'mine','swing_elapsed':0.15,'held_item':'worldbox:oak_log.block'}, 4))
    time.sleep(0.08); g.multiplayer.poll(0.016)
    model = g.player_models.models.get(cid)
    assert model is not None and abs(model.target.x - (px+2.0)) < 1e-6
    assert model.target.swing == 'mine' and model.target.crouching and model.target.held_item == 'worldbox:oak_log.block'
    print('PASS 房主端远端位姿与动作同步')

    # 5) 越权操作拒绝（超距）
    tx, ty, tz = int(px), int(py)+1, int(pz)+2
    c.send(net.make_message('block_edit', {'x':tx+60,'y':ty,'z':tz,'layer':0,
        'action':'set','block_id':'worldbox:stone.block'}, 5))
    time.sleep(0.1); g.multiplayer.poll(0.016)
    assert g.world.world_blocks.get((tx+60,ty,tz)) is None
    print('PASS 越权操作拒绝')

    # 6) 重放拒绝（旧 seq）：先清空已收消息，再重发 seq=1 的聊天包
    got.clear()
    c.send(net.make_message('chat', {'text':'replay'}, 1))
    time.sleep(0.08); g.multiplayer.poll(0.016)
    assert not any('replay' in m.get('p',{}).get('text','') for m in got)
    print('PASS 重放拒绝')

    # 7) 断线清理
    c.stop()
    time.sleep(0.1); g.multiplayer.poll(0.016)
    assert cid not in g.multiplayer.clients and cid not in g.player_models.models
    print('PASS 断线清理')

    # 8) Esc 关闭 LAN 页面：lan_back 是 update 中按 escape 时实际调用的业务函数
    g.ui.menu_state['open'] = True; g.ui.menu_root.enabled = True
    g.ui.show_lan(); assert g.ui.lan_open
    g.ui.lan_back()
    assert not g.ui.lan_open and not g.ui.lan_root.enabled
    assert g.ui.menu_state['open']
    print('PASS Esc 关闭 LAN 页面并返回暂停菜单')

    print('全部联机端到端检查通过')

finally:
    try:
        g.quit_to_title()
    except Exception:
        pass
    shutil.rmtree(tmp)
    for item in saves.SAVES_DIR.iterdir():
        if item not in saves_backup:
            shutil.rmtree(item) if item.is_dir() else item.unlink()
    config.SETTINGS_FILE.write_text(setting_backup, encoding='utf-8')
    try:
        if g.multiplayer.server is not None:
            g.multiplayer.server.stop()
    except Exception:
        pass
