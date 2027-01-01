"""游戏 UI：HUD、准心、快捷栏、背包、暂停菜单、设置面板与选中指示器。"""

import time as py_time

from ursina import (Button, Entity, Mesh, Text, application, camera, color,
                    destroy, mouse, window)

from . import config, i18n, keybinds, packs, saves, servers
from .blocks import BLOCK_IDS, BLOCK_NAMES, BLOCKS
from .inventory import CATEGORIES, FILTER_ALL, SORT_MODES, CategorizedInventory, category_of
from .storage import _save_number

# Ursina 的 Button.on_click 必须是可调用对象（设为 None 会抛 TypeError）；
# 用它替换按钮的真实 on_click，Ursina 在鼠标按下时只会调用这个空操作，
# 真正的行为改由 Game._dispatch_click 调用按钮的 _action 来触发（见
# _detach_ursina_button_clicks）。
_NOOP = lambda: None

if config.CJK_FONT:
    Text.default_font = config.CJK_FONT

# 菜单/设置按钮统一用较亮的颜色，默认按钮色太暗看不清
BUTTON_COLOR = color.rgba(.42, .45, .50, 1)
# 语义化配色（MC 风格低饱和底色）：选中/悬停用蓝色，主操作用绿色，危险操作用红色
BUTTON_SELECTED = color.rgba(.34, .56, .82, 1)
BUTTON_PRIMARY = color.rgba(.28, .52, .34, 1)
BUTTON_PRIMARY_SELECTED = color.rgba(.36, .68, .45, 1)
BUTTON_DANGER = color.rgba(.56, .28, .28, 1)
BUTTON_DANGER_SELECTED = color.rgba(.74, .38, .38, 1)
BUTTON_STYLES = {
    'normal': (BUTTON_COLOR, BUTTON_SELECTED),
    'primary': (BUTTON_PRIMARY, BUTTON_PRIMARY_SELECTED),
    'danger': (BUTTON_DANGER, BUTTON_DANGER_SELECTED),
}
# 全屏遮罩 / 居中卡片 / 分组标题 / 提示文字 / 列表行底色
OVERLAY_COLOR = color.rgba(0, 0, 0, .82)
CARD_COLOR = color.rgba(.09, .11, .15, .92)
SECTION_COLOR = color.rgba(.62, .78, .96, 1)
HINT_COLOR = color.rgba(.68, .71, .76, 1)
ROW_COLOR = color.rgba(1, 1, 1, .05)
ROW_STRIPE = color.rgba(1, 1, 1, .025)
ROW_SELECTED = color.rgba(.34, .56, .82, .34)
# 半透明遮罩在 z=-10，页面文字/按钮必须更靠前（UI 相机朝 +Z，z 越小越靠前）
UI_FRONT_Z = -20
# 存档列表最多显示几行
SAVES_MAX_ROWS = 8
LAN_MAX_ROWS = 4
# 聊天框布局（UI 坐标：x∈±0.8, y∈±0.5）
CHAT_X = -.78            # 左侧起点
CHAT_WIDTH = 1.2         # 蒙版宽度
CHAT_INPUT_Y = .415      # 聊天输入行中心距屏幕底部的偏移
INPUT_HEIGHT = .052      # 输入框高度
INPUT_FONT_SCALE = .85   # 输入框文字大小
CHAT_LINE_STEP = .042    # 每条消息的行距
CHAT_MAX_LINES = 8       # 最多保留几条
CHAT_LIFE = 10.0         # 消息存活秒数（最后 1.5 秒淡出）
CHAT_MAX_INPUT = 100     # 输入长度上限
# 背包布局：左侧分类栏 + 右侧 9×3 分类物品网格 + 下方快捷栏
INVENTORY_TOP_Y = .245      # 主背包第一行中心 y
INVENTORY_HOTBAR_Y = -.125  # 背包内快捷栏中心 y
INV_MAIN_CX = .33           # 主网格/快捷栏中心 x
INV_SIDEBAR_CX = -.52       # 左侧分类栏中心 x


class TextInput:
    """单行文本输入框：聊天、创建玩家、新存档名共用。

    字符来自 PhysicalKeys 物理轮询（不依赖 Ursina 事件层），
    回车提交、Esc 取消，光标每 0.5 秒闪烁。
    """

    def __init__(self):
        self.root = Entity(parent=camera.ui, enabled=False)
        # 背景与文字都以中心/左中部对齐，文字才能真正垂直居中于框内。
        # z 比各页面遮罩（UI_FRONT_Z）更靠前，创建玩家/改名页里不会被盖住。
        self.bg = Entity(parent=self.root, model='quad',
                         color=color.rgba(0, 0, 0, .55),
                         scale=(CHAT_WIDTH, INPUT_HEIGHT), origin=(0, 0),
                         x=0, y=0, z=UI_FRONT_Z + 1)
        self.label = Text(parent=self.root, text='', origin=(-.5, 0),
                          x=0, y=0, scale=INPUT_FONT_SCALE, z=UI_FRONT_Z)
        self.text = ''
        self.prompt = ''
        self.max_len = CHAT_MAX_INPUT
        self.on_submit = None
        self.on_cancel = None
        self.cursor_on = True
        self.cursor_timer = 0.0

    @property
    def is_open(self):
        return self.root.enabled

    def open(self, prompt='', on_submit=None, position=None, width=None,
             max_len=CHAT_MAX_INPUT, text='', on_cancel=None):
        """打开输入框；position=(x, y) 是输入框中心的 UI 坐标。"""
        self.prompt = prompt
        self.on_submit = on_submit
        self.on_cancel = on_cancel
        self.text = text[:max_len]
        self.max_len = max_len
        if position is not None:
            self.bg.x, self.bg.y = position
        if width is not None:
            self.bg.scale_x = width
        # 文字贴左边缘内缩一点，垂直方向与背景中心对齐
        self.label.x = self.bg.x - self.bg.scale_x / 2 + .012
        self.label.y = self.bg.y
        self.cursor_on = True
        self.cursor_timer = 0.0
        self.root.enabled = True
        self._refresh()

    def close(self):
        self.root.enabled = False
        self.on_submit = None
        self.on_cancel = None

    def type(self, chars):
        """输入字符（有长度上限）。"""
        if not self.is_open or not chars:
            return
        self.text = (self.text + chars)[:self.max_len]
        self.cursor_on = True
        self.cursor_timer = 0.0
        self._refresh()

    def backspace(self):
        if self.is_open and self.text:
            self.text = self.text[:-1]
            self._refresh()

    def submit(self):
        """回车：回调并关闭；没有回调时仅关闭。"""
        callback, text = self.on_submit, self.text.strip()
        self.close()
        if callback:
            callback(text)

    def cancel(self):
        """Esc：取消回调并关闭。"""
        callback = self.on_cancel
        self.close()
        if callback:
            callback()

    def update(self, dt):
        """光标闪烁。"""
        if not self.is_open:
            return
        self.cursor_timer += dt
        if self.cursor_timer >= .5:
            self.cursor_timer = 0.0
            self.cursor_on = not self.cursor_on
            self._refresh()

    def _refresh(self):
        self.label.text = f'{self.prompt}{self.text}' + (
            '|' if self.cursor_on else ' ')

# 设置页两列分类：每列一个分组标题 + 若干项
SETTING_COLUMNS = (
    ('settings.group.gameplay',
     ('auto_jump', 'auto_jump_height', 'view_distance', 'fov', 'view_bob',
      'brightness')),
    ('settings.group.system',
     ('language', 'resource_pack', 'skin', 'max_fps', 'vsync')),
)
# 扁平顺序（列优先），供键盘上下导航与旧接口使用
SETTING_KEYS = tuple(key for _group, keys in SETTING_COLUMNS for key in keys)
# 按键绑定页两列分组
KEYBIND_COLUMNS = (
    ('keybinds.group.movement',
     ('forward', 'back', 'left', 'right', 'jump', 'crouch', 'sprint', 'zoom')),
    ('keybinds.group.interface',
     ('inventory', 'menu', 'save', 'map', 'drop', 'camera')),
)
# key -> (最小值, 最大值, 步进, 小数位)
SETTING_SPECS = {
    'auto_jump_height': (0.5, 2.0, 0.1, 1),
    'view_distance': (16, 256, 8, 0),
    'fov': (20, 120, 5, 0),
    'view_bob': (0.0, 0.2, 0.01, 2),
    'brightness': (0.3, 2.0, 0.1, 1),
}


class GameUI:
    def __init__(self, save_data=None, materials=None, on_save=None, on_quit=None):
        self.on_save = on_save
        self.on_quit = on_quit
        self.on_play_save = lambda path: None      # 由 Game 设置：进入存档
        self.on_player_created = lambda: None      # 由 Game 设置：玩家创建完成
        self.on_quit_to_title = lambda: None       # 由 Game 设置：退出到主页面
        self.on_join_address = lambda address: None  # 由 Game 设置：连接服务器
        self.on_apply_lan = lambda cfg: (False, '')  # 由 Game 设置：开启/关闭局域网联机
        self.on_disconnect = lambda: None          # 由 Game 设置：断开联机
        self.notice_callback = None   # 由 Game 设置：显示一次性提示
        self.materials = materials
        self.inventory_open = False
        self.held_item = None
        self.held_from = None      # 手上物品来自哪个快捷栏格（兼容保留）
        self.held_origin = None    # 手上物品的模型位置 loc，关闭背包时优先放回
        self.menu_state = {'open': False, 'index': 0}
        self._last_hover_point = None
        self.settings_open = False
        self.settings_index = 0
        self.packs_open = False
        self.packs_index = 0
        self.keys_open = False
        self.keys_index = 0
        self.rebind_action = None
        self.rename_open = False
        self.debug_open = False
        self.lan_open = False
        self.lan_hosting = False
        self.lan_keys = ('port', 'max_players', 'motd')
        self.lan_values = {'port': '19630', 'max_players': '8', 'motd': ''}
        self.on_rename_player = lambda name: None

        # 分类背包模型：存储桶按物品类型分桶管理，hotbar 与模型共用同一列表
        self.inv_model = CategorizedInventory()
        self.hotbar = self.inv_model.hotbar
        self.inventory = self.inv_model.stored_ids()
        self.inv_filter_cat = FILTER_ALL
        self.inv_sort = 'default'
        self.inv_query_text = ''
        self.inv_mode = 'storage'   # storage=库存管理 / library=从物品库添加
        self.inv_status = ''
        self.inv_page = 0
        self.inv_page_records = []
        self.inv_filtered_count = 0
        self.selected_slot = 0
        self.load_hotbar(save_data)

        self._build_hud()
        self._build_crosshair()
        self._build_chat()
        self._build_hotbar()
        self._build_inventory()
        self._build_tooltip()
        self._build_loading()
        self._build_menu()
        self._build_settings()
        self._build_packs()
        self._build_keybinds()
        self._build_title()
        self._build_saves()
        self._build_servers()
        self._build_server_add()
        self._build_lan()
        self._build_new_save()
        self._build_player()
        self.selector = Entity(model='wireframe_cube', color=color.white,
                               scale=1.004, enabled=False)

        # 主页面 / 存档列表状态
        self.title_index = 0
        self.saves_index = 0
        self.save_entries = []          # saves.list_saves() 的结果
        self.settings_from_title = False
        self.screen = 'title'           # 当前页面：title/saves/servers/server_add/new_save/player
        # 服务器列表状态
        self.server_index = 0
        self.server_entries = []        # servers.list_servers() 的结果
        self.server_add_name = ''       # 添加/编辑向导第一步暂存的名称
        self.server_form_mode = 'add'   # add / edit / direct
        self.server_edit_name = ''      # 编辑时的原服务器名
        self.server_edit_addr = ''

        self.refresh_hotbar()
        self.refresh_inventory()
        self.refresh_settings()
        self.refresh_packs()
        self.refresh_keybinds()

        # 把所有按钮的真实动作从 on_click 摘到 _action 并清空 on_click。
        # 本项目 UI 点击统一由 Game._dispatch_click 用自定义命中判定处理，
        # 不依赖 Ursina 事件层；但 Ursina 的 Mouse 仍会在 'left mouse down' 时对
        # 悬停按钮再触发一次 on_click（mouse.py），不摘离就会每个按钮被重复执行
        # 一次——对"删除"这类不可逆操作会点一次删两个。保留碰撞体以维持悬停高亮。
        self._detach_ursina_button_clicks()

    # ---------- 构建 ----------
    @staticmethod
    def _bring_to_front(root):
        """把页面里的文字/按钮（除第一块背景遮罩）放到遮罩前面。

        只提升默认 z=0 的子节点，保留显式 z 的层级（如列表行底色在
        文字下方、表单卡片在遮罩上方），避免同层 z-fighting。
        """
        for child in list(root.children)[1:]:
            if child.z == 0:
                child.z = UI_FRONT_Z

    @staticmethod
    def _add_backdrop(root, alpha=.82):
        """全屏半透明遮罩；必须是页面的第一个子节点。"""
        return Entity(parent=root, model='quad',
                      color=color.rgba(0, 0, 0, alpha),
                      scale=(3, 2), z=-10)

    @staticmethod
    def _add_card(root, width, height, y=0.0):
        """居中卡片底板：放在遮罩与内容之间，给表单/页面增加层次。"""
        return Entity(parent=root, model='quad', color=CARD_COLOR,
                      scale=(width, height), y=y, z=-15)

    @staticmethod
    def _style_button(button, style='normal'):
        """给按钮设置语义样式，并记录以便选中/悬停时切换底色。"""
        button._style = style if style in BUTTON_STYLES else 'normal'
        button.color = BUTTON_STYLES[button._style][0]
        return button

    @staticmethod
    def _select_button(button, selected):
        palette = BUTTON_STYLES.get(getattr(button, '_style', 'normal'),
                                    BUTTON_STYLES['normal'])
        button.color = palette[1 if selected else 0]

    def _make_button(self, parent, text, x, y, width=.32, height=.06,
                     action=None, style='normal'):
        button = Button(parent=parent, text=text, scale=(width, height),
                        position=(x, y), color=BUTTON_COLOR,
                        on_click=action if action is not None else _NOOP)
        return self._style_button(button, style)

    @staticmethod
    def _add_section_header(root, text='', x=0.0, y=0.0, origin=(0, 0)):
        return Text(parent=root, text=text, origin=origin, x=x, y=y,
                    scale=.58, color=SECTION_COLOR)

    def _detach_ursina_button_clicks(self):
        """把所有 Button 的真实动作挪到 _action 并清空 on_click。

        Ursina 的 Mouse 在 'left mouse down' 时会对"悬停的按钮"再触发一次
        on_click（见 ursina/mouse.py），若不摘离，每个按钮会被 Ursina 和我们
        的 Game._dispatch_click 各执行一次，对不可逆操作（如删除）就是点一次
        删两个。命中判定仍由 _dispatch_click 用 _hit_button（基于 scale）负责，
        这里只断开 Ursina 的触发；碰撞体保留以维持悬停高亮。
        """
        def walk(node):
            for child in node.children:
                if isinstance(child, Button) and child.on_click:
                    child._action = child.on_click
                    child.on_click = _NOOP
                walk(child)
        walk(camera.ui)

    def _build_hud(self):
        # 常驻提示：只在有 notice 时显示，居中偏下，不再堆一长串调试信息
        self.hud = Text(text='', position=(0, -.22), origin=(0, 0),
                        scale=.8, background=True, z=UI_FRONT_Z, enabled=False)
        # F3 调试面板：左上角，x 由 Game 按窗口宽高比动态校正，
        # 避免小窗口时左半截文字被裁到屏幕外。
        self.debug_root = Entity(parent=camera.ui, enabled=False)
        Entity(parent=self.debug_root, model='quad',
               color=color.rgba(0, 0, 0, .62),
               scale=(.66, .36), origin=(-.5, .5), z=UI_FRONT_Z + 1)
        self.debug_text = Text(parent=self.debug_root, text='',
                               origin=(-.5, .5), x=.014, y=-.014,
                               scale=.62, z=UI_FRONT_Z)

    def toggle_debug(self):
        self.debug_open = not self.debug_open
        self.debug_root.enabled = self.debug_open
        return self.debug_open

    def _build_crosshair(self):
        self.crosshair = Entity(parent=camera.ui)
        Entity(parent=self.crosshair, model='quad', color=color.rgba(0, 0, 0, .6),
               scale=(.010, .030), z=-1)
        Entity(parent=self.crosshair, model='quad', color=color.white,
               scale=(.003, .024), z=-1.01)
        Entity(parent=self.crosshair, model='quad', color=color.white,
               scale=(.024, .003), z=-1.01)

    # ---------- 聊天 ----------
    def _build_chat(self):
        """聊天框：左下角消息记录（半透明黑底）+ 复用 TextInput 输入行。"""
        self.player_name = 'Player'
        self.on_chat_submit = None       # 由 Game 设置：联机时走服务端广播
        self.chat_messages = []          # [(root, text, 创建时间)]
        self.chat_root = Entity(parent=camera.ui)
        self.text_input = TextInput()

    def add_chat_message(self, text):
        """在左下角添加一条聊天消息（自动堆叠、超时淡出）。"""
        if not text:
            return
        root = Entity(parent=self.chat_root)
        Entity(parent=root, model='quad', color=color.rgba(0, 0, 0, .5),
               scale=(CHAT_WIDTH, .038), origin=(-.5, .5),
               x=CHAT_X, y=0, z=-1)
        label = Text(parent=root, text=text, origin=(-.5, .5),
                     x=CHAT_X + .008, y=-.008, scale=.52, z=-2)
        self.chat_messages.append((root, label, py_time.perf_counter()))
        while len(self.chat_messages) > CHAT_MAX_LINES:
            old_root, _old_label, _ = self.chat_messages.pop(0)
            destroy(old_root)
        self._restack_chat()

    def _restack_chat(self):
        """把消息从输入行上方依次往上排。"""
        for i, (root, label, _born) in enumerate(self.chat_messages):
            root.y = -.33 + (len(self.chat_messages) - 1 - i) * CHAT_LINE_STEP
            label.y = -.008

    def update_chat(self, dt):
        """输入框光标闪烁 + 消息超时淡出移除。"""
        self.text_input.update(dt)
        if not self.chat_messages:
            return
        now = py_time.perf_counter()
        expired = False
        for message in list(self.chat_messages):
            age = now - message[2]
            if age > CHAT_LIFE:
                destroy(message[0])
                self.chat_messages.remove(message)
                expired = True
            elif age > CHAT_LIFE - 1.5:
                # 最后 1.5 秒淡出
                fade = max(0.0, (CHAT_LIFE - age) / 1.5)
                message[1].color = color.rgba(1, 1, 1, fade)
                message[0].children[0].color = color.rgba(0, 0, 0, .5 * fade)
        if expired:
            self._restack_chat()

    def open_chat(self):
        self.text_input.open(
            prompt='> ', on_submit=self.submit_chat,
            position=(CHAT_X + CHAT_WIDTH / 2, -CHAT_INPUT_Y),
            width=CHAT_WIDTH, max_len=CHAT_MAX_INPUT)

    def submit_chat(self, text=''):
        """发送消息（TextInput 的回调）。

        注意：Ursina 的 Text 把以 < 开头的字符串当富文本标签，
        所以前缀用方括号，不能用 <名字>。
        """
        text = (text if text is not None else self.text_input.text).strip()
        if not text:
            return
        if self.on_chat_submit:
            self.on_chat_submit(text)
        else:
            self.add_chat_message(f'[{self.player_name}] {text}')

    def _build_hotbar(self):
        self.hotbar_root = Entity(parent=camera.ui)
        self.hotbar_ui = []
        step = config.SLOT_SIZE + config.SLOT_GAP
        for i in range(config.HOTBAR_SLOTS):
            x = (i - (config.HOTBAR_SLOTS - 1) / 2) * step
            bg = Entity(parent=self.hotbar_root, model='quad', color=color.black66,
                        scale=(config.SLOT_SIZE, config.SLOT_SIZE), x=x, y=-.44, z=-1)
            icon = self._make_slot_icon(bg)
            Text(parent=bg, text=str(i + 1), origin=(-.5, -.5),
                 position=(-.44, -.44), scale=.45, z=-.2)
            self.hotbar_ui.append((bg, icon))

    def _build_inventory(self):
        self.inventory_root = Entity(parent=camera.ui, enabled=False)
        Entity(parent=self.inventory_root, model='quad',
               color=color.rgba(0, 0, 0, .78), scale=(3, 2), z=-10)
        self.inventory_title = Text(parent=self.inventory_root,
                                    text=i18n.t('inventory.title'),
                                    origin=(0, 0), y=.44, scale=1.3,
                                    z=UI_FRONT_Z)

        # 左侧分类栏：按钮文本带该分类已用/容量，选中分类蓝色高亮
        self.inv_sidebar_title = Text(
            parent=self.inventory_root, text=i18n.t('inventory.categories'),
            origin=(0, 0), x=INV_SIDEBAR_CX, y=.392, scale=.60,
            color=SECTION_COLOR, z=UI_FRONT_Z)
        self.inv_cat_buttons = []
        tab_keys = (FILTER_ALL,) + CATEGORIES
        for i, key in enumerate(tab_keys):
            btn = self._make_button(
                self.inventory_root, '', INV_SIDEBAR_CX, .33 - i * .072,
                width=.50, height=.048)
            self.inv_cat_buttons.append((key, btn))
        self.inv_sidebar_hint = Text(
            parent=self.inventory_root, text=i18n.t('inventory.sidebar_hint'),
            origin=(0, 0), x=INV_SIDEBAR_CX, y=-.232, scale=.50,
            color=HINT_COLOR, z=UI_FRONT_Z)
        self.inv_total_text = Text(
            parent=self.inventory_root, text='',
            origin=(0, 0), x=INV_SIDEBAR_CX, y=-.282, scale=.52,
            color=color.azure, z=UI_FRONT_Z)

        # 顶部工具栏：搜索 / 排序 / 物品库添加模式 / 重置筛选
        self.inv_search_button = self._make_button(
            self.inventory_root, '', INV_MAIN_CX - .288, .345, width=.168, height=.042)
        self.inv_sort_button = self._make_button(
            self.inventory_root, '', INV_MAIN_CX - .096, .345, width=.168, height=.042)
        self.inv_mode_button = self._make_button(
            self.inventory_root, '', INV_MAIN_CX + .096, .345, width=.168, height=.042,
            style='primary')
        self.inv_reset_button = self._make_button(
            self.inventory_root, '', INV_MAIN_CX + .288, .345, width=.168, height=.042)

        # 主物品网格（9×3 分页，内容随分类筛选/排序/搜索变化）
        step = config.SLOT_SIZE + config.SLOT_GAP
        self.inventory_ui = []
        for row in range(config.INVENTORY_ROWS):
            for col in range(config.INVENTORY_COLS):
                x = INV_MAIN_CX + (col - (config.INVENTORY_COLS - 1) / 2) * step
                y = INVENTORY_TOP_Y - row * step
                bg = Entity(parent=self.inventory_root, model='quad',
                            color=color.black90,
                            scale=(config.SLOT_SIZE, config.SLOT_SIZE),
                            x=x, y=y, z=UI_FRONT_Z)
                self.inventory_ui.append((bg, self._make_slot_icon(bg)))

        self.inv_summary_text = Text(parent=self.inventory_root, text='',
                                     origin=(0, 0), x=INV_MAIN_CX, y=-.012,
                                     scale=.58, color=SECTION_COLOR, z=UI_FRONT_Z)
        self.inv_hotbar_label = Text(
            parent=self.inventory_root, text='',
            origin=(0, 0), x=INV_MAIN_CX, y=-.06, scale=.52,
            color=HINT_COLOR, z=UI_FRONT_Z)

        # 面板内快捷栏（9 格，与游戏 hotbar 共用同一份数据）
        self.inventory_hotbar_ui = []
        for i in range(config.HOTBAR_SLOTS):
            x = INV_MAIN_CX + (i - (config.HOTBAR_SLOTS - 1) / 2) * step
            bg = Entity(parent=self.inventory_root, model='quad',
                        color=color.black66,
                        scale=(config.SLOT_SIZE, config.SLOT_SIZE),
                        x=x, y=INVENTORY_HOTBAR_Y, z=UI_FRONT_Z)
            self.inventory_hotbar_ui.append((bg, self._make_slot_icon(bg)))

        self.inv_status_text = Text(parent=self.inventory_root, text='',
                                    origin=(0, 0), x=INV_MAIN_CX, y=-.205,
                                    scale=.52, color=color.azure, z=UI_FRONT_Z)
        self.inventory_hint = Text(parent=self.inventory_root,
                                   text=i18n.t('inventory.hint'),
                                   origin=(0, 0), x=INV_MAIN_CX, y=-.25,
                                   scale=.46, color=HINT_COLOR, z=UI_FRONT_Z)
        self.inv_page_text = Text(parent=self.inventory_root, text='',
                                  origin=(0, 0), x=INV_MAIN_CX, y=-.315,
                                  scale=.5, color=color.white, z=UI_FRONT_Z)
        # 翻页按钮不挂 Ursina on_click：由 inventory_click 直接调用翻页方法，
        # 每次点击只翻一页（避免与鼠标按下重复触发相互抵消）。
        self.inv_prev_button = Button(
            parent=self.inventory_root, text=i18n.t('inventory.prev'),
            scale=(.24, .048), color=BUTTON_COLOR, x=INV_MAIN_CX - .30,
            y=-.315, z=UI_FRONT_Z)
        self.inv_next_button = Button(
            parent=self.inventory_root, text=i18n.t('inventory.next'),
            scale=(.24, .048), color=BUTTON_COLOR, x=INV_MAIN_CX + .30,
            y=-.315, z=UI_FRONT_Z)
        self._style_button(self.inv_prev_button)
        self._style_button(self.inv_next_button)
        self.inventory_close_button = self._make_button(
            self.inventory_root, i18n.t('inventory.close'), INV_MAIN_CX, -.41,
            width=.30, height=.05, action=self.close_inventory, style='primary')

        self.held_icon = self._make_cursor_icon()
        self._bring_to_front(self.inventory_root)

    # ---------- 加载页 ----------
    def _build_loading(self):
        """加载页面：标题、阶段说明、进度条与百分比，风格沿用菜单卡片/主色。"""
        self.loading_root = Entity(parent=camera.ui, enabled=False)
        # 接近实底的深底遮罩，挡住后面尚未就绪的世界与手/菜单
        Entity(parent=self.loading_root, model='quad',
               color=color.rgba(.03, .045, .065, .97), scale=(4, 3), z=-10)
        self.loading_card = Entity(parent=self.loading_root, model='quad',
                                   color=CARD_COLOR, scale=(1.2, .44),
                                   y=.03, z=-15)
        self.loading_title = Text(parent=self.loading_root,
                                  text=i18n.t('loading.title'),
                                  origin=(0, 0), y=.165, scale=2.3,
                                  color=color.white, z=UI_FRONT_Z)
        self.loading_stage_text = Text(
            parent=self.loading_root, text=i18n.t('loading.stage.prepare'),
            origin=(0, 0), y=.072, scale=.62, color=SECTION_COLOR, z=UI_FRONT_Z)
        # 进度条：外框 / 轨道 / 填充层（z 越小越靠前，填充在轨道之上）
        self.loading_bar_border = Entity(
            parent=self.loading_root, model='quad',
            color=color.rgba(.52, .64, .82, .38), scale=(1, .064), y=.004, z=-16)
        self.loading_bar_track = Entity(
            parent=self.loading_root, model='quad',
            color=color.rgba(.13, .17, .23, 1), scale=(1, .052), y=.004, z=-17)
        self.loading_bar_fill = Entity(
            parent=self.loading_root, model='quad',
            color=color.rgba(.38, .72, .48, 1), scale=(.001, .042), y=.004, z=-18)
        self.loading_percent_text = Text(parent=self.loading_root, text='0%',
                                         origin=(0, 0), y=-.085, scale=.8,
                                         color=color.white, z=UI_FRONT_Z)
        self.loading_hint = Text(
            parent=self.loading_root, text=i18n.t('loading.hint'),
            origin=(0, 0), y=-.265, scale=.48,
            color=color.rgba(.76, .80, .87, 1), z=UI_FRONT_Z)
        self._editor_ui_prev = None
        self.loading_progress = 0.0
        self.layout_loading()

    def show_loading(self, title=None):
        """打开加载页（收起其它页面与游戏内 HUD，鼠标保持解锁）。"""
        self._hide_screens()
        self._enter_menu_ui()
        self.loading_hint.text = i18n.t('loading.hint')
        # 加载页临时隐藏 Ursina 右上角开发角标，窄屏也不会被裁切；离开页面时恢复
        editor_ui = getattr(window, 'editor_ui', None)
        if editor_ui is not None and self._editor_ui_prev is None:
            self._editor_ui_prev = bool(editor_ui.enabled)
            editor_ui.enabled = False
        self.loading_root.enabled = True
        self.loading_progress = 0.0
        self.loading_title.text = title or i18n.t('loading.title')
        self.set_loading_progress(0.0, i18n.t('loading.stage.prepare'))
        self.layout_loading()
        mouse.locked = False

    def set_loading_progress(self, value, stage_text=None):
        """更新加载进度（0..1）与当前阶段文案；进度条长度实时随之变化。"""
        self.loading_progress = max(0.0, min(1.0, float(value)))
        if stage_text is not None:
            self.loading_stage_text.text = stage_text
        self.layout_loading()
        self.loading_percent_text.text = f'{int(round(self.loading_progress * 100))}%'

    def layout_loading(self):
        """按当前屏幕宽高比/宽度重算卡片、标题字号与进度条几何（适配窄屏/宽屏）。"""
        if not hasattr(self, 'loading_card'):
            return
        half_w = max(.25, float(window.aspect_ratio) / 2)
        bar_w = min(1.12, max(.36, half_w * 1.22), half_w * 1.62)
        bar_w = max(.20, bar_w)
        card_w = min(half_w * 1.84, bar_w + .30)
        self.loading_card.scale = (card_w, .44)
        self.loading_card.y = .03
        self.loading_bar_border.scale = (bar_w + .012, .064)
        self.loading_bar_track.scale = (bar_w, .052)
        fill_w = bar_w * self.loading_progress
        self.loading_bar_fill.enabled = self.loading_progress > .0005
        self.loading_bar_fill.scale_x = max(.0004, fill_w)
        self.loading_bar_fill.x = -bar_w / 2 + fill_w / 2

        title_units = sum(2.0 if ord(c) > 127 else 1.0
                          for c in str(self.loading_title.text or ''))
        max_title_w = card_w * .86
        title_scale = min(2.3, max(.8, max_title_w / max(1.0, title_units * .022)))
        self.loading_title.scale = title_scale

        hint_units = sum(2.0 if ord(c) > 127 else 1.0
                         for c in str(self.loading_hint.text or ''))
        hint_max_w = min(half_w * 1.72, max(1.0, card_w * 1.25))
        hint_scale = min(.48, max(.28, hint_max_w / max(1.0, hint_units * .013)))
        self.loading_hint.scale = hint_scale

    def _build_tooltip(self):
        """悬停物品信息提示：深色底板按文字真实包围盒自动包裹。"""
        self.tooltip_width = .46
        self.tooltip_height = .115
        # 必须比背包控件（UI_FRONT_Z）更靠前，否则会被挡住
        self.tooltip_root = Entity(parent=camera.ui, enabled=False, z=-30)
        self.tooltip_bg = Entity(parent=self.tooltip_root, model='quad',
                                 color=color.rgba(.05, .06, .08, .95),
                                 scale=(self.tooltip_width, self.tooltip_height),
                                 z=.02)
        self.tooltip_text = Text(parent=self.tooltip_root, text='',
                                 origin=(-.5, .5), scale=.60,
                                 color=color.white, z=-.01)

    def _build_menu(self):
        """暂停菜单：MC 风格两列分组布局。

        左列「游戏」：继续 / 保存 / 局域网联机 / 断开服务器（仅客户端）
        右列「选项」：设置 / 资源包 / 按键绑定
        底部「退出」：保存并退出 / 保存并退出到主菜单
        """
        self.menu_root = Entity(parent=camera.ui, enabled=False)
        self._add_backdrop(self.menu_root, .78)
        self.menu_title = Text(parent=self.menu_root, text=i18n.t('menu.paused'),
                               origin=(0, 0), y=.40, scale=1.7)
        Entity(parent=self.menu_root, model='quad',
               color=color.rgba(1, 1, 1, .16), scale=(.98, .004),
               y=.345, z=UI_FRONT_Z + .02)
        self.menu_headers = {}
        for key, x, y in (('game', -.26, .295), ('options', .26, .295)):
            self.menu_headers[key] = self._add_section_header(
                self.menu_root, i18n.t(f'menu.group.{key}'), x=x, y=y)
        Entity(parent=self.menu_root, model='quad',
               color=color.rgba(1, 1, 1, .12), scale=(.98, .004),
               y=-.075, z=UI_FRONT_Z + .02)
        self.menu_headers['quit'] = self._add_section_header(
            self.menu_root, i18n.t('menu.group.quit'), x=0, y=-.115)

        col_x = {0: -.26, 1: .26}
        row_y = {0: .225, 1: .157, 2: .089, 3: .021, 4: -.185}
        specs = (
            ('resume', 'menu.resume', self.close_menu, 0, 0, 'primary', None),
            ('save', 'menu.save', self._menu_save, 0, 1, 'normal', None),
            ('lan', 'menu.lan', self.show_lan, 0, 2, 'normal', None),
            ('disconnect', 'menu.disconnect', self._menu_disconnect,
             0, 3, 'normal', 'disconnect'),
            ('settings', 'menu.settings', self.open_settings, 1, 0,
             'normal', None),
            ('packs', 'menu.packs', self.open_packs, 1, 1, 'normal', None),
            ('keybinds', 'menu.keybinds', self.open_keybinds, 1, 2,
             'normal', None),
            ('save_quit', 'menu.save_quit', self._menu_quit, 0, 4,
             'danger', None),
            ('quit_to_title', 'menu.quit_to_title', self._menu_quit_to_title,
             1, 4, 'danger', None),
        )
        self.menu_items = []
        for key, label_key, action, col, row, style, special in specs:
            button = self._make_button(
                self.menu_root, i18n.t(label_key), col_x[col], row_y[row],
                width=.44, height=.058, action=action, style=style)
            self.menu_items.append({
                'key': key, 'label_key': label_key, 'action': action,
                'col': col, 'row': row, 'button': button, 'special': special,
            })
        self.menu_buttons = [item['button'] for item in self.menu_items]
        self.menu_labels = tuple(i18n.t(item['label_key'])
                                 for item in self.menu_items)
        self.menu_disconnect = next(item['button'] for item in self.menu_items
                                    if item['key'] == 'disconnect')
        self.menu_disconnect.enabled = False
        self.menu_status = Text(parent=self.menu_root, text='', origin=(0, 0),
                                y=-.31, scale=.68, color=color.azure)
        self.menu_hint = Text(parent=self.menu_root, text=i18n.t('menu.hint'),
                              origin=(0, 0), y=-.42, scale=.5,
                              color=HINT_COLOR)
        self.refresh_menu_highlight()
        self._bring_to_front(self.menu_root)

    def _build_settings(self):
        """设置页：两列分组（游戏 / 界面与性能），MC 选项式布局。"""
        self.settings_root = Entity(parent=camera.ui, enabled=False)
        self._add_backdrop(self.settings_root)
        self.settings_title = Text(parent=self.settings_root,
                                   text=i18n.t('settings.title'),
                                   origin=(0, 0), y=.41, scale=1.5)
        Entity(parent=self.settings_root, model='quad',
               color=color.rgba(1, 1, 1, .16), scale=(1.48, .004),
               y=.35, z=UI_FRONT_Z + .02)
        self.settings_headers = []
        col_left = (-.72, .04)
        col_width = .68
        row_top = .27
        row_step = .06
        self.settings_rows = []
        self.settings_bounds = {}
        for col, (header_key, keys) in enumerate(SETTING_COLUMNS):
            left = col_left[col]
            right = left + col_width
            header = self._add_section_header(
                self.settings_root, i18n.t(header_key), x=left, y=.325,
                origin=(-.5, 0))
            self.settings_headers.append((header, header_key))
            for row, key in enumerate(keys):
                y = row_top - row * row_step
                label = Text(parent=self.settings_root, text='',
                             origin=(-.5, 0), x=left, y=y, scale=.68)
                # +/- 不挂 on_click：避免 Ursina 在鼠标松开时与物理轮询命中
                # 重复触发，导致一次点击数值跳两格（见 settings_click）。
                minus = Button(parent=self.settings_root, text='-',
                               scale=(.048, .048),
                               position=(right - .20, y))
                value = Text(parent=self.settings_root, text='', origin=(0, 0),
                             x=right - .115, y=y, scale=.68)
                plus = Button(parent=self.settings_root, text='+',
                              scale=(.048, .048),
                              position=(right - .03, y))
                self._style_button(minus)
                self._style_button(plus)
                self.settings_rows.append((key, label, value, minus, plus))
                self.settings_bounds[key] = (left - .02, right + .02, y)
        Entity(parent=self.settings_root, model='quad',
               color=color.rgba(1, 1, 1, .12), scale=(1.48, .004),
               y=-.10, z=UI_FRONT_Z + .02)
        self.settings_hint = Text(parent=self.settings_root,
                                  text=i18n.t('settings.hint'),
                                  origin=(0, 0), y=-.42, scale=.5,
                                  color=HINT_COLOR)
        self.settings_rename = self._make_button(
            self.settings_root, i18n.t('settings.rename'), -.17, -.20,
            width=.30, height=.062, action=self.open_rename)
        self.settings_back = self._make_button(
            self.settings_root, i18n.t('settings.back'), .17, -.20,
            width=.30, height=.062, action=self.close_settings,
            style='primary')
        self._bring_to_front(self.settings_root)

    def _build_packs(self):
        """资源包配置页：列表、状态、应用/下载。"""
        self.packs_root = Entity(parent=camera.ui, enabled=False)
        self._add_backdrop(self.packs_root)
        self.packs_title = Text(parent=self.packs_root, text=i18n.t('packs.title'),
                                origin=(0, 0), y=.42, scale=1.5)
        Entity(parent=self.packs_root, model='quad',
               color=color.rgba(1, 1, 1, .16), scale=(1.48, .004),
               y=.365, z=UI_FRONT_Z + .02)
        self.packs_rows = []
        self.packs_row_bgs = []
        for i in range(8):
            y = .28 - i * .07
            bg = Entity(parent=self.packs_root, model='quad',
                        color=ROW_COLOR, scale=(1.50, .058), y=y,
                        z=UI_FRONT_Z + .02)
            self.packs_row_bgs.append(bg)
            label = Text(parent=self.packs_root, text='', origin=(-.5, 0),
                         x=-.72, y=y, scale=.72)
            value = Text(parent=self.packs_root, text='', origin=(.5, 0),
                         x=.72, y=y, scale=.62)
            self.packs_rows.append((label, value))
        self.packs_status = Text(parent=self.packs_root, text='', origin=(0, 0),
                                 y=-.29, scale=.62, color=color.azure)
        self.packs_hint = Text(parent=self.packs_root, text=i18n.t('packs.hint'),
                               origin=(0, 0), y=-.415, scale=.5,
                               color=HINT_COLOR)
        self.packs_apply = self._make_button(
            self.packs_root, i18n.t('packs.apply'), -.34, -.32,
            width=.28, height=.062, action=self.apply_pack_selection,
            style='primary')
        self.packs_download = self._make_button(
            self.packs_root, i18n.t('packs.download'), 0, -.32,
            width=.28, height=.062, action=self.download_selected_pack)
        self.packs_back = self._make_button(
            self.packs_root, i18n.t('packs.back'), .34, -.32,
            width=.28, height=.062, action=self.close_packs)
        self._bring_to_front(self.packs_root)

    def _build_keybinds(self):
        """按键绑定页：两列分组（移动 / 界面与功能），避免单列排不下。"""
        self.keys_root = Entity(parent=camera.ui, enabled=False)
        self._add_backdrop(self.keys_root)
        self.keys_title = Text(parent=self.keys_root, text=i18n.t('keybinds.title'),
                               origin=(0, 0), y=.41, scale=1.5)
        Entity(parent=self.keys_root, model='quad',
               color=color.rgba(1, 1, 1, .16), scale=(1.48, .004),
               y=.35, z=UI_FRONT_Z + .02)
        self.keys_headers = []
        col_left = (-.72, .04)
        col_width = .68
        row_top = .27
        row_step = .05
        self.keys_rows = []
        self.keys_bounds = []
        self.keys_row_bgs = []
        for col, (header_key, actions) in enumerate(KEYBIND_COLUMNS):
            left = col_left[col]
            right = left + col_width
            header = self._add_section_header(
                self.keys_root, i18n.t(header_key), x=left, y=.325,
                origin=(-.5, 0))
            self.keys_headers.append((header, header_key))
            for row, action in enumerate(actions):
                y = row_top - row * row_step
                bg = Entity(parent=self.keys_root, model='quad',
                            color=ROW_COLOR, scale=(col_width, .042),
                            x=left + col_width / 2, y=y,
                            z=UI_FRONT_Z + .02)
                label = Text(parent=self.keys_root, text='', origin=(-.5, 0),
                             x=left + .02, y=y, scale=.64)
                value = Text(parent=self.keys_root, text='', origin=(.5, 0),
                             x=right - .02, y=y, scale=.64)
                self.keys_rows.append((action, label, value))
                self.keys_bounds.append((left, right, y))
                self.keys_row_bgs.append(bg)
        self.keys_status = Text(parent=self.keys_root, text='', origin=(0, 0),
                                y=-.17, scale=.62, color=color.azure)
        self.keys_hint = Text(parent=self.keys_root, text=i18n.t('keybinds.hint'),
                              origin=(0, 0), y=-.415, scale=.5,
                              color=HINT_COLOR)
        self.keys_rebind = self._make_button(
            self.keys_root, i18n.t('keybinds.rebind'), -.34, -.28,
            width=.28, height=.062, action=self.start_rebind)
        self.keys_reset = self._make_button(
            self.keys_root, i18n.t('keybinds.reset'), 0, -.28,
            width=.28, height=.062, action=self.reset_keybinds)
        self.keys_back = self._make_button(
            self.keys_root, i18n.t('keybinds.back'), .34, -.28,
            width=.28, height=.062, action=self.close_keybinds,
            style='primary')
        self._bring_to_front(self.keys_root)

    # ---------- 主页面 ----------
    def _build_title(self):
        """标题页：玩家信息 + 单人游戏 / 多人游戏 / 设置 / 退出。"""
        self.title_root = Entity(parent=camera.ui, enabled=False)
        self._add_backdrop(self.title_root, .85)
        self.title_text = Text(parent=self.title_root, text=i18n.t('title.game'),
                               origin=(0, 0), y=.30, scale=2.4)
        self.title_player = Text(parent=self.title_root, text='',
                                 origin=(0, 0), y=.175, scale=.78,
                                 color=color.azure)
        labels = (i18n.t('title.singleplayer'), i18n.t('title.multiplayer'),
                  i18n.t('title.settings'), i18n.t('title.quit'))
        styles = ('primary', 'normal', 'normal', 'danger')
        self.title_buttons = [
            self._make_button(self.title_root, label, 0, .03 - i * .082,
                              width=.48, height=.064, action=action,
                              style=style)
            for i, (label, action, style) in enumerate(zip(
                labels,
                (self.title_play, self.show_servers, self.title_settings,
                 self.title_quit),
                styles))
        ]
        self.title_hint = Text(parent=self.title_root, text=i18n.t('title.hint'),
                               origin=(0, 0), y=-.40, scale=.5,
                               color=HINT_COLOR)
        self._bring_to_front(self.title_root)

    # ---------- 存档列表 ----------
    def _build_saves(self):
        """存档列表：选择 / 进入 / 新建 / 删除。"""
        self.saves_root = Entity(parent=camera.ui, enabled=False)
        self._add_backdrop(self.saves_root, .85)
        self.saves_title = Text(parent=self.saves_root, text=i18n.t('saves.title'),
                                origin=(0, 0), y=.42, scale=1.6)
        self.saves_rows = []
        self.saves_row_bgs = []
        for i in range(SAVES_MAX_ROWS):
            y = .30 - i * .055
            bg = Entity(parent=self.saves_root, model='quad',
                        color=ROW_COLOR, scale=(1.50, .048), y=y,
                        z=UI_FRONT_Z + .02)
            self.saves_row_bgs.append(bg)
            label = Text(parent=self.saves_root, text='', origin=(-.5, 0),
                         x=-.72, y=y, scale=.62)
            self.saves_rows.append(label)
        self.saves_empty = Text(parent=self.saves_root,
                                text=i18n.t('saves.empty'), origin=(0, 0),
                                y=.05, scale=.7, color=HINT_COLOR)
        self.saves_status = Text(parent=self.saves_root, text='', origin=(0, 0),
                                 y=-.27, scale=.65, color=color.azure)
        self.saves_hint = Text(parent=self.saves_root, text=i18n.t('saves.hint'),
                               origin=(0, 0), y=-.33, scale=.5,
                               color=HINT_COLOR)
        buttons = (
            (i18n.t('saves.play'), -.42, self.saves_play, 'primary'),
            (i18n.t('saves.new'), -.14, self.saves_new, 'normal'),
            (i18n.t('saves.delete'), .14, self.saves_delete, 'danger'),
            (i18n.t('saves.back'), .42, self.saves_back, 'normal'),
        )
        self.saves_buttons = [
            self._make_button(self.saves_root, label, x, -.42, width=.26,
                              height=.06, action=action, style=style)
            for label, x, action, style in buttons
        ]
        self._bring_to_front(self.saves_root)

    # ---------- 服务器列表（已保存 + 局域网广播发现） ----------
    def _build_servers(self):
        """服务器列表：加入 / 添加 / 直接连接 / 编辑 / 删除 / 返回。"""
        self.servers_root = Entity(parent=camera.ui, enabled=False)
        self._add_backdrop(self.servers_root, .85)
        self.servers_title = Text(parent=self.servers_root, text=i18n.t('servers.title'),
                                  origin=(0, 0), y=.44, scale=1.5)
        self.servers_rows = []
        self.servers_row_bgs = []
        for i in range(SAVES_MAX_ROWS):
            y = .33 - i * .05
            bg = Entity(parent=self.servers_root, model='quad',
                        color=ROW_COLOR, scale=(1.50, .044), y=y,
                        z=UI_FRONT_Z + .02)
            self.servers_row_bgs.append(bg)
            label = Text(parent=self.servers_root, text='', origin=(-.5, 0),
                         x=-.72, y=y, scale=.58)
            self.servers_rows.append(label)
        self.servers_empty = Text(parent=self.servers_root,
                                  text=i18n.t('servers.empty'), origin=(0, 0),
                                  y=.06, scale=.62, color=HINT_COLOR)
        self.servers_lan_title = self._add_section_header(
            self.servers_root, i18n.t('servers.lan_title'),
            x=-.72, y=-.055, origin=(-.5, 0))
        self.servers_lan_rows = []
        self.servers_lan_bgs = []
        for i in range(LAN_MAX_ROWS):
            y = -.105 - i * .04
            bg = Entity(parent=self.servers_root, model='quad',
                        color=ROW_COLOR, scale=(1.50, .034), y=y,
                        z=UI_FRONT_Z + .02)
            self.servers_lan_bgs.append(bg)
            label = Text(parent=self.servers_root, text='', origin=(-.5, 0),
                         x=-.72, y=y, scale=.55)
            self.servers_lan_rows.append(label)
        self.servers_lan_empty = Text(parent=self.servers_root,
                                      text=i18n.t('servers.lan_empty'),
                                      origin=(-.5, 0), x=-.72, y=-.105,
                                      scale=.55, color=HINT_COLOR)
        self.servers_status = Text(parent=self.servers_root, text='', origin=(0, 0),
                                   y=-.275, scale=.6, color=color.azure)
        self.servers_hint = Text(parent=self.servers_root, text=i18n.t('servers.hint'),
                                 origin=(0, 0), y=-.46, scale=.45,
                                 color=HINT_COLOR)
        # 6 个操作分两行三列，避免单行按钮过多过挤
        buttons = (
            (i18n.t('servers.join'), -.34, -.33, self.servers_join, 'primary'),
            (i18n.t('servers.add'), 0, -.33, self.servers_add, 'normal'),
            (i18n.t('servers.direct'), .34, -.33, self.servers_direct, 'normal'),
            (i18n.t('servers.edit'), -.34, -.395, self.servers_edit, 'normal'),
            (i18n.t('servers.delete'), 0, -.395, self.servers_delete, 'danger'),
            (i18n.t('servers.back'), .34, -.395, self.servers_back, 'normal'),
        )
        self.servers_buttons = [
            self._make_button(self.servers_root, label, x, y, width=.30,
                              height=.052, action=action, style=style)
            for label, x, y, action, style in buttons
        ]
        self._bring_to_front(self.servers_root)

    def _build_server_add(self):
        """添加 / 编辑 / 直接连接共用的服务器表单（名称输入框复用）。"""
        self.server_add_root = Entity(parent=camera.ui, enabled=False)
        self._add_backdrop(self.server_add_root, .85)
        self._add_card(self.server_add_root, .85, .78, y=-.02)
        self.server_add_title = Text(parent=self.server_add_root,
                                     text=i18n.t('serveradd.title'),
                                     origin=(0, 0), y=.30, scale=1.5)
        self.server_add_label = Text(parent=self.server_add_root,
                                     text=i18n.t('serveradd.name'),
                                     origin=(0, 0), y=.14, scale=.78,
                                     color=HINT_COLOR)
        self.server_add_status = Text(parent=self.server_add_root, text='',
                                      origin=(0, 0), y=-.22, scale=.62,
                                      color=color.azure)
        self.server_add_buttons = [
            self._make_button(self.server_add_root, i18n.t('serveradd.create'),
                              -.18, -.33, width=.28, height=.06,
                              action=self.submit_name_input, style='primary'),
            self._make_button(self.server_add_root, i18n.t('serveradd.cancel'),
                              .18, -.33, width=.28, height=.06,
                              action=self.server_add_cancel),
        ]
        self._bring_to_front(self.server_add_root)

    def _build_lan(self):
        """暂停菜单里的局域网联机配置页：端口、最大人数、MOTD。"""
        self.lan_root = Entity(parent=camera.ui, enabled=False)
        self._add_backdrop(self.lan_root, .85)
        self._add_card(self.lan_root, .95, .90, y=-.01)
        self.lan_title = Text(parent=self.lan_root, text=i18n.t('lan.title'),
                              origin=(0, 0), y=.38, scale=1.5)
        self.lan_rows = []
        for i, key in enumerate(self.lan_keys):
            y = .20 - i * .09
            label = Text(parent=self.lan_root, text=i18n.t(f'lan.{key}'),
                         origin=(-.5, 0), x=-.38, y=y, scale=.7)
            value = Button(parent=self.lan_root, text='', scale=(.62, .056),
                           color=BUTTON_COLOR, position=(.12, y),
                           on_click=lambda k=key: self.lan_edit_field(k))
            self._style_button(value)
            self.lan_rows.append((key, label, value))
        self.lan_status = Text(parent=self.lan_root, text='', origin=(0, 0),
                               y=-.16, scale=.62, color=color.azure)
        self.lan_hint = Text(parent=self.lan_root, text=i18n.t('lan.hint'),
                             origin=(0, 0), y=-.25, scale=.48,
                             color=HINT_COLOR)
        self.lan_buttons = [
            self._make_button(self.lan_root, i18n.t('lan.start'), -.20, -.37,
                              width=.28, height=.062, action=self.lan_apply,
                              style='primary'),
            self._make_button(self.lan_root, i18n.t('lan.back'), .20, -.37,
                              width=.28, height=.062, action=self.lan_back),
        ]
        self._bring_to_front(self.lan_root)

    # ---------- 创建新世界 ----------
    def _build_new_save(self):
        self.new_save_root = Entity(parent=camera.ui, enabled=False)
        self._add_backdrop(self.new_save_root, .85)
        self._add_card(self.new_save_root, .85, .78, y=-.02)
        self.new_save_title = Text(parent=self.new_save_root,
                                   text=i18n.t('newSave.title'),
                                   origin=(0, 0), y=.30, scale=1.5)
        self.new_save_label = Text(parent=self.new_save_root,
                                   text=i18n.t('newSave.name'),
                                   origin=(0, 0), y=.14, scale=.78,
                                   color=HINT_COLOR)
        self.new_save_status = Text(parent=self.new_save_root, text='',
                                    origin=(0, 0), y=-.22, scale=.62,
                                    color=color.azure)
        self.new_save_buttons = [
            self._make_button(self.new_save_root, i18n.t('newSave.create'),
                              -.18, -.33, width=.28, height=.06,
                              action=self.submit_name_input, style='primary'),
            self._make_button(self.new_save_root, i18n.t('newSave.cancel'),
                              .18, -.33, width=.28, height=.06,
                              action=self.new_save_cancel),
        ]
        self._bring_to_front(self.new_save_root)

    # ---------- 创建玩家 ----------
    def _build_player(self):
        self.player_root = Entity(parent=camera.ui, enabled=False)
        self._add_backdrop(self.player_root, .85)
        self._add_card(self.player_root, .85, .78, y=-.02)
        self.player_title = Text(parent=self.player_root, text=i18n.t('player.title'),
                                 origin=(0, 0), y=.30, scale=1.7)
        self.player_hint = Text(parent=self.player_root, text=i18n.t('player.hint'),
                                origin=(0, 0), y=.18, scale=.62,
                                color=HINT_COLOR)
        self.player_button = self._make_button(
            self.player_root, i18n.t('player.confirm'), -.18, -.28,
            width=.28, height=.06, action=self.submit_name_input,
            style='primary')
        # 改名时复用这个页面，额外提供鼠标可点的取消按钮
        self.player_cancel_button = self._make_button(
            self.player_root, i18n.t('rename.cancel'), .18, -.28,
            width=.28, height=.06, action=self.cancel_rename)
        self.player_cancel_button.enabled = False
        self._bring_to_front(self.player_root)

    # ---------- 页面切换 ----------
    def _enter_menu_ui(self):
        """进入非游戏页面：收起 HUD/快捷栏/准星等游戏内 UI。"""
        self.hotbar_root.enabled = False
        self.hud.enabled = False
        self.crosshair.enabled = False
        self.selector.enabled = False
        self.chat_root.enabled = False

    def show_title(self):
        self._hide_screens()
        self._enter_menu_ui()
        self.screen = 'title'
        self.title_root.enabled = True
        self.refresh_title()

    def show_saves(self):
        self._hide_screens()
        self._enter_menu_ui()
        self.screen = 'saves'
        self.saves_root.enabled = True
        self.refresh_saves()

    def show_new_save(self):
        self._hide_screens()
        self._enter_menu_ui()
        self.screen = 'new_save'
        self.new_save_root.enabled = True
        self.new_save_status.text = ''
        self._open_name_input(self.new_save_create, self.new_save_cancel)

    def show_player_creation(self):
        self._hide_screens()
        self._enter_menu_ui()
        self.screen = 'player'
        self.player_root.enabled = True
        self.player_title.text = i18n.t('player.title')
        self.player_hint.text = i18n.t('player.hint')
        self.player_button.text = i18n.t('player.confirm')
        self.player_cancel_button.enabled = False
        self._open_name_input(self.player_confirm, None)

    # ---------- 游戏内改名（复用创建玩家页） ----------
    def open_rename(self):
        """设置页 → 更改玩家名；关闭后回到设置页。"""
        self.rename_open = True
        self.settings_root.enabled = False
        self.player_root.enabled = True
        self.player_cancel_button.enabled = True
        self.player_title.text = i18n.t('rename.title')
        self.player_hint.text = i18n.t('rename.hint')
        self.player_button.text = i18n.t('rename.confirm')
        self._open_name_input(self.submit_rename, self.cancel_rename,
                              text=self.player_name or '')
        mouse.locked = False

    def submit_rename(self, name):
        name = saves.sanitize_name(name)
        if not name:
            self.player_hint.text = i18n.t('rename.empty')
            self._open_name_input(self.submit_rename, self.cancel_rename,
                                  text=self.player_name or '')
            return
        if self.on_rename_player:
            self.on_rename_player(name)
        self.close_rename()

    def cancel_rename(self):
        self.close_rename()

    def close_rename(self):
        self.rename_open = False
        if self.text_input.is_open:
            self.text_input.close()
        self.player_root.enabled = False
        self.player_cancel_button.enabled = False
        self.player_title.text = i18n.t('player.title')
        self.player_hint.text = i18n.t('player.hint')
        self.player_button.text = i18n.t('player.confirm')
        self.settings_root.enabled = True
        mouse.locked = False

    def _open_name_input(self, on_submit, on_cancel, text='', max_len=None):
        """打开居中的名称输入框（创建玩家/新存档/改名/添加服务器共用）。"""
        self.text_input.open(prompt='', on_submit=on_submit,
                             on_cancel=on_cancel,
                             position=(0, -.08), width=.8,
                             max_len=max_len or saves.NAME_MAX_LEN, text=text)

    def _hide_screens(self):
        for root in (self.title_root, self.saves_root, self.servers_root,
                     self.server_add_root, self.lan_root, self.new_save_root,
                     self.player_root, self.settings_root, self.packs_root,
                     self.keys_root, self.menu_root, self.loading_root):
            root.enabled = False
        self.settings_open = self.packs_open = self.keys_open = False
        self.menu_state['open'] = False
        self.rename_open = False
        self.lan_open = False
        self.player_cancel_button.enabled = False
        if self.text_input.is_open:
            self.text_input.close()
        editor_ui = getattr(window, 'editor_ui', None)
        if editor_ui is not None and self._editor_ui_prev is not None:
            editor_ui.enabled = self._editor_ui_prev
            self._editor_ui_prev = None

    def hide_all_screens(self):
        """进入世界：收起所有页面 UI，恢复游戏内 HUD。"""
        self._hide_screens()
        self.inventory_open = False
        self.inventory_root.enabled = False
        self.hide_tooltip()
        if self.held_item is not None:
            self.clear_held()
        self.hotbar_root.enabled = True
        self.hud.enabled = False
        self.crosshair.enabled = True
        self.chat_root.enabled = True

    # ---------- 刷新 ----------
    def refresh_title(self):
        self.title_player.text = i18n.t('title.welcome').format(
            name=self.player_name)
        titles = ["title.singleplayer", "title.multiplayer",
                  "title.settings", "title.quit"]
        for i, button in enumerate(self.title_buttons):
            button.text = i18n.t(titles[i])
            self._select_button(button, i == self.title_index)

    def refresh_saves(self):
        self.save_entries = saves.list_saves()
        if self.save_entries:
            self.saves_index = min(self.saves_index, len(self.save_entries) - 1)
        else:
            self.saves_index = 0
        self.saves_empty.enabled = not self.save_entries
        for i, label in enumerate(self.saves_rows):
            if i < len(self.save_entries):
                entry = self.save_entries[i]
                stamp = py_time.strftime('%Y-%m-%d %H:%M',
                                         py_time.localtime(entry['mtime']))
                label.text = i18n.t('saves.row').format(
                    name=entry['name'], blocks=entry['blocks'], time=stamp)
                label.enabled = True
            else:
                label.text = ''
                label.enabled = False
            label.color = color.azure if i == self.saves_index else color.white
        for i, bg in enumerate(self.saves_row_bgs):
            visible = i < len(self.save_entries)
            bg.enabled = visible
            if visible:
                bg.color = (ROW_SELECTED if i == self.saves_index
                            else ROW_COLOR if i % 2 == 0 else ROW_STRIPE)

    # ---------- 主页面动作 ----------
    def title_select(self, delta):
        self.title_index = (self.title_index + delta) % len(self.title_buttons)
        self.refresh_title()

    def title_activate(self):
        (self.title_play, self.show_servers, self.title_settings,
         self.title_quit)[self.title_index]()

    def title_play(self):
        self.show_saves()

    def title_settings(self):
        self.open_settings(from_title=True)
        self.title_root.enabled = False

    def title_quit(self):
        if self.on_quit:
            self.on_quit()
        else:
            application.quit()

    # ---------- 存档列表动作 ----------
    def saves_select(self, delta):
        if not self.save_entries:
            return
        self.saves_index = (self.saves_index + delta) % len(self.save_entries)
        self.refresh_saves()

    def saves_play(self):
        """进入选中的存档（由 Game 真正加载世界）。"""
        if self.save_entries:
            self.saves_status.text = ''
            self.on_play_save(self.save_entries[self.saves_index]['path'])

    def saves_new(self):
        self.show_new_save()

    def saves_delete(self):
        if not self.save_entries:
            return
        name = self.save_entries[self.saves_index]['name']
        if saves.delete_save(name):
            self.saves_status.text = i18n.t('saves.deleted')
            self.saves_index = 0
        else:
            self.saves_status.text = i18n.t('saves.save_failed')
        self.refresh_saves()

    def saves_back(self):
        self.show_title()

    # ---------- 服务器列表动作 ----------
    def show_servers(self):
        self._hide_screens()
        self._enter_menu_ui()
        self.screen = 'servers'
        self.servers_root.enabled = True
        self.servers_status.text = ''
        self.refresh_servers()

    def show_server_form(self, mode='add', name='', address=''):
        """添加 / 编辑 / 直接连接共用的表单。"""
        self._hide_screens()
        self._enter_menu_ui()
        self.screen = 'server_add'
        self.server_form_mode = mode
        self.server_edit_name = name
        self.server_edit_addr = address
        self.server_add_name = name
        self.server_add_root.enabled = True
        self.server_add_status.text = ''
        if mode == 'direct':
            self.server_add_title.text = i18n.t('direct.title')
            self.server_add_label.text = i18n.t('direct.prompt')
            self.server_add_buttons[0].text = i18n.t('servers.direct')
            self._open_name_input(self.server_direct_submit,
                                  self.server_add_cancel, max_len=64)
        else:
            self.server_add_title.text = (i18n.t('serveredit.title') if mode == 'edit'
                                          else i18n.t('serveradd.title'))
            self.server_add_buttons[0].text = (i18n.t('serveradd.create')
                                               if mode == 'add'
                                               else i18n.t('servers.edit'))
            self.server_add_label.text = i18n.t('serveradd.name')
            self._open_name_input(self.server_add_name_submit,
                                  self.server_add_cancel, text=name)

    def show_server_add(self):
        self.show_server_form('add')

    def servers_direct(self):
        self.show_server_form('direct')

    def servers_edit(self):
        if not self.server_entries:
            return
        entry = self.server_entries[self.server_index]
        if entry.get('source') != 'saved':
            self.servers_status.text = i18n.t('servers.only_saved')
            return
        self.show_server_form('edit', entry['name'], entry['address'])

    def refresh_servers(self):
        """已保存服务器在前，局域网广播发现的服务器在后。"""
        saved = [dict(item, source='saved') for item in servers.list_servers()]
        lan = self.lan_servers() if hasattr(self, 'lan_servers') else []
        self.server_entries = saved + lan
        if self.server_entries:
            self.server_index = min(self.server_index,
                                    len(self.server_entries) - 1)
        else:
            self.server_index = 0
        self.servers_empty.enabled = not saved
        self.servers_lan_empty.enabled = not lan
        for i, label in enumerate(self.servers_rows):
            if i < len(saved):
                entry = saved[i]
                label.text = i18n.t('servers.row').format(
                    name=entry['name'], address=entry['address'])
                label.enabled = True
            else:
                label.text = ''
                label.enabled = False
            label.color = color.azure if i == self.server_index else color.white
            bg = self.servers_row_bgs[i]
            bg.enabled = i < len(saved)
            if bg.enabled:
                bg.color = (ROW_SELECTED if i == self.server_index
                            else ROW_COLOR if i % 2 == 0 else ROW_STRIPE)
        for i, label in enumerate(self.servers_lan_rows):
            idx = SAVES_MAX_ROWS + i
            if i < len(lan):
                entry = lan[i]
                label.text = i18n.t('servers.lan_row').format(
                    name=entry['name'], address=entry['address'],
                    motd=entry.get('motd', ''))
                label.enabled = True
            else:
                label.text = ''
                label.enabled = False
            label.color = color.azure if idx == self.server_index else color.white
            bg = self.servers_lan_bgs[i]
            bg.enabled = i < len(lan)
            if bg.enabled:
                bg.color = (ROW_SELECTED if idx == self.server_index
                            else ROW_COLOR if i % 2 == 0 else ROW_STRIPE)

    def servers_select(self, delta):
        if not self.server_entries:
            return
        self.server_index = (self.server_index + delta) % len(self.server_entries)
        self.refresh_servers()

    def servers_join(self):
        if not self.server_entries:
            return
        entry = self.server_entries[self.server_index]
        self.servers_status.text = i18n.t('servers.connecting')
        self.on_join_address(entry['address'])

    def servers_add(self):
        self.show_server_form('add')

    def servers_delete(self):
        if not self.server_entries:
            return
        entry = self.server_entries[self.server_index]
        if entry.get('source') != 'saved':
            self.servers_status.text = i18n.t('servers.only_saved')
            return
        if servers.delete_server(entry['name']):
            self.servers_status.text = i18n.t('servers.deleted')
            self.server_index = 0
        else:
            self.servers_status.text = i18n.t('notice.save_failed')
        self.refresh_servers()

    def servers_back(self):
        self.show_title()

    # ---------- 服务器表单提交 ----------
    def server_direct_submit(self, address):
        address = servers.sanitize_address(address)
        if not address:
            self.server_add_status.text = i18n.t('serveradd.addr_empty')
            self._open_name_input(self.server_direct_submit,
                                  self.server_add_cancel, max_len=64)
            return
        self.show_servers()
        self.servers_status.text = i18n.t('servers.connecting')
        self.on_join_address(address)

    def server_add_name_submit(self, name):
        name = saves.sanitize_name(name)
        if not name:
            self.server_add_status.text = i18n.t('serveradd.empty')
            self.server_add_label.text = i18n.t('serveradd.name')
            self._open_name_input(self.server_add_name_submit,
                                  self.server_add_cancel, text=name)
            return
        self.server_add_name = name
        self.server_add_label.text = i18n.t('serveradd.address')
        self.server_add_status.text = ''
        self._open_name_input(self.server_add_addr_submit,
                              self.server_add_cancel,
                              max_len=64,
                              text=(self.server_edit_addr
                                    if self.server_form_mode == 'edit' else ''))

    def server_add_addr_submit(self, address):
        address = servers.sanitize_address(address)
        name = getattr(self, 'server_add_name', '')
        if not address:
            self.server_add_status.text = i18n.t('serveradd.addr_empty')
            self.server_add_label.text = i18n.t('serveradd.address')
            self._open_name_input(self.server_add_addr_submit,
                                  self.server_add_cancel, max_len=64)
            return
        if self.server_form_mode == 'edit':
            ok = servers.edit_server(self.server_edit_name, name, address)
            status = 'servers.edited' if ok else 'servers.exists'
        else:
            ok = servers.add_server(name, address)
            status = 'servers.added' if ok else 'servers.exists'
        if ok:
            self.show_servers()
            self.servers_status.text = i18n.t(status)
        else:
            self.server_add_status.text = i18n.t(status)
            self.server_add_label.text = i18n.t('serveradd.name')
            self._open_name_input(self.server_add_name_submit,
                                  self.server_add_cancel, text=name)

    def server_add_cancel(self):
        self.show_servers()

    # ---------- 局域网联机配置页 ----------
    def set_lan_values(self, values):
        self.lan_values = {key: str(values.get(key, self.lan_values[key]))
                           for key in self.lan_keys}
        self.refresh_lan()

    def refresh_lan(self):
        for key, _label, button in self.lan_rows:
            button.text = self.lan_values.get(key, '')
        self.lan_status.text = (
            i18n.t('lan.status', port=self.lan_values['port'])
            if self.lan_hosting else '')
        self.lan_buttons[0].text = i18n.t('lan.stop' if self.lan_hosting
                                          else 'lan.start')

    def show_lan(self):
        self._hide_screens()
        self._enter_menu_ui()
        self.menu_root.enabled = True
        self.menu_state['open'] = True
        self.lan_open = True
        self.lan_root.enabled = True
        self.menu_root.enabled = False
        self.refresh_lan()
        mouse.locked = False

    def close_lan(self):
        self.lan_open = False
        self.lan_root.enabled = False
        if self.text_input.is_open:
            self.text_input.close()

    def lan_back(self):
        self.close_lan()
        self.menu_root.enabled = True
        self.menu_state['open'] = True
        self.refresh_menu_highlight()
        mouse.locked = False

    def lan_edit_field(self, key):
        max_len = {'port': 5, 'max_players': 2, 'motd': 64}.get(key, 24)
        self._open_name_input(lambda value, k=key: self.lan_field_submit(k, value),
                              self.refresh_lan,
                              text=self.lan_values.get(key, ''), max_len=max_len)

    def lan_field_submit(self, key, value):
        self.lan_values[key] = str(value).strip()
        self.refresh_lan()

    def lan_apply(self):
        ok, message = self.on_apply_lan(self.lan_values)
        self.lan_status.text = message
        if ok:
            self.lan_hosting = not self.lan_hosting
            self.refresh_lan()

    def _menu_disconnect(self):
        self.close_menu()
        self.on_disconnect()

    # ---------- 创建新世界 ----------
    def new_save_create(self, name):
        name = saves.sanitize_name(name)
        if not name or saves.save_file(name).exists():
            self.new_save_status.text = i18n.t('saves.exists')
            self._open_name_input(self.new_save_create, self.new_save_cancel)
            return
        if saves.create_save(name) is None:
            self.new_save_status.text = i18n.t('notice.save_failed')
            self._open_name_input(self.new_save_create, self.new_save_cancel)
            return
        self.on_play_save(saves.save_file(name))

    def new_save_cancel(self):
        self.show_saves()

    # ---------- 创建玩家 ----------
    def player_confirm(self, name):
        name = saves.sanitize_name(name)
        if not name:
            self._open_name_input(self.player_confirm, None)
            return
        saves.save_player(name)
        self.player_name = name
        self.on_player_created()

    # ---------- 刷新 ----------
    @staticmethod
    def _clone_mesh(mesh):
        """Ursina 的 Mesh 是 NodePath：多个 Entity 共用同一实例会被反复
        reparentTo，最后只有最后创建的那个图标真正挂住网格。每个图标克隆一份。"""
        return Mesh(vertices=mesh.vertices, triangles=mesh.triangles,
                    uvs=mesh.uvs, colors=mesh.colors, mode=mesh.mode)

    def _make_slot_icon(self, parent):
        """每格只建一个图标实体，切换方块时替换网格（避免 格数×方块数 的实体膨胀）。"""
        icon = Entity(parent=parent, model=None,
                      texture=self.materials.texture if self.materials else None,
                      scale=(.85, .85, .85), z=-.1, enabled=False)
        icon._block_id = None
        icon.set_two_sided(True)
        return icon

    def _make_cursor_icon(self):
        icon = Entity(parent=camera.ui, model=None,
                      texture=self.materials.texture if self.materials else None,
                      scale=(config.SLOT_SIZE * .85,) * 3,
                      enabled=False, z=-40)
        icon._block_id = None
        icon.set_two_sided(True)
        return icon

    def _set_slot_icon(self, icon, block_id):
        if icon is None:
            return
        mats = self.materials
        mesh = (mats.item_meshes.get(block_id)
                if mats is not None and block_id is not None else None)
        if mesh is None:
            icon.enabled = False
            icon._block_id = None
            return
        if getattr(icon, '_block_id', None) != block_id:
            old_model = icon.model
            icon.model = self._clone_mesh(mesh)
            if old_model is not None and hasattr(old_model, 'removeNode'):
                old_model.removeNode()
            icon.texture = mats.texture
            icon._block_id = block_id
        icon.enabled = True

    def apply_materials(self, materials):
        """资源包切换后：更新槽位图标材质并刷新显示（复用已有图标实体）。"""
        self.materials = materials
        for slots in (self.hotbar_ui, self.inventory_ui,
                      self.inventory_hotbar_ui):
            for i, (bg, icon) in enumerate(slots):
                if icon is None:
                    icon = self._make_slot_icon(bg)
                    slots[i] = (bg, icon)
                icon._block_id = None
                icon.texture = materials.texture
        if self.held_icon is not None:
            self.held_icon._block_id = None
            self.held_icon.texture = materials.texture
            self.held_icon.enabled = False
        self.refresh_hotbar()
        self.refresh_inventory()

    def slot_color(self, block_id):
        r, g, b = BLOCKS[block_id]['color']
        return color.rgba(r / 255, g / 255, b / 255, 1)

    def refresh_hotbar(self):
        """HUD 快捷栏与背包内快捷栏共用同一份 hotbar 数据。"""
        for slots in (self.hotbar_ui, self.inventory_hotbar_ui):
            for i, (bg, icon) in enumerate(slots):
                self._set_slot_icon(icon, self.hotbar[i])
                bg.color = (color.rgba(1, 1, 1, .35) if i == self.selected_slot
                            else color.black66)

    def inventory_page_items(self):
        """当前页显示的方块 ID 列表（兼容外部读取；点击映射请用 inv_page_records）。"""
        start = self.inv_page * config.INVENTORY_PAGE_SIZE
        return [r['id'] for r in self._inv_records()[start:start + config.INVENTORY_PAGE_SIZE]]

    def _inv_records(self):
        """当前筛选/排序/模式下的完整记录列表。"""
        if self.inv_mode == 'library':
            return self.inv_model.query_library(
                text=self.inv_query_text, category=self.inv_filter_cat,
                sort=self.inv_sort)
        return self.inv_model.query(
            text=self.inv_query_text, category=self.inv_filter_cat,
            sort=self.inv_sort)

    def inventory_page_count(self):
        total = max(1, -(-self.inv_filtered_count // config.INVENTORY_PAGE_SIZE))
        return total

    def turn_inventory_page(self, delta):
        """翻页：PageUp/PageDown 或点击按钮。"""
        self.inv_page = (self.inv_page + delta) % self.inventory_page_count()
        self.refresh_inventory()

    def refresh_inventory(self):
        records = self._inv_records()
        self.inv_filtered_count = len(records)
        pages = self.inventory_page_count()
        self.inv_page %= pages
        start = self.inv_page * config.INVENTORY_PAGE_SIZE
        page = records[start:start + config.INVENTORY_PAGE_SIZE]
        self.inv_page_records = list(page)
        for i, (_bg, icon) in enumerate(self.inventory_ui):
            block_id = page[i]['id'] if i < len(page) else None
            self._set_slot_icon(icon, block_id)
        self.inventory = self.inv_model.stored_ids()
        self.refresh_hotbar()

        multi = pages > 1
        self.inv_prev_button.enabled = multi
        self.inv_next_button.enabled = multi
        self.inv_page_text.enabled = True
        self.inv_page_text.text = i18n.t('inventory.page', page=self.inv_page + 1,
                                         total=pages)

        usage = self.inv_model.usage_map()
        total_used, total_cap = self.inv_model.total_usage()
        for key, btn in self.inv_cat_buttons:
            if key == FILTER_ALL:
                btn.text = f"{i18n.t('inv.cat.all')} {total_used}"
            else:
                u, cap = usage[key]
                btn.text = f"{i18n.t('inv.cat.' + key)} {u}/{cap}"
            self._select_button(btn, key == self.inv_filter_cat)

        self.inv_search_button.text = (i18n.t('inventory.btn.search')
                                       + ('*' if self.inv_query_text else ''))
        self.inv_sort_button.text = i18n.t('inventory.btn.sort',
                                           mode=i18n.t('inv.sort.' + self.inv_sort))
        self.inv_mode_button.text = i18n.t(
            'inventory.btn.to_storage' if self.inv_mode == 'library'
            else 'inventory.btn.to_library')
        self.inv_reset_button.text = i18n.t('inventory.btn.reset')
        self.inventory_close_button.text = i18n.t('inventory.close')

        if self.inv_filter_cat == FILTER_ALL:
            label = i18n.t('inv.cat.all')
            used, cap = total_used, total_cap
        else:
            label = i18n.t('inv.cat.' + self.inv_filter_cat)
            used, cap = usage[self.inv_filter_cat]
        summary = i18n.t('inventory.summary', label=label, used=used, cap=cap,
                         count=len(records))
        if self.inv_mode == 'library':
            summary = i18n.t('inventory.library_tag') + summary
        if self.inv_query_text:
            summary += f" [{self.inv_query_text}]"
        self.inv_summary_text.text = summary
        equipped = sum(1 for x in self.hotbar if x is not None)
        self.inv_hotbar_label.text = i18n.t(
            'inventory.hotbar_label', count=equipped, cap=config.HOTBAR_SLOTS)
        self.inv_total_text.text = (f"{i18n.t('inventory.total_capacity')} "
                                    f"{total_used}/{total_cap}")
        self.inv_status_text.text = self.inv_status

    # ---------- 暂停菜单导航 ----------
    def _menu_item_enabled(self, item):
        if item['special'] == 'disconnect':
            return bool(self.menu_disconnect.enabled)
        return True

    def _normalize_menu_index(self):
        """当前选中项不可见（如断开服务器未启用）时落到下一个可用项。"""
        items = self.menu_items
        if not items:
            return
        index = self.menu_state.get('index', 0) % len(items)
        if not self._menu_item_enabled(items[index]):
            for offset in range(1, len(items)):
                candidate = (index + offset) % len(items)
                if self._menu_item_enabled(items[candidate]):
                    index = candidate
                    break
        self.menu_state['index'] = index

    def refresh_menu_highlight(self):
        self._normalize_menu_index()
        for i, item in enumerate(self.menu_items):
            button = item['button']
            button.text = i18n.t(item['label_key'])
            enabled = self._menu_item_enabled(item)
            button.enabled = enabled
            if not enabled:
                continue
            self._select_button(button, i == self.menu_state['index'])

    def menu_nav(self, row_delta=0, col_delta=0):
        """方向键导航：上下在当前列循环，左右切到对面列最近的行。"""
        if not self.menu_items:
            return
        self._normalize_menu_index()
        items = self.menu_items
        current = items[self.menu_state['index']]
        visible = [item for item in items if self._menu_item_enabled(item)]
        if row_delta:
            column = sorted(
                (item for item in visible if item['col'] == current['col']),
                key=lambda item: item['row'])
            if not column:
                return
            rows = [item['row'] for item in column]
            pos = rows.index(current['row'])
            target = column[(pos + row_delta) % len(column)]
        elif col_delta:
            column = [item for item in visible if item['col'] != current['col']]
            if not column:
                return
            target = min(column, key=lambda item: (
                abs(item['row'] - current['row']), item['row']))
        else:
            return
        self.menu_state['index'] = items.index(target)
        self.refresh_menu_highlight()

    def menu_activate(self):
        """执行当前高亮的暂停菜单项（键盘回车/空格）。"""
        if not self.menu_items:
            return
        self._normalize_menu_index()
        item = self.menu_items[self.menu_state['index']]
        if self._menu_item_enabled(item):
            item['action']()

    def refresh_settings(self):
        self.settings_index %= len(self.settings_rows)
        for i, (key, label, value, minus, plus) in enumerate(self.settings_rows):
            label.text = i18n.t(f'settings.{key}')
            value.text = self.setting_display(key)
            # 数值居中在 − / + 之间的窄槽里；按显示宽度自动缩小，避免长名称
            # （如资源包名）压到 + 按钮上。中文字符按约 1.8 倍宽度估算。
            units = sum(1.8 if ord(c) > 127 else 1.0 for c in str(value.text))
            value.scale = max(.36, min(.68, 5.9 / max(1.0, units)))
            highlighted = (i == self.settings_index)
            label.color = color.azure if highlighted else color.white
            value.color = label.color
            self._select_button(minus, highlighted)
            self._select_button(plus, highlighted)

    # ---------- 资源包配置页 ----------
    @staticmethod
    def pack_options():
        """[(id, 显示名)]；'' 表示默认世界（噪声材质）。"""
        return ([('', i18n.pack_name(packs.DEFAULT_PACK_ID))]
                + [(pid, i18n.pack_name(pid))
                   for pid, _ in packs.available_packs() if pid])

    @staticmethod
    def pack_status(pack_id):
        if not pack_id:
            return i18n.t('packs.builtin')
        names = set()
        for base in (config.ROOT_DIR, config.BUNDLE_DIR):
            if base is None:
                continue
            folder = base / 'assets' / pack_id / 'blocks'
            if folder.is_dir():
                names.update(p.name for p in folder.glob('*.png'))
        count = len(names)
        return (i18n.t('packs.ready').format(count=count)
                if count else i18n.t('packs.missing'))

    def refresh_packs(self):
        options = self.pack_options()
        self.packs_index = min(self.packs_index, max(0, len(options) - 1))
        active = config.SETTINGS.get('resource_pack') or ''
        for i, (label, value) in enumerate(self.packs_rows):
            bg = self.packs_row_bgs[i]
            if i < len(options):
                pack_id, name = options[i]
                label.text = name
                label.enabled = True
                value.enabled = True
                marker = i18n.t('packs.active') if pack_id == active else ''
                status = (i18n.t('packs.downloading')
                          if packs.is_downloading(pack_id)
                          else self.pack_status(pack_id))
                value.text = f'{status}  {marker}'.strip()
                bg.enabled = True
                bg.color = (ROW_SELECTED if i == self.packs_index
                            else ROW_COLOR if i % 2 == 0 else ROW_STRIPE)
            else:
                label.enabled = False
                value.enabled = False
                bg.enabled = False
            label.color = color.azure if i == self.packs_index else color.white
            value.color = label.color

    def apply_pack_selection(self):
        options = self.pack_options()
        if not options:
            return
        pack_id = options[self.packs_index][0]
        config.apply_settings({'resource_pack': pack_id})
        self.packs_status.text = i18n.t('packs.applied')
        self.refresh_packs()

    def download_selected_pack(self):
        """手动点下载也走后台线程，不冻结界面；完成后由 Game 回写状态。"""
        options = self.pack_options()
        if not options:
            return
        pack_id = options[self.packs_index][0]
        if not pack_id:
            self.packs_status.text = i18n.t('packs.ready').format(count=0)
            return
        status = packs.start_background_download(pack_id, manual=True)
        self.packs_status.text = i18n.t(
            'packs.downloaded' if status == 'ready' else 'packs.downloading')
        self.refresh_packs()

    # ---------- 按键绑定页 ----------
    def refresh_keybinds(self):
        self.keys_index %= len(self.keys_rows)
        for i, (action, label, value) in enumerate(self.keys_rows):
            label.text = i18n.t(f'key.{action}')
            value.text = (i18n.t('keybinds.press') if action == self.rebind_action
                          else keybinds.display(keybinds.BINDINGS[action]))
            tint = color.azure if i == self.keys_index else color.white
            label.color = tint
            value.color = tint
            self.keys_row_bgs[i].color = (ROW_SELECTED if i == self.keys_index
                                          else ROW_COLOR)

    def start_rebind(self):
        self.rebind_action = self.keys_rows[self.keys_index % len(self.keys_rows)][0]
        self.keys_status.text = i18n.t('keybinds.press')
        self.refresh_keybinds()

    def finish_rebind(self, key):
        if not self.rebind_action:
            return
        action = self.rebind_action
        self.rebind_action = None
        if keybinds.set_binding(action, key):
            self.keys_status.text = i18n.t('keybinds.done').format(
                key=keybinds.display(key))
        else:
            self.keys_status.text = i18n.t('keybinds.failed')
        self.refresh_keybinds()

    def cancel_rebind(self):
        self.rebind_action = None
        self.keys_status.text = i18n.t('keybinds.cancel')
        self.refresh_keybinds()

    def reset_keybinds(self):
        keybinds.reset()
        self.rebind_action = None
        self.keys_status.text = i18n.t('keybinds.reset_done')
        self.refresh_keybinds()

    def setting_display(self, key):
        value = config.SETTINGS.get(key)
        if key == 'language':
            return i18n.t('language.name')
        if key == 'resource_pack':
            return i18n.pack_name(value or packs.DEFAULT_PACK_ID)
        if key == 'skin':
            return i18n.t('skin.' + value)
        if key in ('auto_jump', 'vsync'):
            return i18n.t('settings.on' if value else 'settings.off')
        if key == 'max_fps':
            return i18n.t('settings.unlimited' if not value else str(int(value)))
        if key == 'auto_jump_height':
            return f'{value:.1f}'
        if key == 'view_bob':
            return f'{value:.2f}'
        if key == 'brightness':
            return f'{value:.1f}'
        return f'{value:g}'

    def adjust_setting(self, key, delta):
        """调整一项设置并立即生效、写回 setting.json。"""
        if key == 'language':
            languages = ('zh', 'en')
            current = config.SETTINGS.get('language', 'zh')
            index = (languages.index(current) + delta) % len(languages)
            self.set_language(languages[index])
            return
        if key == 'resource_pack':
            options = [''] + [pid for pid, _ in packs.available_packs() if pid]
            current = config.SETTINGS.get('resource_pack', '')
            index = options.index(current) if current in options else 0
            config.apply_settings(
                {'resource_pack': options[(index + delta) % len(options)]})
            self.refresh_settings()
            return
        if key == 'skin':
            from .player_model import SKIN_IDS
            current = config.SETTINGS.get('skin', SKIN_IDS[0])
            index = SKIN_IDS.index(current) if current in SKIN_IDS else 0
            config.apply_settings(
                {'skin': SKIN_IDS[(index + delta) % len(SKIN_IDS)]})
            self.refresh_settings()
            return
        if key == 'auto_jump':
            config.apply_settings(
                {'auto_jump': not config.SETTINGS.get('auto_jump', True)})
        elif key == 'vsync':
            # Panda3D 运行时不支持切换垂直同步：保存设置，重启后生效
            config.apply_settings(
                {'vsync': not config.SETTINGS.get('vsync', True)})
            if self.notice_callback:
                self.notice_callback('notice.restart_required')
        elif key == 'max_fps':
            choices = list(config.FPS_CHOICES)
            current = int(config.SETTINGS.get('max_fps', 0) or 0)
            index = choices.index(current) if current in choices else 0
            config.apply_settings(
                {'max_fps': choices[(index + delta) % len(choices)]})
        else:
            low, high, step, decimals = SETTING_SPECS[key]
            value = config.SETTINGS.get(key, low) + delta * step
            value = round(max(low, min(high, value)), decimals)
            if decimals == 0:
                value = int(value)
            config.apply_settings({key: value})
        self.refresh_settings()

    def set_language(self, language):
        i18n.set_language(language)
        config.apply_settings({'language': language})
        self.retranslate()

    def retranslate(self):
        """语言切换后刷新所有静态文本。"""
        self.menu_title.text = i18n.t('menu.paused')
        self.menu_hint.text = i18n.t('menu.hint')
        self.menu_headers['game'].text = i18n.t('menu.group.game')
        self.menu_headers['options'].text = i18n.t('menu.group.options')
        self.menu_headers['quit'].text = i18n.t('menu.group.quit')
        self.menu_labels = tuple(i18n.t(item['label_key'])
                                 for item in self.menu_items)
        self.refresh_menu_highlight()
        self.menu_status.text = ''

        self.lan_title.text = i18n.t('lan.title')
        self.lan_hint.text = i18n.t('lan.hint')
        for key, label, _button in self.lan_rows:
            label.text = i18n.t(f'lan.{key}')
        self.refresh_lan()

        self.packs_title.text = i18n.t('packs.title')
        self.packs_hint.text = i18n.t('packs.hint')
        self.packs_apply.text = i18n.t('packs.apply')
        self.packs_download.text = i18n.t('packs.download')
        self.packs_back.text = i18n.t('packs.back')
        self.packs_status.text = ''
        self.refresh_packs()

        self.keys_title.text = i18n.t('keybinds.title')
        self.keys_hint.text = i18n.t('keybinds.hint')
        self.keys_rebind.text = i18n.t('keybinds.rebind')
        self.keys_reset.text = i18n.t('keybinds.reset')
        self.keys_back.text = i18n.t('keybinds.back')
        for header, key in self.keys_headers:
            header.text = i18n.t(key)
        self.keys_status.text = ''
        self.refresh_keybinds()

        self.inventory_title.text = i18n.t('inventory.title')
        self.loading_hint.text = i18n.t('loading.hint')
        if hasattr(self, 'layout_loading'):
            self.layout_loading()
        self.inventory_hint.text = i18n.t('inventory.hint')
        self.inv_sidebar_title.text = i18n.t('inventory.categories')
        self.inv_sidebar_hint.text = i18n.t('inventory.sidebar_hint')
        self.inv_prev_button.text = i18n.t('inventory.prev')
        self.inv_next_button.text = i18n.t('inventory.next')
        self.inv_status = ''
        self.refresh_inventory()

        self.settings_title.text = i18n.t('settings.title')
        self.settings_hint.text = i18n.t('settings.hint')
        self.settings_rename.text = i18n.t('settings.rename')
        self.settings_back.text = i18n.t('settings.back')
        for header, key in self.settings_headers:
            header.text = i18n.t(key)
        self.refresh_settings()

        # 主页面 / 存档 / 创建玩家
        self.title_hint.text = i18n.t('title.hint')
        self.saves_title.text = i18n.t('saves.title')
        self.saves_hint.text = i18n.t('saves.hint')
        self.saves_empty.text = i18n.t('saves.empty')
        self.new_save_title.text = i18n.t('newSave.title')
        self.new_save_label.text = i18n.t('newSave.name')
        self.player_title.text = i18n.t('player.title')
        self.player_hint.text = i18n.t('player.hint')
        for button, key in zip(self.saves_buttons,
                               ('saves.play', 'saves.new', 'saves.delete',
                                'saves.back')):
            button.text = i18n.t(key)
        self.new_save_buttons[0].text = i18n.t('newSave.create')
        self.new_save_buttons[1].text = i18n.t('newSave.cancel')
        self.player_button.text = i18n.t('player.confirm')
        self.refresh_title()      # 最后刷新，保留高亮标记

        # 服务器列表 / 服务器表单（联机 UI）
        self.servers_title.text = i18n.t('servers.title')
        self.servers_hint.text = i18n.t('servers.hint')
        self.servers_empty.text = i18n.t('servers.empty')
        self.servers_lan_title.text = i18n.t('servers.lan_title')
        self.servers_lan_empty.text = i18n.t('servers.lan_empty')
        for button, key in zip(self.servers_buttons,
                               ('servers.join', 'servers.add', 'servers.direct',
                                'servers.edit', 'servers.delete', 'servers.back')):
            button.text = i18n.t(key)
        self.server_add_title.text = (
            i18n.t('direct.title') if self.server_form_mode == 'direct'
            else i18n.t('serveredit.title') if self.server_form_mode == 'edit'
            else i18n.t('serveradd.title'))
        self.server_add_buttons[0].text = (
            i18n.t('servers.direct') if self.server_form_mode == 'direct'
            else i18n.t('servers.edit') if self.server_form_mode == 'edit'
            else i18n.t('serveradd.create'))
        self.server_add_buttons[1].text = i18n.t('serveradd.cancel')
        self.refresh_servers()

        self.saves_title.text = i18n.t('saves.title')
        self.saves_hint.text = i18n.t('saves.hint')
        self.saves_empty.text = i18n.t('saves.empty')
        for button, key in zip(self.saves_buttons,
                               ('saves.play', 'saves.new', 'saves.delete',
                                'saves.back')):
            button.text = i18n.t(key)
        self.new_save_title.text = i18n.t('newSave.title')
        self.new_save_label.text = i18n.t('newSave.name')
        self.new_save_buttons[0].text = i18n.t('newSave.create')
        self.new_save_buttons[1].text = i18n.t('newSave.cancel')
        self.player_title.text = i18n.t('player.title')
        self.player_hint.text = i18n.t('player.hint')
        self.player_button.text = i18n.t('player.confirm')
        self.player_cancel_button.text = i18n.t('rename.cancel')
        if self.rename_open:
            # 改名页复用创建玩家页，语言切换后要保持改名文案
            self.player_title.text = i18n.t('rename.title')
            self.player_hint.text = i18n.t('rename.hint')
            self.player_button.text = i18n.t('rename.confirm')

    def load_hotbar(self, save_data):
        """从存档恢复快捷栏与选中格（无效条目置空），并恢复分类存储桶。"""
        if not save_data:
            return
        inv_raw = save_data.get('inventory')
        if isinstance(inv_raw, dict):
            self.inv_model.restore_dict(inv_raw)
            self.inventory = self.inv_model.stored_ids()
        saved_hotbar = save_data.get('hotbar')
        if isinstance(saved_hotbar, list):
            for i in range(config.HOTBAR_SLOTS):
                if i < len(saved_hotbar):
                    item = saved_hotbar[i]
                    self.hotbar[i] = (item if isinstance(item, str) and item in BLOCKS
                                      else None)
            self.selected_slot = int(_save_number(
                save_data.get('selected_slot'), 0, 0, config.HOTBAR_SLOTS - 1))
        if hasattr(self, 'inventory_ui'):
            self.refresh_hotbar()
            self.refresh_inventory()

    # ---------- 格子命中 ----------
    @staticmethod
    def slot_index_at(px, py, cols, rows, center_y, center_x=0.0):
        """判断 UI 坐标落在哪个格子上；返回格子索引，未命中返回 None。"""
        step = config.SLOT_SIZE + config.SLOT_GAP
        half = config.SLOT_SIZE / 2
        col = round((px - center_x) / step + (cols - 1) / 2)
        row = round((center_y - py) / step)
        if not (0 <= col < cols and 0 <= row < rows):
            return None
        slot_x = center_x + (col - (cols - 1) / 2) * step
        slot_y = center_y - row * step
        if abs(px - slot_x) <= half and abs(py - slot_y) <= half:
            return row * cols + col
        return None

    def hovered_slot(self, point):
        """返回鼠标悬停的 ('inventory'|'hotbar', 页内索引)；没命中返回 None。"""
        if point is None:
            return None
        px, py = point
        inv_idx = self.slot_index_at(px, py, config.INVENTORY_COLS,
                                     config.INVENTORY_ROWS, INVENTORY_TOP_Y,
                                     center_x=INV_MAIN_CX)
        if inv_idx is not None:
            return ('inventory', inv_idx)
        hot_idx = self.slot_index_at(px, py, config.HOTBAR_SLOTS, 1,
                                     INVENTORY_HOTBAR_Y, center_x=INV_MAIN_CX)
        if hot_idx is not None:
            return ('hotbar', hot_idx)
        return None

    # ---------- 页面鼠标命中（不依赖 Ursina 鼠标事件层） ----------
    def any_screen_open(self):
        """是否有页面占着鼠标（此时不能把指针锁回游戏中心）。"""
        return (self.menu_state['open'] or self.settings_open
                or self.packs_open or self.keys_open or self.lan_open
                or self.inventory_open or self.rename_open
                or self.loading_root.enabled)

    @staticmethod
    def _hit_button(point, button):
        """UI 坐标是否落在按钮矩形内。"""
        if point is None:
            return False
        px, py = point
        return (abs(px - button.x) <= button.scale_x / 2 + .012
                and abs(py - button.y) <= button.scale_y / 2 + .012)

    def title_click(self, point):
        for i, button in enumerate(self.title_buttons):
            if self._hit_button(point, button):
                self.title_index = i
                self.refresh_title()
                button._action()
                return

    def saves_click(self, point):
        if point is None:
            return
        # 行点击：选中该存档
        for i in range(min(len(self.save_entries), SAVES_MAX_ROWS)):
            y = .30 - i * .055
            if abs(point[1] - y) <= .028 and -.72 <= point[0] <= .72:
                if self.saves_index != i:
                    self.saves_index = i
                    self.refresh_saves()
                return
        for button in self.saves_buttons:
            if self._hit_button(point, button):
                button._action()
                return

    def new_save_click(self, point):
        for button in self.new_save_buttons:
            if self._hit_button(point, button):
                button._action()
                return

    def servers_click(self, point):
        if point is None:
            return
        # 行点击：已保存服务器在前，局域网服务器在后
        for i in range(SAVES_MAX_ROWS):
            y = .33 - i * .05
            if abs(point[1] - y) <= .025 and -.72 <= point[0] <= .72:
                if i < len(self.server_entries) and self.server_index != i:
                    self.server_index = i
                    self.refresh_servers()
                return
        for i in range(LAN_MAX_ROWS):
            y = -.105 - i * .04
            if abs(point[1] - y) <= .02 and -.72 <= point[0] <= .72:
                idx = SAVES_MAX_ROWS + i
                if idx < len(self.server_entries) and self.server_index != idx:
                    self.server_index = idx
                    self.refresh_servers()
                return
        for button in self.servers_buttons:
            if self._hit_button(point, button):
                button._action()
                return

    def server_add_click(self, point):
        for button in self.server_add_buttons:
            if self._hit_button(point, button):
                button._action()
                return

    def lan_click(self, point):
        """局域网联机设置页：点值按钮编辑字段，点底部按钮开启/关闭或返回。"""
        if point is None:
            return False
        for button in self.lan_buttons:
            if self._hit_button(point, button):
                button._action()
                return True
        for key, _label, button in self.lan_rows:
            if self._hit_button(point, button):
                button._action()
                return True
        return False

    def player_click(self, point):
        if self._hit_button(point, self.player_button):
            self.player_button._action()

    def rename_click(self, point):
        """改名页：确认 / 取消。"""
        for button in (self.player_button, self.player_cancel_button):
            if button.enabled and self._hit_button(point, button):
                button._action()
                return True
        return False

    def submit_name_input(self):
        """鼠标点创建/确认按钮：等价于在名称输入框里按回车。"""
        if self.text_input.is_open:
            self.text_input.submit()

    @staticmethod
    def _hit_row(point, labels, row_half=.032):
        """返回鼠标落在哪一行（按行标签的 y 坐标命中）。"""
        if point is None:
            return None
        px, py = point
        if not (-.75 <= px <= .75):
            return None
        for i, label in enumerate(labels):
            if abs(py - label.y) <= row_half:
                return i
        return None

    def update_hover(self, point):
        """鼠标悬停时同步选中高亮，复用各页面统一的选中样式。

        只有指针移动后才更新，避免键盘导航时被静止的鼠标位置抢回。
        """
        if point is None or self.text_input.is_open:
            return
        if point == self._last_hover_point:
            return
        self._last_hover_point = point
        px, py = point
        # 暂停菜单
        if self.menu_root.enabled:
            for i, item in enumerate(self.menu_items):
                if not self._menu_item_enabled(item):
                    continue
                if self._hit_button(point, item['button']):
                    if self.menu_state['index'] != i:
                        self.menu_state['index'] = i
                        self.refresh_menu_highlight()
                    return
            return
        # 设置页
        if self.settings_root.enabled and self.settings_open:
            for i, (key, _label, _value, minus, plus) in enumerate(
                    self.settings_rows):
                left, right, y = self.settings_bounds[key]
                if (self._hit_button(point, minus)
                        or self._hit_button(point, plus)
                        or (left <= px <= right and abs(py - y) <= .028)):
                    if self.settings_index != i:
                        self.settings_index = i
                        self.refresh_settings()
                    return
            return
        # 资源包页
        if self.packs_root.enabled and self.packs_open:
            for i, (label, _value) in enumerate(self.packs_rows):
                if (label.enabled and abs(py - label.y) <= .033
                        and -.76 <= px <= .76):
                    if i != self.packs_index:
                        self.packs_index = i
                        self.refresh_packs()
                    return
            return
        # 按键绑定页
        if self.keys_root.enabled and self.keys_open:
            for i, (left, right, y) in enumerate(self.keys_bounds):
                if left <= px <= right and abs(py - y) <= .024:
                    if i != self.keys_index:
                        self.keys_index = i
                        self.refresh_keybinds()
                    return
            return
        # 主页面 / 存档 / 服务器列表
        if self.title_root.enabled and self.screen == 'title':
            for i, button in enumerate(self.title_buttons):
                if self._hit_button(point, button):
                    if self.title_index != i:
                        self.title_index = i
                        self.refresh_title()
                    return
        elif self.saves_root.enabled and self.screen == 'saves':
            for i in range(min(len(self.save_entries), SAVES_MAX_ROWS)):
                if abs(py - (.30 - i * .055)) <= .027 and -.76 <= px <= .76:
                    if self.saves_index != i:
                        self.saves_index = i
                        self.refresh_saves()
                    return
        elif self.servers_root.enabled and self.screen == 'servers':
            for i in range(SAVES_MAX_ROWS):
                if abs(py - (.33 - i * .05)) <= .025 and -.76 <= px <= .76:
                    if i < len(self.server_entries) and self.server_index != i:
                        self.server_index = i
                        self.refresh_servers()
                    return
            for i in range(LAN_MAX_ROWS):
                if abs(py - (-.105 - i * .04)) <= .02 and -.76 <= px <= .76:
                    idx = SAVES_MAX_ROWS + i
                    if idx < len(self.server_entries) and self.server_index != idx:
                        self.server_index = idx
                        self.refresh_servers()
                    return

    def menu_click(self, point):
        """暂停菜单：点按钮直接执行，并同步键盘高亮位置。"""
        if point is None:
            return False
        for i, item in enumerate(self.menu_items):
            if not self._menu_item_enabled(item):
                continue
            if self._hit_button(point, item['button']):
                self.menu_state['index'] = i
                self.refresh_menu_highlight()
                item['action']()
                return True
        return False

    def settings_click(self, point):
        """设置页：点 - + 调整，点行选中，点返回退出。"""
        if point is None:
            return False
        for button in (self.settings_rename, self.settings_back):
            if self._hit_button(point, button):
                button._action()
                return True
        for i, (key, _label, _value, minus, plus) in enumerate(self.settings_rows):
            if self._hit_button(point, minus):
                if self.settings_index != i:
                    self.settings_index = i
                    self.refresh_settings()
                self.adjust_setting(key, -1)
                return True
            if self._hit_button(point, plus):
                if self.settings_index != i:
                    self.settings_index = i
                    self.refresh_settings()
                self.adjust_setting(key, 1)
                return True
            left, right, y = self.settings_bounds[key]
            if left <= point[0] <= right and abs(point[1] - y) <= .028:
                if self.settings_index != i:
                    self.settings_index = i
                    self.refresh_settings()
                return True
        return True

    def packs_click(self, point):
        """资源包页：点行选中，点底部按钮执行。"""
        if point is None:
            return False
        for button in (self.packs_apply, self.packs_download, self.packs_back):
            if self._hit_button(point, button):
                button._action()
                return True
        row = self._hit_row(point, [label for label, _ in self.packs_rows])
        if row is not None and row < len(self.pack_options()):
            if row != self.packs_index:
                self.packs_index = row
                self.refresh_packs()
        return True

    def keybinds_click(self, point):
        """键位页：点行选中，点底部按钮执行。"""
        if point is None:
            return False
        for button in (self.keys_rebind, self.keys_reset, self.keys_back):
            if self._hit_button(point, button):
                button._action()
                return True
        for i, (left, right, y) in enumerate(self.keys_bounds):
            if left <= point[0] <= right and abs(point[1] - y) <= .024:
                if i != self.keys_index:
                    self.keys_index = i
                    self.refresh_keybinds()
                return True
        return True

    def inventory_click(self, point, left_click, right_click=False):
        """分类背包点击分发：工具栏/分类栏优先，格子交给 handle_inventory_click。

        搜索弹层打开期间吞掉背包点击，避免点到背后按钮；所有按钮只在这里
        由物理点击触发一次，不依赖 Ursina on_click。
        """
        if self.text_input.is_open:
            return True
        if left_click:
            if self._hit_button(point, self.inv_search_button):
                self.open_inventory_search()
                return True
            if self._hit_button(point, self.inv_sort_button):
                self.cycle_inventory_sort()
                return True
            if self._hit_button(point, self.inv_mode_button):
                self.toggle_inventory_mode()
                return True
            if self._hit_button(point, self.inv_reset_button):
                self.reset_inventory_filter()
                return True
            for key, btn in self.inv_cat_buttons:
                if self._hit_button(point, btn):
                    self.select_inventory_category(key)
                    return True
            if (self.inv_prev_button.enabled
                    and self._hit_button(point, self.inv_prev_button)):
                self.turn_inventory_page(-1)
                return True
            if (self.inv_next_button.enabled
                    and self._hit_button(point, self.inv_next_button)):
                self.turn_inventory_page(1)
                return True
            if self._hit_button(point, self.inventory_close_button):
                self.close_inventory()
                return True
        self.handle_inventory_click(point, left_click, right_click)
        return True

    # ---------- 分类 / 筛选 / 搜索 / 模式 ----------
    def select_inventory_category(self, category):
        if category != FILTER_ALL and category not in CATEGORIES:
            return False
        self.inv_filter_cat = category
        self.inv_page = 0
        self.inv_status = ''
        self.refresh_inventory()
        return True

    def cycle_inventory_sort(self):
        index = SORT_MODES.index(self.inv_sort) if self.inv_sort in SORT_MODES else 0
        self.inv_sort = SORT_MODES[(index + 1) % len(SORT_MODES)]
        self.inv_page = 0
        self.refresh_inventory()
        return self.inv_sort

    def reset_inventory_filter(self):
        self.inv_filter_cat = FILTER_ALL
        self.inv_query_text = ''
        self.inv_sort = 'default'
        self.inv_page = 0
        self.inv_status = ''
        self.refresh_inventory()

    def toggle_inventory_mode(self):
        self._return_cursor_item()
        self.inv_mode = 'library' if self.inv_mode == 'storage' else 'storage'
        self.inv_page = 0
        self.inv_status = ''
        self.refresh_inventory()
        return self.inv_mode

    def _inv_item_name(self, block_id):
        return i18n.block_name(block_id, BLOCK_NAMES.get(block_id, str(block_id)))

    def _inv_reason_text(self, reason):
        return i18n.t('inventory.reason.' + str(reason))

    def _set_inv_toolbar_enabled(self, enabled):
        for btn in (self.inv_search_button, self.inv_sort_button,
                    self.inv_mode_button, self.inv_reset_button):
            btn.enabled = enabled

    def open_inventory_search(self):
        """打开关键词输入框（复用 TextInput 的物理打字/回车/Esc 通道）。"""
        self._set_inv_toolbar_enabled(False)
        self.text_input.open(
            prompt=i18n.t('inventory.search_prompt'),
            on_submit=self._search_submitted,
            on_cancel=self._search_cancelled,
            position=(INV_MAIN_CX, .345), width=.78, max_len=24,
            text=self.inv_query_text)
        self.text_input.bg.color = color.rgba(0, 0, 0, .94)
        self.text_input.bg.z = -50
        self.text_input.label.z = -51
        self.inv_status_text.text = i18n.t('inventory.search_typing_hint')

    def _search_submitted(self, text):
        self.text_input.bg.scale_x = CHAT_WIDTH
        self.text_input.bg.color = color.rgba(0, 0, 0, .55)
        self._set_inv_toolbar_enabled(True)
        self.inv_query_text = (text or '').strip()
        self.inv_page = 0
        records = self._inv_records()
        self.inv_status = i18n.t('inventory.status.searched', count=len(records))
        self.refresh_inventory()

    def _search_cancelled(self):
        self.text_input.bg.scale_x = CHAT_WIDTH
        self.text_input.bg.color = color.rgba(0, 0, 0, .55)
        self._set_inv_toolbar_enabled(True)
        if self.inventory_open:
            self.inv_status = ''
            self.refresh_inventory()

    def inventory_output_summary(self):
        """供输出/调试查看各分类数量与容量（也可在控制台打印）。"""
        return self.inv_model.summary()

    def _return_cursor_item(self):
        """把光标上的物品安全收回模型存储，再清空光标。"""
        if self.held_item is not None:
            self.inv_model.return_item(self.held_item, self.held_origin)
        self.clear_held()
        self.refresh_hotbar()


    def item_info(self, block_id):
        """物品悬浮信息：名称+分类 / ID / 颜色。"""
        if block_id is None:
            return ''
        name = i18n.block_name(block_id, BLOCK_NAMES.get(block_id, str(block_id)))
        cat = category_of(block_id)
        cat_label = i18n.t('inv.cat.' + cat) if cat else '-'
        r, g, b = BLOCKS.get(block_id, {}).get('color', (0, 0, 0))
        return (f'{name} [{cat_label}]\n{block_id}\n'
                f'{i18n.t("tooltip.color")} {r},{g},{b}')

    def update_tooltip(self, point):
        """背包打开时按鼠标位置刷新悬浮提示。"""
        if not self.inventory_open or point is None or self.text_input.is_open:
            self.hide_tooltip()
            return
        slot = self.hovered_slot(point)
        if slot and slot[0] == 'inventory':
            block_id = (self.inv_page_records[slot[1]]['id']
                        if slot[1] < len(self.inv_page_records) else None)
        else:
            block_id = self.hotbar[slot[1]] if slot else None
        if block_id is None and self.held_item is not None:
            block_id = self.held_item
        if block_id is None:
            self.hide_tooltip()
            return
        text = self.item_info(block_id)
        self.tooltip_root.enabled = True
        self.tooltip_root.position = (0, 0, -30)
        if self.tooltip_text.text != text:
            self.tooltip_text.text = text
        try:
            lo, hi = self.tooltip_text.getTightBounds(self.tooltip_root)
            tx0, ty0, tx1, ty1 = float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1])
        except Exception:
            tx0, ty0, tx1, ty1 = 0.0, -.075, .42, 0.0
        pad_x, pad_y = .018, .012
        w, h = (tx1 - tx0) + pad_x * 2, (ty1 - ty0) + pad_y * 2
        cx, cy = (tx0 + tx1) / 2, (ty0 + ty1) / 2
        self.tooltip_bg.position = (cx, cy, .02)
        self.tooltip_bg.scale = (w, h, 1)
        self.tooltip_width, self.tooltip_height = w, h
        # 背景框左上角对齐到光标右下方，并限制在屏幕可视范围内
        bx_left, by_top = cx - w / 2, cy + h / 2
        half_w = window.aspect_ratio / 2
        target_x = max(-half_w + .01, min(half_w - w - .01, point[0] + .03))
        target_top = max(-.5 + h + .01, min(.49, point[1] - .025))
        self.tooltip_root.position = (target_x - bx_left, target_top - by_top, -30)

    def _move_held_icon(self, point):
        """手上的方块跟随鼠标（复用单个图标实体）。"""
        icon = self.held_icon
        if icon is None:
            return
        if self.held_item is not None and point is not None:
            self._set_slot_icon(icon, self.held_item)
            icon.position = (point[0], point[1], -40)
        else:
            icon.enabled = False

    def update_inventory_cursor(self, point):
        """每帧刷新：手持图标、格子悬停高亮、物品提示。"""
        self._move_held_icon(point)
        hover = self.hovered_slot(point)
        for i, (bg, _items) in enumerate(self.inventory_ui):
            bg.color = (color.rgba(1, 1, 1, .30)
                        if hover == ('inventory', i) else color.black90)
        for i, (bg, _items) in enumerate(self.inventory_hotbar_ui):
            if i == self.selected_slot:
                bg.color = color.rgba(1, 1, 1, .38)
            elif hover == ('hotbar', i):
                bg.color = color.rgba(1, 1, 1, .22)
            else:
                bg.color = color.black66
        self.update_tooltip(point)

    def hide_tooltip(self):
        self.tooltip_root.enabled = False

    # ---------- 开关 ----------
    def open_inventory(self):
        self.inventory_open = True
        self.inventory_root.enabled = True
        self.refresh_inventory()
        mouse.locked = False

    def close_inventory(self):
        """关闭背包：幂等，手上物品优先放回原槽，其余安全收回分类桶。"""
        if not self.inventory_open:
            return
        if self.text_input.is_open:
            self.text_input.close()
            self.text_input.bg.scale_x = CHAT_WIDTH
        self.text_input.bg.color = color.rgba(0, 0, 0, .55)
        self._set_inv_toolbar_enabled(True)
        self._return_cursor_item()
        self.inventory_open = False
        self.inventory_root.enabled = False
        self.hide_tooltip()
        self.refresh_inventory()
        mouse.locked = True

    def clear_held(self):
        """清空光标物品引用（不修改模型存储）。"""
        self.held_item = None
        self.held_from = None
        self.held_origin = None
        if self.held_icon is not None:
            self.held_icon.enabled = False

    def open_menu(self):
        if self.inventory_open:             # 菜单优先，先收起背包（顺手回收手上物品）
            self.close_inventory()
        self.settings_open = False
        self.settings_root.enabled = False
        self.packs_open = False
        self.packs_root.enabled = False
        self.keys_open = False
        self.keys_root.enabled = False
        self.rebind_action = None
        self.menu_state['open'] = True
        self.menu_state['index'] = 0
        self.menu_status.text = ''
        self.menu_root.enabled = True
        self.refresh_menu_highlight()
        mouse.locked = False

    def close_menu(self):
        self.close_lan()
        self.settings_open = False
        self.settings_root.enabled = False
        self.packs_open = False
        self.packs_root.enabled = False
        self.keys_open = False
        self.keys_root.enabled = False
        self.rebind_action = None
        self.menu_state['open'] = False
        self.menu_root.enabled = False
        mouse.locked = True

    def open_settings(self, from_title=False):
        """from_title 决定返回时回主页面还是回暂停菜单。"""
        self.settings_from_title = from_title
        self.settings_open = True
        self.settings_index = 0
        self.menu_root.enabled = False
        self.settings_root.enabled = True
        self.refresh_settings()
        mouse.locked = False

    def close_settings(self):
        # 幂等：物理轮询与 Ursina 事件层可能同时触发，或用户快速点了两下。
        # 重复调用时若没有这层保护，第二次会误判成"从暂停菜单进来"而弹出菜单。
        if not self.settings_open:
            return
        self.settings_open = False
        self.settings_root.enabled = False
        # 不依赖单一标志：暂停菜单没开，就说明设置页是从主页面进来的。
        # 即使 settings_from_title 被意外重置，也不会把暂停菜单弹到主页面上。
        from_title = self.settings_from_title or not self.menu_state['open']
        self.settings_from_title = False
        if from_title:
            self.menu_root.enabled = False
            self.title_root.enabled = True
            self.refresh_title()
        else:
            self.title_root.enabled = False
            self.menu_root.enabled = True
            self.refresh_menu_highlight()
        mouse.locked = False

    def open_packs(self):
        self.packs_open = True
        self.packs_root.enabled = True
        self.settings_root.enabled = False
        self.menu_root.enabled = False
        self.settings_open = False
        self.packs_status.text = ''
        self.refresh_packs()
        mouse.locked = False

    def close_packs(self):
        self.packs_open = False
        self.packs_root.enabled = False
        self.menu_root.enabled = True
        self.refresh_menu_highlight()
        mouse.locked = False

    def open_keybinds(self):
        self.keys_open = True
        self.keys_root.enabled = True
        self.packs_root.enabled = False
        self.menu_root.enabled = False
        self.packs_open = False
        self.rebind_action = None
        self.keys_status.text = ''
        self.refresh_keybinds()
        mouse.locked = False

    def close_keybinds(self):
        self.keys_open = False
        self.keys_root.enabled = False
        self.menu_root.enabled = True
        self.rebind_action = None
        self.refresh_menu_highlight()
        mouse.locked = False

    def _menu_save(self):
        saved = bool(self.on_save and self.on_save())
        self.menu_status.text = i18n.t('notice.saved' if saved else 'notice.save_failed')

    def _menu_quit(self):
        if self.on_quit:
            self.on_quit()

    def _menu_quit_to_title(self):
        """保存并退出到主页面（由 Game 真正卸载世界）。"""
        if self.on_quit_to_title:
            self.on_quit_to_title()

    # ---------- 背包鼠标交互 ----------
    def _unequip_hotbar_to_storage(self, idx):
        """右键快捷栏：把装备格物品移回其分类存储桶（桶满则保留并提示）。"""
        item = self.hotbar[idx]
        if item is None:
            return
        # 桶内已有同款（装备副本）时直接清空装备格即可，物品仍安全留在桶里
        bucket = self.inv_model.buckets.get(category_of(item), [])
        if item in bucket:
            self.inv_model.take(('hotbar', idx))
            self.inv_status = i18n.t('inventory.status.removed',
                                     name=self._inv_item_name(item))
            return
        ok, reason, _slot = self.inv_model.add_item(item)
        if ok:
            self.inv_model.take(('hotbar', idx))
            self.inv_status = i18n.t('inventory.status.added',
                                     name=self._inv_item_name(item))
        else:
            self.inv_status = self._inv_reason_text(reason)

    def handle_inventory_click(self, point, left_click, right_click=False):
        """左键拿起/交换/添加，右键从存储移除或把快捷栏物品移回存储桶。

        光标上的物品是模型外的唯一一份：拿起时从源槽位 take，放下时 put 并把
        被替换物品带回光标，因此移动过程中容量与分类归属始终一致。
        """
        if not (left_click or right_click):
            return
        slot = self.hovered_slot(point)
        if slot is None:
            return
        which, idx = slot
        if which == 'inventory':
            record = (self.inv_page_records[idx]
                      if idx < len(self.inv_page_records) else None)
            if record is None:
                return
            block_id = record['id']
            if self.inv_mode == 'library':
                if left_click:
                    ok, reason, _slot = self.inv_model.add_item(block_id)
                    if ok:
                        self.inv_status = i18n.t(
                            'inventory.status.added',
                            name=self._inv_item_name(block_id))
                    else:
                        self.inv_status = self._inv_reason_text(reason)
                    self.refresh_inventory()
                return
            if right_click:
                removed = self.inv_model.take(record['loc'])
                if removed is not None:
                    self.inv_status = i18n.t(
                        'inventory.status.removed',
                        name=self._inv_item_name(removed))
                self.refresh_inventory()
                return
            if self.held_item is None:
                item = self.inv_model.take(record['loc'])
                if item is not None:
                    self.held_item = item
                    self.held_origin = record['loc']
                    self.held_from = None
                self.inv_status = ''
            else:
                ok, old, reason = self.inv_model.put(record['loc'], self.held_item)
                if ok:
                    self.held_item = old
                    self.held_origin = record['loc'] if old is not None else None
                    self.held_from = None
                    self.inv_status = ''
                else:
                    self.inv_status = self._inv_reason_text(reason)
            self.refresh_inventory()
            return

        if idx >= len(self.hotbar):
            return
        self.selected_slot = idx
        if right_click:
            self._unequip_hotbar_to_storage(idx)
        elif self.held_item is None:
            item = self.inv_model.take(('hotbar', idx))
            if item is not None:
                self.held_item = item
                self.held_origin = ('hotbar', idx)
                self.held_from = idx
        else:
            ok, old, _reason = self.inv_model.put(('hotbar', idx), self.held_item)
            if ok:
                self.held_item = old
                self.held_from = idx if old is not None else None
                self.held_origin = ('hotbar', idx) if old is not None else None
        self.refresh_hotbar()
        self.refresh_inventory()
