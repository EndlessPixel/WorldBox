"""玩家模型表现层：按 Minecraft 64x64 标准皮肤 UV 布局的纯色方块人（不含 3D 外层）。

模型与游戏逻辑解耦：PlayerPose 是纯数据位姿快照，本地玩家由 Player 生成，
远端玩家由网络快照生成，两者走同一条 apply_pose -> update 管线。贴图按
64x64 标准皮肤分区填纯色，将来接入真实皮肤只需替换贴图而不改网格 UV。
PlayerModelManager 按实体 id 管理多个模型，供联机时同时渲染所有玩家。
"""

import math
from dataclasses import dataclass

from PIL import Image
from panda3d.core import TransparencyAttrib
from ursina import Entity, Mesh, Texture, camera, color, destroy

from . import config

# 基础体型（像素）：头 8x8x8、躯干 8x12x4、手臂/腿 4x12x4，总高 32
_UNIT = config.PLAYER_HEIGHT / 32.0
_SIZES = {
    'head': (8 * _UNIT, 8 * _UNIT, 8 * _UNIT),
    'body': (8 * _UNIT, 12 * _UNIT, 4 * _UNIT),
    'arm_l': (4 * _UNIT, 12 * _UNIT, 4 * _UNIT),
    'arm_r': (4 * _UNIT, 12 * _UNIT, 4 * _UNIT),
    'leg_l': (4 * _UNIT, 12 * _UNIT, 4 * _UNIT),
    'leg_r': (4 * _UNIT, 12 * _UNIT, 4 * _UNIT),
}
_LEG_TOP = 12 * _UNIT
_SHOULDER_Y = 24 * _UNIT
_ARM_X = 6 * _UNIT
_LEG_X = 2 * _UNIT

# MC 64x64 标准皮肤 UV 分区：(x, y, w, h)，面顺序 top/bottom/right/front/left/back
# 左臂/左腿使用下半区镜像布局；帽子/外套等 3D 皮肤层留空，暂不使用。
_SKIN_UV = {
    'head': {
        'top': (8, 0, 8, 8), 'bottom': (16, 0, 8, 8),
        'right': (0, 8, 8, 8), 'front': (8, 8, 8, 8),
        'left': (16, 8, 8, 8), 'back': (24, 8, 8, 8),
    },
    'body': {
        'top': (20, 16, 8, 4), 'bottom': (28, 16, 8, 4),
        'right': (16, 20, 4, 12), 'front': (20, 20, 8, 12),
        'left': (28, 20, 4, 12), 'back': (32, 20, 8, 12),
    },
    'arm_r': {
        'top': (44, 16, 4, 4), 'bottom': (48, 16, 4, 4),
        'right': (40, 20, 4, 12), 'front': (44, 20, 4, 12),
        'left': (48, 20, 4, 12), 'back': (52, 20, 4, 12),
    },
    'leg_r': {
        'top': (4, 16, 4, 4), 'bottom': (8, 16, 4, 4),
        'right': (0, 20, 4, 12), 'front': (4, 20, 4, 12),
        'left': (8, 20, 4, 12), 'back': (12, 20, 4, 12),
    },
    'arm_l': {
        'top': (44, 48, 4, 4), 'bottom': (48, 48, 4, 4),
        'right': (40, 52, 4, 12), 'front': (44, 52, 4, 12),
        'left': (48, 52, 4, 12), 'back': (52, 52, 4, 12),
    },
    'leg_l': {
        'top': (4, 48, 4, 4), 'bottom': (8, 48, 4, 4),
        'right': (0, 52, 4, 12), 'front': (4, 52, 4, 12),
        'left': (8, 52, 4, 12), 'back': (12, 52, 4, 12),
    },
}
_PART_COLORS = ('head', 'body', 'arm_l', 'arm_r', 'leg_l', 'leg_r')

# 默认纯色皮肤：每套给出 6 个部件的 RGB 0~255，无面部或服装细节
SKINS = {
    'classic': ((224, 188, 152), (0, 166, 166), (0, 166, 166), (0, 166, 166),
                (62, 62, 148), (62, 62, 148)),
    'crimson': ((224, 188, 152), (176, 52, 52), (176, 52, 52), (176, 52, 52),
                (58, 58, 66), (58, 58, 66)),
    'forest': ((224, 188, 152), (58, 142, 74), (58, 142, 74), (58, 142, 74),
               (108, 84, 58), (108, 84, 58)),
    'ender': ((28, 26, 40), (86, 52, 138), (86, 52, 138), (86, 52, 138),
              (44, 32, 68), (44, 32, 68)),
}
SKIN_IDS = tuple(SKINS)
SWING_DURATION = {'mine': 0.38, 'place': 0.28}   # 破坏/放置挥臂时长（秒）
_ATLAS_SIZE = 64
_TEXTURES = {}


def _uv(x, y, w, h):
    """64x64 图集像素矩形 -> UV（内缩半像素，避免邻区采样串色）。"""
    pad = 0.5
    return (
        (x + pad) / _ATLAS_SIZE,
        1 - (y + h - pad) / _ATLAS_SIZE,
        (x + w - pad) / _ATLAS_SIZE,
        1 - (y + pad) / _ATLAS_SIZE,
    )


def _skin_texture(skin_id):
    """按标准 64x64 UV 分区填纯色，生成一张共享图集贴图。"""
    texture = _TEXTURES.get(skin_id)
    if texture is None:
        image = Image.new('RGBA', (_ATLAS_SIZE, _ATLAS_SIZE), (0, 0, 0, 0))
        pixels = image.load()
        for part_name, rgb in zip(_PART_COLORS, SKINS[skin_id]):
            rgba = (*rgb, 255)
            for x, y, w, h in _SKIN_UV[part_name].values():
                for py in range(y, y + h):
                    for px in range(x, x + w):
                        pixels[px, py] = rgba
        texture = Texture(image, filtering='nearest')
        _TEXTURES[skin_id] = texture
    return texture


def _box_mesh(size, uv_rects):
    """生成 6 面箱体网格，按部位 UV 与固定明暗着色。"""
    w, h, d = size
    hw, hh, hd = w / 2, h / 2, d / 2
    faces = (
        ('top', ((-hw, hh, -hd), (-hw, hh, hd), (hw, hh, hd), (hw, hh, -hd)), 1.00),
        ('bottom', ((-hw, -hh, hd), (-hw, -hh, -hd), (hw, -hh, -hd), (hw, -hh, hd)), 0.50),
        ('right', ((hw, -hh, hd), (hw, hh, hd), (hw, hh, -hd), (hw, -hh, -hd)), 0.80),
        ('front', ((-hw, -hh, hd), (-hw, hh, hd), (hw, hh, hd), (hw, -hh, hd)), 0.90),
        ('left', ((-hw, -hh, -hd), (-hw, hh, -hd), (-hw, hh, hd), (-hw, -hh, hd)), 0.80),
        ('back', ((hw, -hh, -hd), (hw, hh, -hd), (-hw, hh, -hd), (-hw, -hh, -hd)), 0.70),
    )
    vertices, triangles, colors_, uvs = [], [], [], []
    for name, corners, shade in faces:
        start = len(vertices)
        u0, v0, u1, v1 = _uv(*uv_rects[name])
        for (vx, vy, vz), (uu, vv) in zip(
                corners, ((u0, v0), (u0, v1), (u1, v1), (u1, v0))):
            vertices.append((vx, vy, vz))
            colors_.append((shade, shade, shade, 1.0))
            uvs.append((uu, vv))
        triangles.extend(((start, start + 1, start + 2),
                          (start, start + 2, start + 3)))
    return Mesh(vertices=vertices, triangles=triangles, colors=colors_,
                uvs=uvs, mode='triangle')


def _lerp_angle(current, target, t):
    """按最短弧插值并归一化到 [0, 360)，避免 359° -> 1° 绕一整圈。"""
    return (current + ((target - current + 180.0) % 360.0 - 180.0) * t) % 360.0


def _deg(radians):
    """动画摆角按弧度书写；Ursina 的 rotation_* 以度为单位，统一在此换算。"""
    return math.degrees(radians)


def _clone_mesh(mesh):
    """Ursina 的 Mesh 是 NodePath：多个 Entity 共用同一实例会互相摘挂，需克隆。"""
    return Mesh(vertices=mesh.vertices, triangles=mesh.triangles,
                uvs=mesh.uvs, colors=mesh.colors, mode=mesh.mode)


def _swing_curve(pose):
    """返回 (进度, 强度)；挥臂未进行或已结束时返回 None。"""
    duration = SWING_DURATION.get(pose.swing)
    if duration is None or pose.swing_elapsed < 0 or pose.swing_elapsed >= duration:
        return None
    p = pose.swing_elapsed / duration
    return p, math.sin(p * math.pi) ** 0.65


def _gait_rate(pose):
    """步频：疾跑 > 走路 > 潜行。"""
    if pose.sprinting and not pose.crouching:
        return 9.0
    return 4.5 if pose.crouching else 6.5


@dataclass
class PlayerPose:
    """玩家位姿快照：仅含可序列化标量，本地与远端共用同一结构。"""

    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    yaw: float = 0.0
    pitch: float = 0.0
    crouching: bool = False
    sprinting: bool = False
    speed: float = 0.0
    skin: str = 'classic'
    name: str = ''          # 供联机时显示头顶名字，当前模型暂不绘制
    swing: str = ''         # '' / 'mine' / 'place'
    swing_elapsed: float = 0.0   # 挥臂已进行秒数，本地与远端共用同一相位
    held_item: str = ''     # 当前手持方块 id，空字符串为空手

    @classmethod
    def from_player(cls, player, skin='classic', name='',
                    swing='', swing_elapsed=0.0, held_item=''):
        return cls(
            x=player.pos.x, y=player.pos.y, z=player.pos.z,
            yaw=player.yaw, pitch=player.pitch,
            crouching=player.crouching, sprinting=player.sprinting,
            speed=player.current_speed, skin=skin, name=name,
            swing=swing, swing_elapsed=swing_elapsed, held_item=held_item,
        )


class PlayerModel:
    """单个玩家的 6 部件表现；只接受 PlayerPose，不依赖 Player 或相机。"""

    def __init__(self, pose=None, skin=None):
        self.root = Entity(enabled=False)
        self.upper = Entity(parent=self.root)
        self.parts = {}
        self.skin = None
        self.materials = None
        self.tint = color.white
        self.held_item = None

        self._add_part('body', self.upper, (0, _LEG_TOP + _SIZES['body'][1] / 2, 0))
        self.head_pivot = Entity(parent=self.upper, y=_SHOULDER_Y)
        self._add_part('head', self.head_pivot, (0, _SIZES['head'][1] / 2, 0))
        self.arm_l_pivot = Entity(parent=self.upper, x=-_ARM_X, y=_SHOULDER_Y)
        self._add_part('arm_l', self.arm_l_pivot, (0, -_SIZES['arm_l'][1] / 2, 0))
        self.arm_r_pivot = Entity(parent=self.upper, x=_ARM_X, y=_SHOULDER_Y)
        self._add_part('arm_r', self.arm_r_pivot, (0, -_SIZES['arm_r'][1] / 2, 0))
        self.leg_l_pivot = Entity(parent=self.root, x=-_LEG_X, y=_LEG_TOP)
        self._add_part('leg_l', self.leg_l_pivot, (0, -_SIZES['leg_l'][1] / 2, 0))
        self.leg_r_pivot = Entity(parent=self.root, x=_LEG_X, y=_LEG_TOP)
        self._add_part('leg_r', self.leg_r_pivot, (0, -_SIZES['leg_r'][1] / 2, 0))
        self.held = Entity(
            parent=self.parts['arm_r'],
            position=(0.03, -_SIZES['arm_r'][1] / 2 - 0.02, 0.15),
            scale=(0.30, 0.30, 0.30), enabled=False,
        )

        self.set_skin(skin or (pose.skin if pose else None))
        self.target = PlayerPose()
        self._pos = (0.0, 0.0, 0.0)
        self._yaw = 0.0
        self._pitch = 0.0
        self._upper_dip = 0.0
        self._gait_phase = 0.0
        self.apply_pose(pose or PlayerPose(), immediate=True)

    def _add_part(self, name, parent, position):
        mesh = _box_mesh(_SIZES[name], _SKIN_UV[name])
        entity = Entity(parent=parent, model=mesh, position=position,
                        texture=_skin_texture(self.skin or SKIN_IDS[0]))
        entity.set_two_sided(True)
        # model setter 会强制 M_dual，纯色不透明部件改回不透明管线
        entity.model.setTransparency(TransparencyAttrib.M_none)
        self.parts[name] = entity

    def set_skin(self, skin_id):
        """切换 64x64 纯色皮肤图集；未知 id 回退第一套。"""
        skin_id = skin_id if skin_id in SKINS else SKIN_IDS[0]
        if skin_id == self.skin:
            return
        self.skin = skin_id
        texture = _skin_texture(skin_id)
        for entity in self.parts.values():
            entity.texture = texture

    def set_materials(self, materials):
        """关联方块材质，用于右手显示当前手持方块。"""
        self.materials = materials
        self._refresh_held()

    def set_held_item(self, block_id):
        """切换右手手持方块；空字符串为空手。"""
        if block_id == self.held_item:
            return
        self.held_item = block_id
        self._refresh_held()

    def _refresh_held(self):
        meshes = getattr(self.materials, 'held_meshes', None) \
            if self.materials else None
        if meshes is None and self.materials is not None:
            meshes = self.materials.item_meshes
        mesh = meshes.get(self.held_item) if meshes and self.held_item else None
        if mesh is None:
            self.held.enabled = False
            return
        old_model = self.held.model
        self.held.model = _clone_mesh(mesh)
        self.held.set_two_sided(True)
        self.held.model.setTransparency(TransparencyAttrib.M_none)
        self.held.texture = self.materials.texture
        self.held.color = self.tint
        self.held.enabled = True
        if old_model is not None:
            old_model.removeNode()

    def set_tint(self, tint):
        """跟随昼夜亮度调整模型明暗（与区块 tint 一致）。"""
        self.tint = tint
        for entity in self.parts.values():
            entity.color = tint
        self.held.color = tint

    def set_visible(self, visible):
        self.root.enabled = visible

    def apply_pose(self, pose, immediate=False):
        """接收位姿快照；immediate=True 直接对齐（本地），否则留待插值（远端）。"""
        if pose.skin != self.skin:
            self.set_skin(pose.skin)
        if pose.held_item != self.held_item:
            self.set_held_item(pose.held_item)
        self.target = pose
        if immediate:
            self._pos = (pose.x, pose.y, pose.z)
            self._yaw = pose.yaw
            self._pitch = pose.pitch
            self._upper_dip = -0.45 if pose.crouching else 0.0
            self._sync_entities()

    def update(self, dt):
        """向目标位姿平滑逼近，并按状态积分步态相位。"""
        pose = self.target
        t = 1.0 - math.exp(-dt * 14.0)
        self._pos = tuple(a + (b - a) * t for a, b in zip(self._pos,
                                                          (pose.x, pose.y, pose.z)))
        self._yaw = _lerp_angle(self._yaw, pose.yaw, t)
        self._pitch = _lerp_angle(self._pitch, pose.pitch, t)
        dip_target = -0.45 if pose.crouching else 0.0
        self._upper_dip += (dip_target - self._upper_dip) * min(1.0, dt * 12)
        self._gait_phase += dt * (_gait_rate(pose) + pose.speed * 0.9)
        self._sync_entities()

    def _sync_entities(self):
        """按 pose 计算走路/跑步/蹲下/破坏/放置的关节姿态。"""
        pose = self.target
        self.root.position = self._pos
        self.root.rotation_y = self._yaw

        sprint = pose.sprinting and not pose.crouching
        max_speed = config.SPRINT_SPEED if sprint else config.WALK_SPEED
        intensity = min(1.0, pose.speed / max_speed)
        if pose.crouching:
            intensity *= 0.5
        stride = 1.05 if sprint else (0.45 if pose.crouching else 0.78)
        leg_swing = math.sin(self._gait_phase) * stride * intensity

        # 走路上下起伏；疾跑与潜行身体前倾，潜行时头微微抬起保持平视
        bob = abs(math.sin(self._gait_phase)) * (0.06 if sprint else 0.04) * intensity
        self.upper.y = self._upper_dip + bob
        self.upper.rotation_x = _deg(0.24 if sprint else 0.32 if pose.crouching else 0.0)
        self.upper.rotation_y = 0.0
        self.head_pivot.rotation_x = self._pitch - _deg(0.25 if pose.crouching else 0.0)

        self.arm_l_pivot.rotation_x = _deg(leg_swing)
        self.arm_r_pivot.rotation_x = _deg(-leg_swing)
        self.arm_l_pivot.rotation_z = 0.0
        self.arm_r_pivot.rotation_z = 0.0
        self.leg_l_pivot.rotation_x = _deg(-leg_swing)
        self.leg_r_pivot.rotation_x = _deg(leg_swing)

        # 破坏/放置：右臂覆盖走路摆臂，躯干与头配合前倾
        curve = _swing_curve(pose)
        if curve is not None:
            p, strength = curve
            if pose.swing == 'mine':
                self.arm_r_pivot.rotation_x = _deg(
                    -1.95 * strength + 0.35 * math.sin(p * math.tau))
                self.arm_r_pivot.rotation_z = _deg(0.22 * strength)
                self.upper.rotation_x += _deg(0.14 * strength)
                self.upper.rotation_y = _deg(0.14 * strength)
                self.head_pivot.rotation_x += _deg(-0.10 * strength)
            else:   # place：向前推，幅度比破坏小
                self.arm_r_pivot.rotation_x = _deg(-1.25 * strength)
                self.arm_r_pivot.rotation_z = _deg(-0.12 * strength)
                self.upper.rotation_x += _deg(0.07 * strength)

    def destroy(self):
        # Ursina 的 destroy 不递归子节点，需逐层销毁
        def walk(node):
            for child in list(node.children):
                walk(child)
                destroy(child)
        walk(self.root)
        destroy(self.root)


class PlayerModelManager:
    """按实体 id 管理本地/远端玩家模型；联机时只增加 set_remote 调用即可。"""

    def __init__(self, local_id=None, skin='classic'):
        self.models = {}
        self.local_id = local_id
        self.default_skin = skin
        self.tint = color.white
        self.materials = None

    def _ensure(self, entity_id, pose):
        model = self.models.get(entity_id)
        if model is None:
            model = PlayerModel(pose, skin=pose.skin or self.default_skin)
            model.set_tint(self.tint)
            model.set_materials(self.materials)
            self.models[entity_id] = model
        return model

    def set_local(self, entity_id, pose):
        """本地玩家：位姿立即生效，避免输入延迟；可见性由视角控制。"""
        self.local_id = entity_id
        model = self._ensure(entity_id, pose)
        model.apply_pose(pose, immediate=True)

    def set_remote(self, entity_id, pose):
        """远端玩家：只更新目标快照，由 update() 插值平滑。"""
        model = self._ensure(entity_id, pose)
        model.apply_pose(pose, immediate=False)
        model.set_visible(True)

    def set_local_visible(self, visible):
        if self.local_id is not None and self.local_id in self.models:
            self.models[self.local_id].set_visible(visible)

    def remove(self, entity_id):
        model = self.models.pop(entity_id, None)
        if model is not None:
            model.destroy()

    def update(self, dt):
        for model in self.models.values():
            model.update(dt)

    def set_tint(self, tint):
        self.tint = tint
        for model in self.models.values():
            model.set_tint(tint)

    def set_materials(self, materials):
        self.materials = materials
        for model in self.models.values():
            model.set_materials(materials)

    def clear(self):
        for model in list(self.models.values()):
            model.destroy()
        self.models.clear()
        self.local_id = None


class FirstPersonArms:
    """本地第一人称手臂：与第三人称共用 64x64 皮肤 UV，按 pose 播放动作。"""

    # 肩部位置（相机空间）：放在画面右下角外侧，手臂斜向前上方伸出，
    # 手和手持方块落在画面右下区域可见。
    _REST = (0.54, -0.37, 0.18)
    _REST_RX = -1.5      # 弧度：手臂从右下斜向前上方
    _REST_RZ = 0.244     # 弧度：略向左收，避免手完全贴右边缘

    def __init__(self, skin='classic'):
        self.root = Entity(parent=camera, enabled=False)
        self.pivot = Entity(parent=self.root, position=self._REST)
        self.arm = Entity(
            parent=self.pivot,
            model=_box_mesh(_SIZES['arm_r'], _SKIN_UV['arm_r']),
            position=(0, -_SIZES['arm_r'][1] / 2, 0),
        )
        self.arm.set_two_sided(True)
        self.arm.model.setTransparency(TransparencyAttrib.M_none)
        self.held = Entity(
            parent=self.arm,
            position=(0, -_SIZES['arm_r'][1] / 2 + 0.04, 0.14),
            scale=(0.16, 0.16, 0.16), enabled=False,
        )
        self.skin = None
        self.materials = None
        self.tint = color.white
        self.held_item = None
        self.set_skin(skin)
        self._gait_phase = 0.0

    def set_skin(self, skin_id):
        """切换 64x64 纯色皮肤图集；未知 id 回退第一套。"""
        skin_id = skin_id if skin_id in SKINS else SKIN_IDS[0]
        if skin_id == self.skin:
            return
        self.skin = skin_id
        self.arm.texture = _skin_texture(skin_id)

    def set_materials(self, materials):
        self.materials = materials
        self._refresh_held()

    def set_held_item(self, block_id):
        if block_id == self.held_item:
            return
        self.held_item = block_id
        self._refresh_held()

    def _refresh_held(self):
        meshes = getattr(self.materials, 'held_meshes', None) \
            if self.materials else None
        if meshes is None and self.materials is not None:
            meshes = self.materials.item_meshes
        mesh = meshes.get(self.held_item) if meshes and self.held_item else None
        if mesh is None:
            self.held.enabled = False
            return
        old_model = self.held.model
        self.held.model = _clone_mesh(mesh)
        self.held.set_two_sided(True)
        self.held.model.setTransparency(TransparencyAttrib.M_none)
        self.held.texture = self.materials.texture
        self.held.color = self.tint
        self.held.enabled = True
        if old_model is not None:
            old_model.removeNode()

    def set_tint(self, tint):
        self.tint = tint
        self.arm.color = tint
        self.held.color = tint

    def set_visible(self, visible):
        self.root.enabled = visible

    def update(self, pose, dt):
        """同步手持方块、走路/跑步/蹲下起伏与破坏/放置挥臂。"""
        if pose.held_item != self.held_item:
            self.set_held_item(pose.held_item)
        sprint = pose.sprinting and not pose.crouching
        intensity = min(1.0, pose.speed / (config.SPRINT_SPEED if sprint
                                           else config.WALK_SPEED))
        if pose.crouching:
            intensity *= 0.5
        self._gait_phase += dt * (_gait_rate(pose) + pose.speed * 0.9)

        bob = math.sin(self._gait_phase) * (0.10 if sprint else 0.06) * intensity
        x, y, z = self._REST
        y -= 0.06 if pose.crouching else 0.0
        self.pivot.position = (x + bob * 0.4, y + abs(bob) * 0.5, z)
        self.pivot.rotation_x = _deg(self._REST_RX + bob * 1.0)
        self.pivot.rotation_y = 0.0
        self.pivot.rotation_z = _deg(self._REST_RZ)

        curve = _swing_curve(pose)
        if curve is not None:
            p, strength = curve
            if pose.swing == 'mine':
                # 抬手向画面中下方挥动，再落回身侧
                self.pivot.rotation_x = _deg(
                    self._REST_RX - 0.35 * strength
                    + 0.12 * math.sin(p * math.tau))
                self.pivot.rotation_y = _deg(-0.25 * strength)
                self.pivot.position = (x - 0.03 * strength,
                                       y + 0.04 * strength, z)
            else:   # place：向前推
                self.pivot.rotation_x = _deg(self._REST_RX - 0.45 * strength)
                self.pivot.position = (x - 0.05 * strength,
                                       y + 0.04 * strength, z + 0.04 * strength)

        # 抵消手臂俯仰/摆动，让手持方块相对镜头保持固定斜角，
        # 能同时看到顶面和两个侧面，贴图清晰可见。
        self.held.rotation = (
            -self.pivot.rotation_x - 22,
            -self.pivot.rotation_y + 28,
            -self.pivot.rotation_z,
        )

    def destroy(self):
        destroy(self.held)
        destroy(self.arm)
        destroy(self.pivot)
        destroy(self.root)
