"""玩家模型：按 Minecraft 基础体型比例的纯色方块人（不含 3D 皮肤外层）。

模型由头、躯干、左右臂、左右腿 6 个部件组成，像素尺寸按 32 格身高换算到
config.PLAYER_HEIGHT；贴图是运行时生成的 16x16 纯色图，不使用任何外部皮肤
图片。由 PlayerModel.update() 同步位置、朝向、行走摆动与潜行姿态，并提供
第三人称相机定位。
"""

import math

from PIL import Image
from panda3d.core import TransparencyAttrib
from ursina import Entity, Texture, Vec3, camera, destroy

from . import config

# MC 基础体型（单位：像素）：头 8x8x8、躯干 8x12x4、手臂/腿 4x12x4
_UNIT = config.PLAYER_HEIGHT / 32.0
_HEAD = (8 * _UNIT, 8 * _UNIT, 8 * _UNIT)
_BODY = (8 * _UNIT, 12 * _UNIT, 4 * _UNIT)
_ARM = (4 * _UNIT, 12 * _UNIT, 4 * _UNIT)
_LEG = (4 * _UNIT, 12 * _UNIT, 4 * _UNIT)
_LEG_TOP = 12 * _UNIT
_SHOULDER_Y = 24 * _UNIT
_ARM_X = 6 * _UNIT
_LEG_X = 2 * _UNIT

# 默认纯色皮肤：头 / 躯干 / 左右臂 / 左右腿，RGB 0~255，无面部或服装细节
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
_TEXTURES = {}


def _solid_texture(rgb):
    """按部件颜色生成 16x16 纯色贴图；同色复用同一 Texture。"""
    texture = _TEXTURES.get(rgb)
    if texture is None:
        image = Image.new('RGBA', (16, 16), (*rgb, 255))
        texture = Texture(image, filtering='nearest')
        _TEXTURES[rgb] = texture
    return texture


def _part(parent, size, position, rgb):
    entity = Entity(parent=parent, model='cube', scale=size,
                    position=position, texture=_solid_texture(rgb))
    # 与区块网格一致：model setter 会强制 M_dual，纯色不透明部件改回不透明管线
    entity.model.setTransparency(TransparencyAttrib.M_none)
    return entity


class PlayerModel:
    def __init__(self, skin_id=None):
        self.root = Entity(enabled=False)
        self._parts = []

        # 上半身（躯干、头、双臂）作为一组，潜行时整体下移
        self.upper = Entity(parent=self.root)
        self.body = _part(self.upper, _BODY,
                          (0, _LEG_TOP + _BODY[1] / 2, 0), (0, 0, 0))

        self.head_pivot = Entity(parent=self.upper, y=_SHOULDER_Y)
        self.head = _part(self.head_pivot, _HEAD, (0, _HEAD[1] / 2, 0), (0, 0, 0))

        self.arm_l_pivot = Entity(parent=self.upper, x=-_ARM_X, y=_SHOULDER_Y)
        self.arm_l = _part(self.arm_l_pivot, _ARM, (0, -_ARM[1] / 2, 0), (0, 0, 0))

        self.arm_r_pivot = Entity(parent=self.upper, x=_ARM_X, y=_SHOULDER_Y)
        self.arm_r = _part(self.arm_r_pivot, _ARM, (0, -_ARM[1] / 2, 0), (0, 0, 0))

        self.leg_l_pivot = Entity(parent=self.root, x=-_LEG_X, y=_LEG_TOP)
        self.leg_l = _part(self.leg_l_pivot, _LEG, (0, -_LEG[1] / 2, 0), (0, 0, 0))

        self.leg_r_pivot = Entity(parent=self.root, x=_LEG_X, y=_LEG_TOP)
        self.leg_r = _part(self.leg_r_pivot, _LEG, (0, -_LEG[1] / 2, 0), (0, 0, 0))

        self._parts = (self.head, self.body, self.arm_l, self.arm_r,
                       self.leg_l, self.leg_r)
        self.skin = None
        self.set_skin(skin_id)

    def set_skin(self, skin_id):
        """切换默认纯色皮肤；未知 id 回退第一套。"""
        skin_id = skin_id if skin_id in SKINS else SKIN_IDS[0]
        self.skin = skin_id
        for part, rgb in zip(self._parts, SKINS[skin_id]):
            part.texture = _solid_texture(rgb)

    def set_tint(self, tint):
        """跟随昼夜亮度调整模型明暗（贴图为纯色，直接乘 tint）。"""
        for part in self._parts:
            part.color = tint

    def update(self, player, dt, visible=False):
        """把模型同步到玩家位置、朝向、步行动画与潜行姿态。"""
        self.root.enabled = visible
        if not visible:
            return
        self.root.position = player.pos
        self.root.rotation_y = player.yaw
        self.head_pivot.rotation_x = player.pitch

        # 潜行时上半身下移，接近 MC 的弯腰姿态
        target_dip = -0.30 if player.crouching else 0.0
        self.upper.y += (target_dip - self.upper.y) * min(1.0, dt * 12)

        intensity = min(1.0, player.current_speed / config.WALK_SPEED)
        if player.crouching:
            intensity *= 0.5
        swing = math.sin(player.bob_phase) * 0.65 * intensity
        self.arm_l_pivot.rotation_x = swing
        self.arm_r_pivot.rotation_x = -swing
        self.leg_l_pivot.rotation_x = -swing
        self.leg_r_pivot.rotation_x = swing

    def update_camera(self, player, world, distance=4.0):
        """第三人称相机放到玩家身后，遇方块时拉近避免穿墙。"""
        yaw = math.radians(player.yaw)
        pitch = math.radians(player.pitch)
        forward = Vec3(math.sin(yaw) * math.cos(pitch), math.sin(pitch),
                       math.cos(yaw) * math.cos(pitch))
        back = Vec3(-forward.x, -forward.y, -forward.z)
        eye = Vec3(player.pos.x, player.pos.y + player.current_eye, player.pos.z)

        dist = distance
        hit = world.raycast(eye, back, distance)
        if hit is not None:
            dist = max(0.8, min(distance, (Vec3(*hit[0]) - eye).length() - 0.3))
        camera.position = eye + back * dist

    def destroy(self):
        # Ursina 的 destroy 不递归子节点，需逐个销毁
        for entity in list(self.root.children):
            destroy(entity)
        destroy(self.root)
