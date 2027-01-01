"""体素世界：方块数据、区块网格、射线与地面查询。

每格被分成上下两个 0.5 米的半层：
- 整块方块占满一格（下层，高度 1.0）
- 半砖只占半格（下层或上层，高度 0.5），ID 以 _slab 结尾
因此半砖可以叠成整格高度，也可以放在整块之上只露半格。
渲染、碰撞与支撑高度都按方块的实际高度计算。
"""

import math

from panda3d.core import TransparencyAttrib
from ursina import Entity, Mesh, color, destroy

from . import config
from .blocks import (BLOCKS, DEFAULT_BLOCK_ID, SLAB_HEIGHT, STAIR_AXIS,
                     STAIR_CCW, STAIR_DIRS, STAIR_OPPOSITE, block_boxes,
                     is_light_block, is_slab, is_stairs, normalize_states,
                     states_for, variant_key)

# 发光方块照亮邻近格子的半径（切比雪夫距离）；亮度随距离线性衰减
LIGHT_RADIUS = 3
GLOW_BOOST = (1.55, 1.48, 1.32)   # 发光面颜色增益（略偏暖）
from .components import BLOCK_STATE, ComponentStore
from .materials import BlockMaterials

SUPPORT_TOLERANCE = 0.05   # 脚部允许与支撑面相差的高度（米）
HALF = 0.5                  # 半层高度

# 侧面方向：(dx, dz, 明暗系数)
SIDE_DIRECTIONS = (
    (1, 0, 0.80),
    (-1, 0, 0.80),
    (0, 1, 0.70),
    (0, -1, 0.70),
)


class VoxelWorld:
    def __init__(self, save_data=None, defer_build=False):
        self.world_blocks = {}     # (x, y, z) -> 下层方块 id
        self.world_uppers = {}     # (x, y, z) -> 上层方块 id（半砖）
        self.world_edits = {}      # 玩家改动：(x, y, z) -> {'b', 't', 'c'}
        self.dirty_chunks = set()  # 待写回存档的区块 (cx, cz)
        self.components = ComponentStore()   # (x,y,z,layer) 上的可插拔数据组件
        self.chunk_blocks = {}     # (cx, cz) -> {(x, y, z), ...}
        self.chunk_meshes = {}     # (cx, cz) -> Entity
        self.glow_meshes = {}      # (cx, cz) -> 发光面 Entity（不随昼夜变暗）
        self.light_cells = set()   # 自发光方块位置 (x, y, z)
        self.chunks_per_axis = math.ceil(config.WORLD_SIZE / config.CHUNK_SIZE)
        self.block_tint = color.white
        self.materials = None
        if not defer_build:
            self.materials = BlockMaterials()
            self._fill_layers()
            self._apply_saved_edits(save_data)
            self._collect_light_cells()
            self.build_all()

    def iter_load(self, save_data, col_batch=16, chunk_batch=4):
        """分步构建世界（供加载页每帧推进）：逐步 yield (阶段文案键, 总进度 0..1)。

        与同步 __init__ 共用同一套填充、读档与区块网格方法，结果完全一致，
        只是把耗时工作拆成多帧小批执行，使主线程能实时重绘进度条。
        """
        self.materials = BlockMaterials()
        yield 'loading.stage.materials', 0.12

        layer_ids = self._layer_ids()
        cols = list(range(config.WORLD_SIZE))
        total_cols = max(1, len(cols))
        for start in range(0, len(cols), max(1, col_batch)):
            self._fill_columns(cols[start:start + col_batch], layer_ids)
            frac = min(len(cols), start + max(1, col_batch)) / total_cols
            yield 'loading.stage.terrain', 0.12 + 0.22 * frac

        self._apply_saved_edits(save_data)
        self._collect_light_cells()
        yield 'loading.stage.edits', 0.40

        coords = [(cx, cz) for cx in range(self.chunks_per_axis)
                  for cz in range(self.chunks_per_axis)]
        total_chunks = max(1, len(coords))
        step = max(1, chunk_batch)
        for start in range(0, len(coords), step):
            for cx, cz in coords[start:start + step]:
                self.rebuild_chunk(cx, cz)
            done = min(len(coords), start + step)
            yield 'loading.stage.chunks', 0.40 + 0.52 * (done / total_chunks)

    # ---------- 发光方块 ----------
    def _is_light_at(self, key):
        return (is_light_block(self.world_blocks.get(key))
                or is_light_block(self.world_uppers.get(key)))

    def _collect_light_cells(self):
        """扫描全部方块，建立自发光方块位置集合（含半砖/楼梯变种）。"""
        self.light_cells = {k for k, v in self.world_blocks.items()
                            if is_light_block(v)}
        self.light_cells |= {k for k, v in self.world_uppers.items()
                             if is_light_block(v)}

    # ---------- 数据 ----------
    def chunk_coord(self, x, z):
        return (x // config.CHUNK_SIZE, z // config.CHUNK_SIZE)

    # ---------- 数据组件 ----------
    def get_component(self, ctype, x, y, z, layer=0, default=None):
        return self.components.get(ctype, (x, y, z, layer), default)

    def set_component(self, ctype, x, y, z, layer=0, data=None):
        """写某格上的组件，并自动标记需要存档。

        以后加箱子/熔炉/红石等功能方块直接用这个，不用再给 VoxelWorld
        增加新字典；按类型批量遍历用 blocks_with_component()。
        """
        ok = self.components.set(ctype, (x, y, z, layer), data)
        if ok:
            self.record_edit(x, y, z)
        return ok

    def components_at(self, x, y, z, layer=0):
        return self.components.at_pos((x, y, z, layer))

    def blocks_with_component(self, ctype):
        """按组件类型批量遍历：((x, y, z, layer), data)。"""
        return self.components.all(ctype)

    def block_states(self, x, y, z, layer=0):
        return self.components.get(BLOCK_STATE, (x, y, z, layer))

    def add_block(self, x, y, z, block_id, layer=0, states=None):
        """放置方块：layer 0 = 下层，layer 1 = 上层（只放半砖）。

        states 是方块状态差异，只存非默认值（见 blocks.normalize_states）。
        """
        key = (x, y, z)
        if layer == 1:
            if not is_slab(block_id):
                return False
            self.world_uppers[key] = block_id
        else:
            self.world_blocks[key] = block_id
            if not is_slab(block_id):
                self.world_uppers.pop(key, None)   # 整块占满整格
        if self._is_light_at(key):
            self.light_cells.add(key)
        else:
            self.light_cells.discard(key)
        # 方块状态也是一种组件，空差异会自动从组件存储里移除
        self.components.set(BLOCK_STATE, (x, y, z, layer),
                            normalize_states(block_id, states))
        self.chunk_blocks.setdefault(self.chunk_coord(x, z), set()).add(key)
        return True

    def remove_block(self, x, y, z, layer=None):
        """移除方块；layer 为 None 时清空整格。"""
        key = (x, y, z)
        changed = False
        if layer is None:
            changed = self.world_blocks.pop(key, None) is not None
            changed = self.world_uppers.pop(key, None) is not None or changed
        elif layer == 1:
            changed = self.world_uppers.pop(key, None) is not None
        else:
            changed = self.world_blocks.pop(key, None) is not None
        # 不管是否真挖到方块都清理该位置组件，避免残留运行时数据
        for item in ((0, 1) if layer is None else (layer,)):
            self.components.remove_pos((x, y, z, item))
        if not self._is_light_at(key):
            self.light_cells.discard(key)
        return changed

    def can_place(self, x, y, z, layer, block_id):
        """目标位置能否放置。

        上层：下层必须是空的或半砖、上层为空，且只能放半砖。
        下层：下层必须为空；若上层已有半砖，只能再放半砖补成整格，
        放整块会吞掉上层，所以禁止。
        """
        key = (x, y, z)
        lower = self.world_blocks.get(key)
        upper = self.world_uppers.get(key)
        if layer == 1:
            if upper is not None or (lower is not None and not is_slab(lower)):
                return False
            return is_slab(block_id)
        if lower is not None:
            return False
        return upper is None or is_slab(block_id)

    def record_edit(self, x, y, z):
        """记录玩家改动（存档用）；该格的全部组件随方块一起落盘。"""
        key = (x, y, z)
        edit = {
            'b': self.world_blocks.get(key),
            't': self.world_uppers.get(key),
        }
        components = {}
        for layer in (0, 1):
            data = self.components.at_pos((x, y, z, layer))
            if data:
                components[str(layer)] = data
        if components:
            edit['c'] = components
        self.world_edits[key] = edit
        self.dirty_chunks.add(self.chunk_coord(x, z))

    def segments(self, x, y, z):
        """该格的实体竖直包络 [(y0, y1, block_id)]（楼梯返回整格包络供选择/挖掘用）。"""
        out = []
        lower = self.world_blocks.get((x, y, z))
        if lower is not None:
            out.append((y, y + (HALF if is_slab(lower) else 1.0), lower))
        upper = self.world_uppers.get((x, y, z))
        if upper is not None:
            out.append((y + HALF, y + 1.0, upper))
        return out

    def cell_boxes(self, x, y, z):
        """该格全部实心盒 [(x0,y0,z0, x1,y1,z1, layer, block_id), ...]（世界坐标）。

        半砖是半高盒，楼梯是「下半整板 + 高阶侧上半」两个盒，整块是一个整盒。
        碰撞、支撑与射线求交都基于这些真实盒，而不是整格外包络。
        """
        out = []
        for layer, bid in ((0, self.world_blocks.get((x, y, z))),
                           (1, self.world_uppers.get((x, y, z)))):
            if bid is None:
                continue
            st = self.components.get(BLOCK_STATE, (x, y, z, layer))
            for (lx0, ly0, lz0, lx1, ly1, lz1) in block_boxes(bid, st, layer):
                out.append((x + lx0, y + ly0, z + lz0,
                            x + lx1, y + ly1, z + lz1, layer, bid))
        return out

    def segment_at_height(self, x, y, z, hit_y):
        """命中高度落在哪一段实体上，返回 (y0, y1, block_id)；没有则 None。"""
        for segment in self.segments(x, y, z):
            if segment[0] - 1e-6 <= hit_y <= segment[1] + 1e-6:
                return segment
        return None

    def solid_run(self, x, y, z, hit_y):
        """命中高度所在的连续实体区间 (low, high)；没有则 None。

        两半砖组成整格时返回整格 [y, y+1]，供选择框按实际占据范围显示。
        """
        segments = self.segments(x, y, z)
        index = None
        for i, (y0, y1, _bid) in enumerate(segments):
            if y0 - 1e-6 <= hit_y <= y1 + 1e-6:
                index = i
                break
        if index is None:
            return None
        low, high = segments[index][0], segments[index][1]
        i = index - 1
        while i >= 0 and abs(segments[i][1] - low) < 1e-6:
            low = segments[i][0]
            i -= 1
        i = index + 1
        while i < len(segments) and abs(segments[i][0] - high) < 1e-6:
            high = segments[i][1]
            i += 1
        return low, high

    @staticmethod
    def _layer_ids():
        layer_ids = []
        for block_id, count in config.WORLD_LAYERS:
            layer_ids.extend([block_id if block_id in BLOCKS else DEFAULT_BLOCK_ID] * count)
        return layer_ids

    def _fill_columns(self, xs, layer_ids=None):
        if layer_ids is None:
            layer_ids = self._layer_ids()
        for x in xs:
            for z in range(config.WORLD_SIZE):
                for offset, block_id in enumerate(layer_ids):
                    self.add_block(x, config.MIN_BLOCK_Y + offset, z, block_id)

    def _fill_layers(self):
        """初始世界分层填充（顶层草方块顶面正好落在 y=0）。"""
        self._fill_columns(range(config.WORLD_SIZE))

    def _apply_saved_edits(self, save_data):
        """应用存档里的方块改动（坐标与 ID 都校验，损坏条目直接跳过）。"""
        if not save_data:
            return
        edits = save_data.get('blocks')
        if not isinstance(edits, dict):
            return
        for key, value in edits.items():
            try:
                x, y, z = (int(part) for part in str(key).split(','))
            except (TypeError, ValueError):
                continue
            if not (0 <= x < config.WORLD_SIZE and 0 <= z < config.WORLD_SIZE
                    and config.MIN_BLOCK_Y <= y < config.MAX_BLOCK_Y):
                continue
            saved_components = {}
            if isinstance(value, dict):
                lower = value.get('b')
                upper = value.get('t')
                raw = value.get('c')
                if isinstance(raw, dict):
                    saved_components = raw
                else:
                    # 兼容上一版把方块状态单独放在 's' 字段的存档
                    legacy = value.get('s')
                    if isinstance(legacy, dict):
                        saved_components = {
                            str(layer): {BLOCK_STATE: diff}
                            for layer, diff in legacy.items()
                        }
            elif value is None:
                lower = upper = None
            else:                      # 旧格式：只有下层
                lower, upper = value, None
            for block_id in (lower, upper):
                if block_id is not None and block_id not in BLOCKS:
                    lower = upper = None
                    saved_components = {}
                    break
            comps0 = saved_components.get('0')
            comps1 = saved_components.get('1')
            states0 = comps0.get(BLOCK_STATE) if isinstance(comps0, dict) else None
            states1 = comps1.get(BLOCK_STATE) if isinstance(comps1, dict) else None
            self.remove_block(x, y, z)
            if lower is not None:
                self.add_block(x, y, z, lower, layer=0, states=states0)
            if upper is not None and is_slab(upper):
                self.add_block(x, y, z, upper, layer=1, states=states1)
            # 恢复全部组件（add_block 已写入 state 组件，这里补齐其它类型）
            for layer_key, comps in saved_components.items():
                try:
                    layer = int(layer_key)
                except (TypeError, ValueError):
                    continue
                if layer in (0, 1):
                    self.components.restore_pos((x, y, z, layer), comps)
            self.record_edit(x, y, z)
        self._recompute_all_stair_shapes()

    # ---------- 楼梯转角 ----------
    def _stair_state_at(self, x, y, z):
        block_id = self.world_blocks.get((x, y, z))
        if not is_stairs(block_id):
            return None
        return block_id, states_for(
            block_id, self.components.get(BLOCK_STATE, (x, y, z, 0)))

    def _can_take_stair_shape(self, x, y, z, facing, half, direction):
        dx, dz = STAIR_DIRS[direction]
        neighbor = self._stair_state_at(x + dx, y, z + dz)
        if neighbor is None:
            return True
        other = neighbor[1]
        return (other.get('facing') != facing
                or other.get('half') != half)

    def compute_stair_shape(self, x, y, z, block_id, states):
        """按 MC 规则由前后相邻楼梯推导 shape（straight / inner_* / outer_*）。"""
        facing = states.get('facing', 'north')
        half = states.get('half', 'bottom')
        dx, dz = STAIR_DIRS[facing]
        front = self._stair_state_at(x + dx, y, z + dz)
        if (front is not None and front[1].get('half') == half
                and STAIR_AXIS.get(front[1].get('facing')) != STAIR_AXIS[facing]):
            front_facing = front[1].get('facing')
            if self._can_take_stair_shape(x, y, z, facing, half,
                                          STAIR_OPPOSITE[front_facing]):
                return ('outer_left' if front_facing == STAIR_CCW[facing]
                        else 'outer_right')
        dx, dz = STAIR_DIRS[STAIR_OPPOSITE[facing]]
        back = self._stair_state_at(x + dx, y, z + dz)
        if (back is not None and back[1].get('half') == half
                and STAIR_AXIS.get(back[1].get('facing')) != STAIR_AXIS[facing]):
            back_facing = back[1].get('facing')
            if self._can_take_stair_shape(x, y, z, facing, half, back_facing):
                return ('inner_left' if back_facing == STAIR_CCW[facing]
                        else 'inner_right')
        return 'straight'

    def _set_stair_shape(self, x, y, z, block_id, states, new_shape, record=True):
        updated = dict(states)
        updated['shape'] = new_shape
        self.components.set(BLOCK_STATE, (x, y, z, 0),
                            normalize_states(block_id, updated))
        if record:
            self.record_edit(x, y, z)

    def refresh_stair_shapes(self, x, y, z):
        """方块变更后重算同层 3×3 邻域楼梯的转角形状并重建受影响区块。"""
        changed_chunks = set()
        for ox in (-1, 0, 1):
            for oz in (-1, 0, 1):
                nx, nz = x + ox, z + oz
                if not (0 <= nx < config.WORLD_SIZE
                        and 0 <= nz < config.WORLD_SIZE):
                    continue
                info = self._stair_state_at(nx, y, nz)
                if info is None:
                    continue
                block_id, st = info
                new_shape = self.compute_stair_shape(nx, y, nz, block_id, st)
                if new_shape == st.get('shape', 'straight'):
                    continue
                self._set_stair_shape(nx, y, nz, block_id, st, new_shape)
                changed_chunks.add(self.chunk_coord(nx, nz))
        for cx, cz in changed_chunks:
            self.rebuild_chunk(cx, cz)
        return changed_chunks

    def _recompute_all_stair_shapes(self):
        """读档/快照后统一重算楼梯转角（旧存档没有 shape 时也能自动拼接）。"""
        for (x, y, z) in list(self.world_blocks):
            info = self._stair_state_at(x, y, z)
            if info is None:
                continue
            block_id, st = info
            new_shape = self.compute_stair_shape(x, y, z, block_id, st)
            if new_shape != st.get('shape', 'straight'):
                self._set_stair_shape(x, y, z, block_id, st, new_shape)

    # ---------- 网格 ----------
    def block_top(self, x, y, z):
        """该格最高的实体顶面；没有方块返回 None。"""
        segments = self.segments(x, y, z)
        return segments[-1][1] if segments else None

    def top_block_at(self, x, z):
        """该列最高的方块 (y, block_id)；空列返回 (None, None)。"""
        for y in range(config.MAX_BLOCK_Y - 1, config.MIN_BLOCK_Y - 1, -1):
            segments = self.segments(x, y, z)
            if segments:
                return y, segments[-1][2]
        return None, None

    def _covers_plane(self, x, y, z, plane):
        """该格是否有单个实心盒紧贴 plane 并完整覆盖整格水平面。

        必须按真实盒判断：楼梯/半砖不能用整格包络，否则倒置楼梯下方的方块
        顶面会被误剔除，从镂空处直接看穿地面。
        """
        for b in self.cell_boxes(x, y, z):
            touches = abs(b[1] - plane) < 1e-6 or abs(b[4] - plane) < 1e-6
            if (touches and b[0] <= x + 1e-6 and b[3] >= x + 1.0 - 1e-6
                    and b[2] <= z + 1e-6 and b[5] >= z + 1.0 - 1e-6):
                return True
        return False

    def _segment_blocked(self, nx, ny, nz, low, high, dx=0, dz=0):
        """相邻格紧贴共用面的实体盒是否遮住 [low, high] 竖直带（按全宽侧面计）。

        只看贴着共用面的盒，且楼梯内部的高阶盒不会越过格边界，
        避免相邻楼梯被当成整格而多遮掉邻居半个侧面。
        """
        boxes = self.cell_boxes(nx, ny, nz)
        for b in boxes:
            if dx == 1:
                touching = abs(b[0] - nx) < 1e-6
            elif dx == -1:
                touching = abs(b[3] - (nx + 1.0)) < 1e-6
            elif dz == 1:
                touching = abs(b[2] - nz) < 1e-6
            else:
                touching = abs(b[5] - (nz + 1.0)) < 1e-6
            if touching and b[1] <= low + 1e-6 and b[4] >= high - 1e-6:
                return True
        return False

    @staticmethod
    def _boxes_cover_face(boxes, normal, plane, bounds):
        """neighbor 侧（法线朝外）的盒子是否有某个盒完整覆盖面上矩形 bounds。"""
        axis = 0 if normal[0] else (1 if normal[1] else 2)
        others = [k for k in (0, 1, 2) if k != axis]
        for b in boxes:
            edge = b[axis] if normal[axis] > 0 else b[axis + 3]
            if abs(edge - plane) > 1e-6:
                continue
            if all(b[k] <= bounds[k] + 1e-6 and b[k + 3] >= bounds[k + 3] - 1e-6
                   for k in others):
                return True
        return False

    def build_chunk_mesh(self, cx, cz):
        """把一个区块里所有暴露面合并成一个 Mesh（顶点颜色 + 方块表颜色）。

        整块/半砖按 0.5 米段合并，楼梯按「整半板 + 高阶半块」绘制 L 形网格；
        侧面贴图按在 1 格内的局部 UV 区间裁剪，邻居遮挡按真实实体盒判断。

        发光方块及其光照半径内的格子单独输出一份发光网格（第二返回值）：
        该网格不参与昼夜调暗，夜里周围变暗时依然保持明亮。
        """
        vertices, triangles, colors, uvs = [], [], [], []
        g_vertices, g_triangles, g_colors, g_uvs = [], [], [], []
        # 收集影响本区块的发光格亮度（切比雪夫距离线性衰减）
        glow_bright = {}
        if self.light_cells:
            cx0, cz0 = cx * config.CHUNK_SIZE, cz * config.CHUNK_SIZE
            cx1, cz1 = cx0 + config.CHUNK_SIZE, cz0 + config.CHUNK_SIZE
            r = LIGHT_RADIUS
            for (lx, ly, lz) in self.light_cells:
                if not (cx0 - r <= lx < cx1 + r and cz0 - r <= lz < cz1 + r):
                    continue
                for dx in range(-r, r + 1):
                    for dy in range(-r, r + 1):
                        for dz in range(-r, r + 1):
                            d = max(abs(dx), abs(dy), abs(dz))
                            b = 1.0 - 0.75 * d / (r + 1)
                            key = (lx + dx, ly + dy, lz + dz)
                            if (cx0 <= key[0] < cx1 and cz0 <= key[2] < cz1
                                    and b > glow_bright.get(key, 0.0)):
                                glow_bright[key] = b
        for (x, y, z) in self.chunk_blocks.get((cx, cz), ()):
            segments = self.segments(x, y, z)
            if not segments:
                continue
            checker = 1.0 if (x + z) % 2 == 0 else 0.94   # 棋盘微调，方便看出 1 米格
            cell_bright = glow_bright.get((x, y, z))

            for (y0, y1, block_id) in segments:
                layer = 0 if abs(y0 - y) < 1e-6 else 1
                state_diff = self.components.get(BLOCK_STATE, (x, y, z, layer))
                state_key = variant_key(block_id, state_diff)
                uv_set = (self.materials.uvs.get(state_key)
                          or self.materials.uvs.get(block_id)
                          or self.materials.uvs[DEFAULT_BLOCK_ID])

                def add_face(corners, shade, face_key, v_frac=None, uv_coords=None):
                    if cell_bright is not None:
                        vs, ts, cs, us = (g_vertices, g_triangles,
                                          g_colors, g_uvs)
                    else:
                        vs, ts, cs, us = vertices, triangles, colors, uvs
                    start = len(vs)
                    factor = shade * checker
                    if cell_bright is not None:
                        factor *= cell_bright
                    u0, v0, u1, v1 = uv_set.get(face_key) or uv_set['side']
                    if uv_coords is not None:
                        face_uv = [(u0 + (u1 - u0) * fu, v0 + (v1 - v0) * fv)
                                   for fu, fv in uv_coords]
                    else:
                        if v_frac is not None:
                            # 按段在格内的高度比例裁剪贴图（半砖取下半），用比例而非
                            # 绝对 v，方向面换了贴图行也不会采样错位。
                            a, b = v_frac
                            full0, full1 = v0, v1
                            v0 = full0 + (full1 - full0) * a
                            v1 = full0 + (full1 - full0) * b
                        face_uv = ((u0, v0), (u0, v1), (u1, v1), (u1, v0))
                    for (vx, vy, vz), (uu, vv) in zip(corners, face_uv):
                        vs.append((vx, vy, vz))
                        cs.append((factor, factor, factor, 1.0))
                        us.append((uu, vv))
                    ts.extend(((start, start + 1, start + 2),
                               (start, start + 2, start + 3)))

                def emit_box_quad(face_key, bounds):
                    bx0, by0, bz0, bx1, by1, bz1 = bounds
                    if face_key == 'top':
                        corners = ((bx0, by1, bz0), (bx0, by1, bz1),
                                   (bx1, by1, bz1), (bx1, by1, bz0))
                        u_loc = lambda vx, vy, vz: (vx - x, vz - z)
                        shade = 1.00
                    elif face_key == 'bottom':
                        corners = ((bx0, by0, bz1), (bx1, by0, bz1),
                                   (bx1, by0, bz0), (bx0, by0, bz0))
                        u_loc = lambda vx, vy, vz: (1 - (vz - z), vx - x)
                        shade = 0.45
                    elif face_key == '+x':
                        corners = ((bx1, by0, bz1), (bx1, by1, bz1),
                                   (bx1, by1, bz0), (bx1, by0, bz0))
                        u_loc = lambda vx, vy, vz: (1 - (vz - z), vy - y)
                        shade = 0.80
                    elif face_key == '-x':
                        corners = ((bx0, by0, bz0), (bx0, by1, bz0),
                                   (bx0, by1, bz1), (bx0, by0, bz1))
                        u_loc = lambda vx, vy, vz: (vz - z, vy - y)
                        shade = 0.80
                    elif face_key == '+z':
                        corners = ((bx0, by0, bz1), (bx0, by1, bz1),
                                   (bx1, by1, bz1), (bx1, by0, bz1))
                        u_loc = lambda vx, vy, vz: (vx - x, vy - y)
                        shade = 0.70
                    else:  # -z
                        corners = ((bx1, by0, bz0), (bx1, by1, bz0),
                                   (bx0, by1, bz0), (bx0, by0, bz0))
                        u_loc = lambda vx, vy, vz: (1 - (vx - x), vy - y)
                        shade = 0.70
                    uv_coords = [u_loc(*c) for c in corners]
                    add_face(corners, shade, face_key, uv_coords=uv_coords)

                if is_stairs(block_id):
                    self._emit_stairs_faces(x, y, z, block_id, state_diff,
                                            emit_box_quad, uv_set)
                    continue

                # 顶面：被上方方块覆盖时不可见
                if not self._covers_plane(x, y + 1, z, y1):
                    add_face(((x, y1, z), (x, y1, z + 1),
                              (x + 1, y1, z + 1), (x + 1, y1, z)), 1.00, 'top')

                # 底面：下方方块顶面高于本格底部时不可见
                if y0 > config.MIN_BLOCK_Y and not self._covers_plane(x, y - 1, z, y0):
                    add_face(((x, y0, z + 1), (x + 1, y0, z + 1),
                              (x + 1, y0, z), (x, y0, z)), 0.45, 'bottom')

                # 侧面：按 0.5 细分，邻居完全遮住的段不画
                for (dx, dz, shade) in SIDE_DIRECTIONS:
                    direction = ('+x' if dx == 1 else '-x' if dx == -1
                                 else '+z' if dz == 1 else '-z')
                    low = y0
                    while low < y1 - 1e-6:
                        high = min(low + HALF, y1)
                        if not self._segment_blocked(x + dx, y, z + dz, low, high,
                                                     dx, dz):
                            if dx == 1:
                                corners = ((x + 1, low, z + 1), (x + 1, high, z + 1),
                                           (x + 1, high, z), (x + 1, low, z))
                            elif dx == -1:
                                corners = ((x, low, z), (x, high, z),
                                           (x, high, z + 1), (x, low, z + 1))
                            elif dz == 1:
                                corners = ((x, low, z + 1), (x, high, z + 1),
                                           (x + 1, high, z + 1), (x + 1, low, z + 1))
                            else:
                                corners = ((x + 1, low, z), (x + 1, high, z),
                                           (x, high, z), (x, low, z))
                            add_face(corners, shade, direction,
                                     v_frac=(low - y, high - y))
                        low = high

        glow = None
        if g_vertices:
            glow = Mesh(vertices=g_vertices, triangles=g_triangles,
                        colors=g_colors, uvs=g_uvs, mode='triangle')
        return (Mesh(vertices=vertices, triangles=triangles, colors=colors,
                     uvs=uvs, mode='triangle'), glow)

    def _emit_stairs_faces(self, x, y, z, block_id, state_diff, emit_quad, uv_set):
        """绘制单格楼梯的暴露面（直跑/内外转角、正放/倒置通用）。

        楼梯实心盒全部对齐 0.5 米子格，用 2×2×2 占位掩码逐子格面剔除：
        同格内部面不画，贴格边界的面按邻居真实实心盒遮挡，转角与直跑无缝拼接。
        """
        boxes = block_boxes(block_id, state_diff, 0)
        mask = set()
        for ix in (0, 1):
            for iy in (0, 1):
                for iz in (0, 1):
                    # 用局部格内坐标（0..1）与 block_boxes 的局部盒比较
                    cx = (ix + 0.5) * HALF
                    cy = (iy + 0.5) * HALF
                    cz = (iz + 0.5) * HALF
                    if any(b[0] <= cx <= b[3] and b[1] <= cy <= b[4]
                           and b[2] <= cz <= b[5] for b in boxes):
                        mask.add((ix, iy, iz))

        side_boxes = {
            '+x': self.cell_boxes(x + 1, y, z),
            '-x': self.cell_boxes(x - 1, y, z),
            '+z': self.cell_boxes(x, y, z + 1),
            '-z': self.cell_boxes(x, y, z - 1),
        }
        above_boxes = self.cell_boxes(x, y + 1, z)
        below_boxes = (self.cell_boxes(x, y - 1, z)
                       if y > config.MIN_BLOCK_Y else [])

        for (ix, iy, iz) in sorted(mask):
            bx0 = x + ix * HALF
            by0 = y + iy * HALF
            bz0 = z + iz * HALF
            bx1, by1, bz1 = bx0 + HALF, by0 + HALF, bz0 + HALF
            sub = (bx0, by0, bz0, bx1, by1, bz1)

            if iy == 0:
                if (ix, 1, iz) not in mask:
                    emit_quad('top', sub)
            elif not self._boxes_cover_face(
                    above_boxes, (0, 1, 0), y + 1.0,
                    (bx0, y + 1.0, bz0, bx1, y + 1.0, bz1)):
                emit_quad('top', sub)

            if iy == 1:
                if (ix, 0, iz) not in mask:
                    emit_quad('bottom', sub)
            elif y > config.MIN_BLOCK_Y and not self._boxes_cover_face(
                    below_boxes, (0, -1, 0), y,
                    (bx0, y, bz0, bx1, y, bz1)):
                emit_quad('bottom', sub)

            # +x
            if ix == 0:
                if (1, iy, iz) not in mask:
                    emit_quad('+x', sub)
            elif not self._boxes_cover_face(
                    side_boxes['+x'], (1, 0, 0), x + 1.0,
                    (x + 1.0, by0, bz0, x + 1.0, by1, bz1)):
                emit_quad('+x', sub)
            # -x
            if ix == 1:
                if (0, iy, iz) not in mask:
                    emit_quad('-x', sub)
            elif not self._boxes_cover_face(
                    side_boxes['-x'], (-1, 0, 0), x,
                    (x, by0, bz0, x, by1, bz1)):
                emit_quad('-x', sub)
            # +z
            if iz == 0:
                if (ix, iy, 1) not in mask:
                    emit_quad('+z', sub)
            elif not self._boxes_cover_face(
                    side_boxes['+z'], (0, 0, 1), z + 1.0,
                    (bx0, by0, z + 1.0, bx1, by1, z + 1.0)):
                emit_quad('+z', sub)
            # -z
            if iz == 1:
                if (ix, iy, 0) not in mask:
                    emit_quad('-z', sub)
            elif not self._boxes_cover_face(
                    side_boxes['-z'], (0, 0, -1), z,
                    (bx0, by0, z, bx1, by1, z)):
                emit_quad('-z', sub)

    def rebuild_chunk(self, cx, cz):
        """重建一个区块网格。

        复用已有的区块 Entity，只替换它的模型（Ursina 的 model setter 会先把旧
        模型节点从场景图摘下），不再反复销毁/创建 Entity。这样既能避免挖掘/
        放置时旧网格短暂残留，也消除了切换资源包时新旧两套网格同帧并存造成的
        闪烁。换模型后必须重新关闭背面剔除（set_two_sided），否则新模型会因绕
        序问题出现空洞；被替换下来的旧模型节点要 removeNode 释放，避免内存泄漏。
        """
        key = (cx, cz)
        mesh, glow_mesh = self.build_chunk_mesh(cx, cz)
        entity = self.chunk_meshes.get(key)
        if not mesh.vertices:
            # 没有任何暴露面：隐藏实体即可，不必销毁（避免反复建销闪烁）
            if entity is not None:
                entity.enabled = False
        else:
            old_model = entity.model if entity is not None else None
            if entity is None:
                entity = Entity(model=mesh, texture=self.materials.texture)
                entity.set_two_sided(True)   # 兜底：即使绕序偏差也不会出现空洞
                entity.color = self.block_tint
                self.chunk_meshes[key] = entity
            else:
                entity.model = mesh            # 旧模型被摘下
                entity.texture = self.materials.texture
                entity.set_two_sided(True)     # 换模型后重新关闭背面剔除
                entity.color = self.block_tint
            # 关键：Ursina 的 model setter 会把模型节点强制设为 M_dual 透明，
            # 导致 64 个巨大区块网格每帧按距离重新排序、进入透明渲染管线，
            # 互相穿插处出现闪烁。所有方块纹理都是不透明的，这里强制改回
            # 不透明（M_none），让它们走不透明管线、正确写深度，彻底消除闪烁。
            # 必须在 model 赋值之后执行（setter 会把它改回 M_dual）。
            entity.model.setTransparency(TransparencyAttrib.M_none)
            if old_model is not None:
                old_model.removeNode()         # 释放被替换下来的旧模型节点
            entity.enabled = True
        self._rebuild_glow_entity(key, glow_mesh)
    def _rebuild_glow_entity(self, key, glow_mesh):
        """管理区块的发光面实体：不随昼夜调暗，颜色略提亮呈发光感。"""
        entity = self.glow_meshes.get(key)
        if glow_mesh is None:
            if entity is not None:
                entity.enabled = False
            return
        old_model = entity.model if entity is not None else None
        if entity is None:
            entity = Entity(model=glow_mesh, texture=self.materials.texture)
            entity.set_two_sided(True)
            self.glow_meshes[key] = entity
        else:
            entity.model = glow_mesh
            entity.texture = self.materials.texture
            entity.set_two_sided(True)
        entity.model.setTransparency(TransparencyAttrib.M_none)
        entity.setColorScale(*GLOW_BOOST, 1.0)
        if old_model is not None:
            old_model.removeNode()
        entity.enabled = True

    def rebuild_around(self, x, z):
        """方块变化后重建所在区块；在区块边缘时连带重建相邻区块。"""
        cx, cz = self.chunk_coord(x, z)
        affected = {(cx, cz)}
        if x % config.CHUNK_SIZE == 0 and cx > 0:
            affected.add((cx - 1, cz))
        if x % config.CHUNK_SIZE == config.CHUNK_SIZE - 1 and cx < self.chunks_per_axis - 1:
            affected.add((cx + 1, cz))
        if z % config.CHUNK_SIZE == 0 and cz > 0:
            affected.add((cx, cz - 1))
        if z % config.CHUNK_SIZE == config.CHUNK_SIZE - 1 and cz < self.chunks_per_axis - 1:
            affected.add((cx, cz + 1))
        if any(k[0] == x and k[2] == z for k in self.light_cells):
            # 发光方块的光照影响半径超出邻格：影响到的区块全部重建
            half = (config.CHUNK_SIZE - 1 + LIGHT_RADIUS) // config.CHUNK_SIZE
            for dx in range(-half, half + 1):
                for dz in range(-half, half + 1):
                    ncx, ncz = cx + dx, cz + dz
                    if 0 <= ncx < self.chunks_per_axis and 0 <= ncz < self.chunks_per_axis:
                        affected.add((ncx, ncz))
        for _cx, _cz in affected:
            self.rebuild_chunk(_cx, _cz)

    def build_all(self):
        # 复用已有区块 Entity 直接换模型（rebuild_chunk 内处理），避免销毁重建时
        # 旧网格残留 / 资源包切换时新旧两套并存导致闪烁。首次构建时 chunk_meshes
        # 为空，rebuild_chunk 会创建新 Entity；切换资源包时则原地换模型。
        for cx in range(self.chunks_per_axis):
            for cz in range(self.chunks_per_axis):
                self.rebuild_chunk(cx, cz)
        print(f'[世界] 已生成 {len(self.chunk_meshes)} 个区块，'
              f'{len(self.world_blocks) + len(self.world_uppers)} 个方块')

    def set_tint(self, tint):
        """昼夜变化时统一乘到所有区块上（发光面实体除外，保持恒亮）。"""
        self.block_tint = tint
        for entity in self.chunk_meshes.values():
            entity.color = tint

    def destroy(self):
        """退出到主页面时销毁所有区块实体与运行时数据。"""
        for entity in list(self.chunk_meshes.values()):
            model = entity.model
            destroy(entity)
            if model is not None:
                model.removeNode()
        for entity in list(self.glow_meshes.values()):
            model = entity.model
            destroy(entity)
            if model is not None:
                model.removeNode()
        self.chunk_meshes.clear()
        self.glow_meshes.clear()
        self.light_cells.clear()
        self.chunk_blocks.clear()
        self.world_blocks.clear()
        self.world_uppers.clear()
        self.world_edits.clear()
        self.components = ComponentStore()

    # ---------- 查询 ----------
    @staticmethod
    def _ray_box(ox, oy, oz, dx, dy, dz, box, t_cell_in, t_cell_out, max_dist):
        """射线与单个实心盒求交：返回格内最近命中 (t_hit, normal)，未命中 None。"""
        tmin = -float('inf')
        tmax = float('inf')
        normal = (0, 0, 0)
        origins = (ox, oy, oz)
        dirs = (dx, dy, dz)
        for axis in range(3):
            o, d = origins[axis], dirs[axis]
            bmin, bmax = box[axis], box[axis + 3]
            if abs(d) < 1e-12:
                if o < bmin or o > bmax:
                    return None
                continue
            t1, t2 = (bmin - o) / d, (bmax - o) / d
            sign = -1 if d > 0 else 1
            if t1 > t2:
                t1, t2 = t2, t1
            if t1 > tmin:
                tmin = t1
                normal = tuple(sign if i == axis else 0 for i in range(3))
            if t2 < tmax:
                tmax = t2
            if tmin > tmax:
                return None
        start = max(tmin, t_cell_in, 0.0)
        end = min(tmax, t_cell_out)
        if end < start - 1e-6 or start > max_dist:
            return None
        if normal == (0, 0, 0):
            # 起点在盒内部（如准星贴墙）：按迎面法线兜底
            normal = (0, 1, 0)
        return start, normal

    def raycast(self, origin, direction, max_distance):
        """体素 DDA + 格内真实盒求交：返回 (命中格坐标, 命中面法线, 命中高度)。

        半砖与楼梯（含台阶立面、高阶顶面、倒置底面）按真实几何面命中，
        hit_y 为命中的真实表面高度，供放置层级与高度判断使用。
        """
        length = math.sqrt(direction[0] ** 2 + direction[1] ** 2 + direction[2] ** 2)
        if length == 0:
            return None
        dx, dy, dz = direction[0] / length, direction[1] / length, direction[2] / length
        ox, oy, oz = origin[0], origin[1], origin[2]

        x, y, z = math.floor(ox), math.floor(oy), math.floor(oz)
        step_x = 1 if dx > 0 else -1
        step_y = 1 if dy > 0 else -1
        step_z = 1 if dz > 0 else -1

        inf = float('inf')
        t_delta_x = abs(1.0 / dx) if dx else inf
        t_delta_y = abs(1.0 / dy) if dy else inf
        t_delta_z = abs(1.0 / dz) if dz else inf
        t_max_x = ((x + 1 - ox) / dx) if dx > 0 else (((x - ox) / dx) if dx < 0 else inf)
        t_max_y = ((y + 1 - oy) / dy) if dy > 0 else (((y - oy) / dy) if dy < 0 else inf)
        t_max_z = ((z + 1 - oz) / dz) if dz > 0 else (((z - oz) / dz) if dz < 0 else inf)

        t_enter = 0.0
        t_exit = min(t_max_x, t_max_y, t_max_z)
        for _ in range(128):
            if t_enter > max_distance:
                break
            best = None
            for b in self.cell_boxes(x, y, z):
                hit = self._ray_box(ox, oy, oz, dx, dy, dz, b,
                                    t_enter, t_exit, max_distance)
                if hit is not None and (best is None or hit[0] < best[0]):
                    best = hit
            if best is not None:
                t_hit, face_normal = best
                return (x, y, z), face_normal, oy + dy * t_hit
            if t_max_x < t_max_y and t_max_x < t_max_z:
                x += step_x
                t_enter, t_exit = t_max_x, t_max_x + t_delta_x
                t_max_x += t_delta_x
            elif t_max_y < t_max_z:
                y += step_y
                t_enter, t_exit = t_max_y, t_max_y + t_delta_y
                t_max_y += t_delta_y
            else:
                z += step_z
                t_enter, t_exit = t_max_z, t_max_z + t_delta_z
                t_max_z += t_delta_z
        return None

    @staticmethod
    def columns(x, z, radius, strict=False):
        """玩家 AABB 覆盖到的所有方块列。

        strict 用于阻挡检测：排除只与 AABB 边界相切的列，否则贴着
        方块边缘走会被误判成撞墙。支撑检测保持宽容，站在边缘不会掉。
        """
        eps = 1e-6 if strict else 0.0
        for cx in range(math.floor(x - radius + eps),
                        math.floor(x + radius - eps) + 1):
            for cz in range(math.floor(z - radius + eps),
                            math.floor(z + radius - eps) + 1):
                yield cx, cz

    def ground_height_at(self, x, z, feet_y=None):
        """单列的支撑面高度（半砖顶面为 y+0.5）。

        传 feet_y 时只返回脚部附近（+SUPPORT_TOLERANCE）的实体顶面，
        这样站在悬空方块（如 2 格高的洞顶）下面时不会被吸附到洞顶上；
        不传时返回整列最高顶面，供地图/出生点使用。
        """
        ix, iz = math.floor(x), math.floor(z)
        if feet_y is None:
            for y in range(config.MAX_BLOCK_Y - 1, config.MIN_BLOCK_Y - 1, -1):
                segments = self.segments(ix, y, iz)
                if segments:
                    return segments[-1][1]
            return config.FALL_LIMIT_Y
        top = min(config.MAX_BLOCK_Y - 1,
                  math.floor(feet_y + SUPPORT_TOLERANCE))
        limit = feet_y + SUPPORT_TOLERANCE
        for y in range(top, config.MIN_BLOCK_Y - 1, -1):
            best_y = None
            for b in self.cell_boxes(ix, y, iz):
                if not (b[0] - 1e-6 <= x <= b[3] + 1e-6
                        and b[2] - 1e-6 <= z <= b[5] + 1e-6):
                    continue
                if b[4] <= limit and (best_y is None or b[4] > best_y):
                    best_y = b[4]
            if best_y is not None:
                return best_y
        return config.FALL_LIMIT_Y

    def support_height_at(self, x, z, feet_y, radius):
        """玩家碰撞体积（AABB 足迹）覆盖的实心盒中可支撑的最高顶面。

        按真实盒（半砖/楼梯高低台）计算：站在楼梯低阶上是 y+0.5，
        踩到高阶一侧则是 y+1.0，不会悬空或陷进台阶。
        """
        if radius <= 0:
            return self.ground_height_at(x, z, feet_y)
        limit = feet_y + SUPPORT_TOLERANCE
        cols = list(self.columns(x, z, radius))
        top = min(config.MAX_BLOCK_Y - 1, math.floor(limit))
        for cy in range(top, config.MIN_BLOCK_Y - 1, -1):
            best_y = None
            for cx, cz in cols:
                for b in self.cell_boxes(cx, cy, cz):
                    if b[4] > limit:
                        continue
                    if (b[0] < x + radius and b[3] > x - radius
                            and b[2] < z + radius and b[5] > z - radius):
                        if best_y is None or b[4] > best_y:
                            best_y = b[4]
            if best_y is not None:
                return best_y
        return config.FALL_LIMIT_Y

    def body_overlap_top(self, x, z, feet_y, height, radius):
        """AABB 范围内与身体竖直区间重叠的实心盒里最高的顶面；没有则 None。

        脚下的盒（顶面不高于脚部）不算重叠，因此站在半砖或楼梯低阶上
        不会被自身脚下的台阶挡住。
        """
        bottom_limit = math.floor(feet_y + 0.001)
        top_limit = math.ceil(feet_y + height - 0.001)
        eps = 1e-6
        highest = None
        for cx, cz in self.columns(x, z, radius, strict=True):
            for cy in range(bottom_limit, top_limit + 1):
                for b in self.cell_boxes(cx, cy, cz):
                    if not (b[0] < x + radius - eps and b[3] > x - radius + eps
                            and b[2] < z + radius - eps and b[5] > z - radius + eps):
                        continue
                    if b[4] <= feet_y + SUPPORT_TOLERANCE:
                        continue                   # 已经踩在脚下的盒
                    if b[1] >= feet_y + height - SUPPORT_TOLERANCE:
                        continue                   # 高过头顶，不算撞到
                    if highest is None or b[4] > highest:
                        highest = b[4]
        return highest
