"""方块材质：加载 MC 16x16 纹理，生成共享图集与 3D 物品网格。

- 世界网格和快捷栏/背包共用一张图集纹理，避免每种方块一个材质。
- 每个「方块状态变体」占图集一列，列内按 FACE_SLOTS 逐槽放贴图；
  贴图与变体全部来自 config/blocks.json 的声明（见 world/blocks.py）。
- 草方块顶面/侧面草边是灰度图，这里乘绿色滤镜。
"""

from PIL import Image
from ursina import Mesh, Texture

from . import config
from .blocks import (BLOCK_IDS, BLOCKS, DEFAULT_BLOCK_ID, FACE_SLOTS,
                     all_variants, block_boxes, is_slab, is_stairs,
                     textures_for)

TILE = 16
ATLAS_GRID_COLS = 128     # 图集每行最多放 128 个变体列，避免宽度超出 GPU 纹理上限
GRASS_TINT = (0.62, 1.10, 0.48)


class BlockMaterials:
    def __init__(self):
        # 当前资源包命名空间：'' = 自带默认包 worldbox
        namespace = config.SETTINGS.get('resource_pack') or 'worldbox'
        texture_dir = config.ROOT_DIR / 'assets' / namespace / 'blocks'
        if not texture_dir.is_dir():
            texture_dir = config.ROOT_DIR / 'assets' / 'worldbox' / 'blocks'
        self.texture_dir = texture_dir
        self.namespace = namespace
        self.block_ids = list(BLOCK_IDS)

        # 收集所有需要生成贴图的变体（基础方块 + 声明的状态变体）
        self.variant_textures = {}
        self.variant_keys = []
        for key, block_id, states in all_variants():
            if key in self.variant_textures:
                continue
            self.variant_textures[key] = (block_id,
                                          textures_for(block_id, states))
            self.variant_keys.append(key)

        count = max(1, len(self.variant_keys))
        cols = min(ATLAS_GRID_COLS, count)
        self._atlas_cols = cols
        rows = (count + cols - 1) // cols
        self.atlas = Image.new(
            'RGBA', (cols * TILE, rows * len(FACE_SLOTS) * TILE),
            (0, 0, 0, 0))
        self._tile_cache = {}
        self.uvs = {}
        for col, key in enumerate(self.variant_keys):
            self.uvs[key] = {}
            gx = (col % cols) * TILE
            gy = (col // cols) * (TILE * len(FACE_SLOTS))
            for row, slot in enumerate(FACE_SLOTS):
                tile = self._load_tile(key, slot)
                self.atlas.paste(tile, (gx, gy + row * TILE))
                self.uvs[key][slot] = self._uv(col, row)

        self.texture = Texture(self.atlas, filtering='nearest')
        self.item_meshes = {}
        for block_id in self.block_ids:
            self.item_meshes[block_id] = self._make_item_mesh(block_id)
        # 手持方块用完整六面体，不能用 UI 的 2D 图标网格（只有单面朝向，
        # 从背后看会被背面剔除，看起来像没有材质/看不见）
        self.held_meshes = {}
        for block_id in self.block_ids:
            self.held_meshes[block_id] = self._make_block_mesh(block_id)

    # ---------- 纹理加载 ----------
    def _load_tile(self, variant_key, slot):
        block_id, textures = self.variant_textures[variant_key]
        filename = textures.get(slot) or textures.get('side')
        rotate = False
        if filename and '@rot90' in filename:
            # 横放原木的某些面需要把竖向木纹转成横向，避免额外增加贴图文件
            filename, _, _ = filename.partition('@rot90')
            rotate = True
        if filename:
            cached = self._tile_cache.get(filename)
            if cached is not None or self._cache_file_tile(filename):
                cached = self._tile_cache[filename]
                image = cached.copy()
                stem = block_id.split(':')[-1].split('.')[0]
                if stem == 'grass' or stem.startswith('grass_'):
                    # 草方块以及由它派生的草楼梯等也要染绿顶面/草边
                    face = ('top' if slot == 'top'
                            else 'bottom' if slot == 'bottom' else 'side')
                    self._tint_grass(image, face)
                if rotate:
                    image = image.transpose(Image.Transpose.ROTATE_90)
                return image
        return self._fallback_tile(block_id)

    def _cache_file_tile(self, filename):
        """把磁盘上的 16x16 贴图读入缓存（同一贴图多个方块/槽位复用）。"""
        path = self.texture_dir / filename
        if not path.is_file() and config.BUNDLE_DIR is not None:
            # 打包安装包内直接附带的贴图（只读目录）也可直接读取
            bundled = config.BUNDLE_DIR / 'assets' / self.namespace / 'blocks' / filename
            if bundled.is_file():
                path = bundled
        if not path.is_file():
            return False
        try:
            image = Image.open(path).convert('RGBA')
            if image.size != (TILE, TILE):
                image = image.crop((0, 0, min(TILE, image.width),
                                    min(TILE, image.height)))
                if image.size != (TILE, TILE):
                    image = image.resize((TILE, TILE), Image.NEAREST)
            self._tile_cache[filename] = image
            return True
        except OSError:
            return False

    @staticmethod
    def _tint_grass(image, face):
        """顶面整张染绿；侧面只染顶部草边（排除棕色泥土）。"""
        pixels = image.load()
        for y in range(TILE):
            for x in range(TILE):
                r, g, b, a = pixels[x, y]
                if a == 0:
                    continue
                if face == 'top' or (face == 'side' and y < 5 and g >= r - 10):
                    pixels[x, y] = (
                        min(255, int(r * GRASS_TINT[0])),
                        min(255, int(g * GRASS_TINT[1])),
                        min(255, int(b * GRASS_TINT[2])),
                        a,
                    )

    @staticmethod
    def _fallback_tile(block_id):
        """材质文件缺失时，按 blocks.json 的颜色生成 16x16 噪声。"""
        base = BLOCKS.get(block_id, BLOCKS[DEFAULT_BLOCK_ID])['color']
        seed = sum(ord(char) for char in block_id)
        image = Image.new('RGBA', (TILE, TILE), (*base, 255))
        pixels = image.load()
        for y in range(TILE):
            for x in range(TILE):
                delta = ((x * 7 + y * 13 + seed) % 25) - 12
                pixels[x, y] = (
                    max(0, min(255, base[0] + delta)),
                    max(0, min(255, base[1] + delta)),
                    max(0, min(255, base[2] + delta)),
                    255,
                )
        return image

    def _uv(self, col, row):
        """图集里一格 tile 的 UV（内缩半像素，避免采样到相邻格）。"""
        width, height = self.atlas.size
        cols = getattr(self, '_atlas_cols', max(1, width // TILE))
        pad = 0.5
        px0 = (col % cols) * TILE
        py0 = ((col // cols) * len(FACE_SLOTS) + row) * TILE
        return (
            (px0 + pad) / width,
            1 - (py0 + TILE - pad) / height,
            (px0 + TILE - pad) / width,
            1 - (py0 + pad) / height,
        )

    # ---------- 3D 物品图标 ----------
    def _make_item_mesh(self, block_id):
        if is_stairs(block_id):
            return self._make_stairs_icon_mesh(block_id)
        uv_set = self.uvs[block_id]
        top_uv = uv_set['top']
        side_uv = uv_set['side']
        coordinates = (
            (-0.5, 0.25), (0.0, 0.5), (0.5, 0.25), (0.0, 0.0),      # 顶面
            (-0.5, 0.25), (0.0, 0.0), (0.0, -0.5), (-0.5, -0.25),   # 左面
            (0.5, 0.25), (0.0, 0.0), (0.0, -0.5), (0.5, -0.25),     # 右面
        )
        vertices = [(x, y, 0) for x, y in coordinates]
        if is_slab(block_id):
            # 半砖图标压扁一半高度
            vertices = [(x, y * 0.5, z) for x, y, z in vertices]
        triangles = (
            (0, 1, 2), (0, 2, 3),
            (4, 5, 6), (4, 6, 7),
            (8, 9, 10), (8, 10, 11),
        )
        u0, v0, u1, v1 = side_uv
        if is_slab(block_id):
            # 半砖只占下半格：侧面裁剪贴图下半，不是把整张贴图压扁
            v1 = v0 + (v1 - v0) * 0.5
        # 侧面是竖直平行四边形：两条竖直边对应贴图上下（v），
        # 两条斜边对应贴图左右（u），草边等才会水平位于侧面顶部
        left_uv = ((u0, v1), (u1, v1), (u1, v0), (u0, v0))
        # 右面从另一侧看，u 方向相反（前棱为 u0、后棱为 u1）
        right_uv = ((u1, v1), (u0, v1), (u0, v0), (u1, v0))
        uvs = self._quad_uv(top_uv) + list(left_uv) + list(right_uv)
        colors = []
        for factor in (1.0, 0.78, 0.6):   # 顶亮、左中、右暗
            colors.extend([(factor, factor, factor, 1.0)] * 4)
        return Mesh(vertices=vertices, triangles=triangles, uvs=uvs,
                    colors=colors, mode='triangle')

    # ---------- 手持 3D 方块 ----------
    def _make_block_mesh(self, block_id):
        """生成手持/展示用的六面立方体网格（半砖为一半高度、楼梯为 L 形）。"""
        if is_stairs(block_id):
            return self._make_stairs_solid_mesh(block_id)
        uv_set = self.uvs[block_id]
        slab = is_slab(block_id)
        h = 0.25 if slab else 0.5
        x0, x1 = -0.5, 0.5
        y0, y1 = -h, h
        z0, z1 = -0.5, 0.5
        faces = (
            ('top', 1.00,
             ((x0, y1, z0), (x0, y1, z1), (x1, y1, z1), (x1, y1, z0))),
            ('bottom', 0.45,
             ((x0, y0, z1), (x1, y0, z1), (x1, y0, z0), (x0, y0, z0))),
            ('+x', 0.80,
             ((x1, y0, z1), (x1, y1, z1), (x1, y1, z0), (x1, y0, z0))),
            ('-x', 0.80,
             ((x0, y0, z0), (x0, y1, z0), (x0, y1, z1), (x0, y0, z1))),
            ('+z', 0.70,
             ((x0, y0, z1), (x0, y1, z1), (x1, y1, z1), (x1, y0, z1))),
            ('-z', 0.70,
             ((x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z0))),
        )
        vertices, triangles, uvs, colors = [], [], [], []
        for key, shade, corners in faces:
            u0, v0, u1, v1 = uv_set.get(key) or uv_set['side']
            if slab and key not in ('top', 'bottom'):
                # 半砖只占下半格：侧面取贴图下半
                v1 = v0 + (v1 - v0) * 0.5
            start = len(vertices)
            for (vx, vy, vz), (uu, vv) in zip(
                    corners, ((u0, v0), (u0, v1), (u1, v1), (u1, v0))):
                vertices.append((vx, vy, vz))
                uvs.append((uu, vv))
                colors.append((shade, shade, shade, 1.0))
            triangles.extend(((start, start + 1, start + 2),
                              (start, start + 2, start + 3)))
        return Mesh(vertices=vertices, triangles=triangles, uvs=uvs,
                    colors=colors, mode='triangle')

    @staticmethod
    def _quad_uv(uv):
        u0, v0, u1, v1 = uv
        return [(u0, v0), (u0, v1), (u1, v1), (u1, v0)]

    # ---------- 楼梯展示几何 ----------
    @staticmethod
    def _stair_local_quads(facing='south'):
        """标准正放楼梯的局部暴露面：[(face_key, corners, shade), ...]。

        坐标在 [0,1]^3 局部空间；图标固定朝 south（低阶朝 -z 对着镜头），
        让玩家在背包/手上能直接看清台阶轮廓与立面。
        """
        st = {'facing': facing, 'half': 'bottom'}
        a_box, b_box = block_boxes('worldbox:stone_stairs.block', st, 0)
        if facing in ('east', 'west'):
            r_lo, r_hi = b_box[0], b_box[3]
        else:
            r_lo, r_hi = b_box[2], b_box[5]
        l_lo, l_hi = (0.0, 0.5) if r_lo > 0.0 else (0.5, 1.0)
        axis_x = facing in ('east', 'west')

        def h_corners(face_key, lo, hi, py):
            # lo..hi 为朝向轴区间，垂直轴铺满 [0,1]
            if axis_x:
                bx0, bx1, bz0, bz1 = lo, hi, 0.0, 1.0
            else:
                bx0, bx1, bz0, bz1 = 0.0, 1.0, lo, hi
            if face_key == 'top':
                return ((bx0, py, bz0), (bx0, py, bz1),
                        (bx1, py, bz1), (bx1, py, bz0))
            return ((bx0, py, bz1), (bx1, py, bz1),
                    (bx1, py, bz0), (bx0, py, bz0))

        quads = [
            ('bottom', h_corners('bottom', 0.0, 1.0, 0.0), 0.45),
            ('top', h_corners('top', l_lo, l_hi, 0.5), 1.00),
            ('top', ((b_box[0], b_box[4], b_box[2]),
                     (b_box[0], b_box[4], b_box[5]),
                     (b_box[3], b_box[4], b_box[5]),
                     (b_box[3], b_box[4], b_box[2])), 1.00),
        ]
        # 四个竖直面：按两个盒各自边界生成角点（含内部台阶立面）
        for box in (a_box, b_box):
            x0, y0, z0, x1, y1, z1 = box
            quads.extend((
                ('+x', ((x1, y0, z1), (x1, y1, z1), (x1, y1, z0), (x1, y0, z0)), 0.80),
                ('-x', ((x0, y0, z0), (x0, y1, z0), (x0, y1, z1), (x0, y0, z1)), 0.80),
                ('+z', ((x0, y0, z1), (x0, y1, z1), (x1, y1, z1), (x1, y0, z1)), 0.70),
                ('-z', ((x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z0)), 0.70),
            ))
        return quads

    def _stair_uvs(self, face_key, corners, uv_set):
        u0, v0, u1, v1 = uv_set.get(face_key) or uv_set['side']
        out = []
        for vx, vy, vz in corners:
            if face_key == 'top':
                fu, fv = vx, vz
            elif face_key == 'bottom':
                fu, fv = 1 - vz, vx
            elif face_key == '+x':
                fu, fv = 1 - vz, vy
            elif face_key == '-x':
                fu, fv = vz, vy
            elif face_key == '+z':
                fu, fv = vx, vy
            else:
                fu, fv = 1 - vx, vy
            out.append((u0 + (u1 - u0) * fu, v0 + (v1 - v0) * fv))
        return out

    def _make_stairs_icon_mesh(self, block_id):
        """把 L 形楼梯按与普通方块图标一致的等轴视角画成 2D 图标。

        与 _make_item_mesh 的方块图标共用同一视角（相机在 +x,+y,+z 一侧看向原点）：
        屏幕 x = (x - z) * 0.5，屏幕 y = -(x + z) * 0.25 + y * 0.5。
        朝向固定为 east：+z 面正好露出完整 L 形侧轮廓，顶面露出两级踏板。
        """
        uv_set = self.uvs[block_id]
        quads = self._stair_local_quads('east')
        visible = []
        for face_key, corners, shade in quads:
            if face_key in ('bottom', '-x', '-z'):
                continue          # 背离相机的背面不画，避免底面/背面透出来
            pts3 = [(x - 0.5, y - 0.5, z - 0.5) for x, y, z in corners]
            pts2 = [((x - z) * 0.5, -(x + z) * 0.25 + y * 0.5)
                    for x, y, z in pts3]
            depth = sum(x + y + z for x, y, z in pts3) / 4.0   # 越大越靠近相机
            uvs = self._stair_uvs(face_key, corners, uv_set)
            visible.append((depth, pts2, uvs, shade))
        visible.sort(key=lambda item: item[0])   # 远的先画（画家算法）

        vertices, triangles, uvs, colors = [], [], [], []
        for _depth, pts2, quad_uv, shade in visible:
            start = len(vertices)
            for (px, py), (uu, vv) in zip(pts2, quad_uv):
                vertices.append((px, py, 0))
                uvs.append((uu, vv))
                colors.append((shade, shade, shade, 1.0))
            triangles.extend(((start, start + 1, start + 2),
                              (start, start + 2, start + 3)))
        return Mesh(vertices=vertices, triangles=triangles, uvs=uvs,
                    colors=colors, mode='triangle')

    def _make_stairs_solid_mesh(self, block_id):
        """手持/第三人称展示用的 L 形实心楼梯网格（默认朝 north，居中于原点）。"""
        uv_set = self.uvs[block_id]
        quads = self._stair_local_quads('north')
        vertices, triangles, uvs, colors = [], [], [], []
        for face_key, corners, shade in quads:
            start = len(vertices)
            quad_uv = self._stair_uvs(face_key, corners, uv_set)
            for (lx, ly, lz), (uu, vv) in zip(corners, quad_uv):
                vertices.append((lx - 0.5, ly - 0.5, lz - 0.5))
                uvs.append((uu, vv))
                colors.append((shade, shade, shade, 1.0))
            triangles.extend(((start, start + 1, start + 2),
                              (start, start + 2, start + 3)))
        return Mesh(vertices=vertices, triangles=triangles, uvs=uvs,
                    colors=colors, mode='triangle')
