"""分类背包数据模型：按物品类型分桶存储，独立容量与增/删/移/查接口。

与渲染/引擎无关，便于单独测试。存储桶按 item 类型固定归属（category_of），
保证“楼梯桶里只放楼梯”这类分类约束在任意移动/添加操作后仍然成立。
快捷栏是独立于存储桶的 9 格装备位（可放任意类型），通过 move_item 与存储桶互移。
"""

import colorsys

from . import config, i18n
from .blocks import BLOCK_IDS, BLOCK_NAMES, BLOCKS, is_slab, is_stairs

CATEGORIES = ('stairs', 'slabs', 'wood', 'stone', 'colorful', 'metal', 'natural')
FILTER_ALL = 'all'
SORT_MODES = ('default', 'type', 'name', 'color')

DEFAULT_CAPACITIES = {
    'stairs': 128,    # 当前 102 种，留出扩展余量
    'slabs': 128,     # 当前 106 种
    'wood': 72,
    'stone': 108,
    'colorful': 72,
    'metal': 48,
    'natural': 48,
}

_METAL_EXACT = {
    'coal_block', 'iron_block', 'gold_block', 'diamond_block', 'emerald_block',
    'lapis_block', 'redstone_block', 'netherite_block',
}
_NATURAL_EXACT = {
    'grass', 'dirt', 'coarse_dirt', 'podzol', 'mycelium', 'netherrack', 'mud',
    'clay', 'obsidian', 'bedrock', 'end_stone', 'glowstone', 'shroomlight',
    'sea_lantern', 'amethyst_block', 'crying_obsidian', 'packed_ice', 'blue_ice',
}
_CAT_RANK = {cat: i for i, cat in enumerate(CATEGORIES)}


def stem_of(block_id):
    return str(block_id).split(':')[-1].split('.')[0]


def category_of(block_id):
    """方块所属的物品类型存储分类；未知 ID 返回 None。"""
    if block_id not in BLOCKS:
        return None
    if is_stairs(block_id):
        return 'stairs'
    if is_slab(block_id):
        return 'slabs'
    s = stem_of(block_id)
    if (s.endswith(('_log', '_stem', '_hyphae', '_planks'))
            or s in ('bamboo_block', 'stripped_bamboo_block', 'bamboo_mosaic')):
        return 'wood'
    if 'copper' in s or s in _METAL_EXACT:
        return 'metal'
    if s.endswith(('_wool', '_concrete', '_terracotta')) or s == 'terracotta':
        return 'colorful'
    if s in _NATURAL_EXACT:
        return 'natural'
    return 'stone'


def _color_key(block_id):
    r, g, b = BLOCKS[block_id]['color']
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    return (round(h, 3), round(s, 3), round(v, 3), block_id)


class CategorizedInventory:
    """槽位式分类背包：每桶固定容量槽位列表，空槽为 None。"""

    def __init__(self, items=None, capacities=None, hotbar=None):
        self.capacities = dict(DEFAULT_CAPACITIES)
        if isinstance(capacities, dict):
            for cat, cap in capacities.items():
                if (cat in DEFAULT_CAPACITIES and isinstance(cap, int)
                        and not isinstance(cap, bool) and 0 <= cap <= 100000):
                    self.capacities[cat] = cap
        self.buckets = {cat: [None] * self.capacities[cat] for cat in CATEGORIES}
        source = list(BLOCK_IDS) if items is None else list(items)
        for block_id in source:
            self.add_item(block_id)
        if hotbar is None:
            self.hotbar = [BLOCK_IDS[i] if i < len(BLOCK_IDS) else None
                           for i in range(config.HOTBAR_SLOTS)]
        else:
            clean = [x if isinstance(x, str) and x in BLOCKS else None
                     for x in list(hotbar)[:config.HOTBAR_SLOTS]]
            clean += [None] * (config.HOTBAR_SLOTS - len(clean))
            self.hotbar = clean

    @staticmethod
    def buckets_keys():
        return CATEGORIES

    # ---------- 位置与容量 ----------
    @staticmethod
    def _is_loc(loc):
        return ((isinstance(loc, tuple) and len(loc) == 3 and loc[0] == 'inv')
                or (isinstance(loc, tuple) and len(loc) == 2 and loc[0] == 'hotbar'))

    def _bucket_slot(self, loc):
        if not self._is_loc(loc):
            return None
        if loc[0] == 'hotbar':
            idx = loc[1]
            if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(self.hotbar):
                return self.hotbar, idx, None
            return None
        cat, idx = loc[1], loc[2]
        bucket = self.buckets.get(cat)
        if (bucket is not None and isinstance(idx, int) and not isinstance(idx, bool)
                and 0 <= idx < len(bucket)):
            return bucket, idx, cat
        return None

    def peek(self, loc):
        slot = self._bucket_slot(loc)
        return slot[0][slot[1]] if slot else None

    def used(self, category):
        bucket = self.buckets.get(category)
        return sum(1 for x in bucket if x is not None) if bucket is not None else 0

    def usage_map(self):
        return {cat: (self.used(cat), self.capacities[cat]) for cat in CATEGORIES}

    def total_usage(self):
        used = sum(self.used(cat) for cat in CATEGORIES)
        cap = sum(self.capacities[cat] for cat in CATEGORIES)
        return used, cap

    # ---------- 增 / 删 ----------
    def add_item(self, block_id, category=None):
        """向自然分类添加一个物品；返回 (ok, reason, slot_index)。

        reason: None / 'invalid' / 'full' / 'duplicate' / 'wrong_category'。
        同分类内同一 block_id 不重复存放（容量按不同物品类型计数）。
        """
        cat = category_of(block_id)
        if cat is None:
            return False, 'invalid', None
        if category is not None and category != cat:
            return False, 'wrong_category', None
        bucket = self.buckets[cat]
        if block_id in bucket:
            return False, 'duplicate', None
        for i, value in enumerate(bucket):
            if value is None:
                bucket[i] = block_id
                return True, None, i
        return False, 'full', None

    def remove_item(self, block_id):
        """按 ID 从存储桶移除第一个匹配项；成功返回 True。"""
        cat = category_of(block_id)
        bucket = self.buckets.get(cat)
        if bucket is None or block_id not in bucket:
            return False
        bucket[bucket.index(block_id)] = None
        return True

    def take(self, loc):
        """取走指定槽位上的物品（槽位置 None），返回物品 ID 或 None。"""
        slot = self._bucket_slot(loc)
        if not slot:
            return None
        item = slot[0][slot[1]]
        slot[0][slot[1]] = None
        return item

    def put(self, loc, item):
        """把 item 放到指定槽位，返回 (ok, displaced_item, reason)。

        若槽位原本有物品则返回被替换下来的物品（供光标交换）；失败时不做任何修改。
        """
        if item not in BLOCKS:
            return False, None, 'invalid'
        slot = self._bucket_slot(loc)
        if not slot:
            return False, None, 'invalid'
        container, index, cat = slot
        if cat is not None:
            if category_of(item) != cat:
                return False, None, 'wrong_category'
            old = container[index]
            if old == item:
                return True, None, None
            # 同桶其他槽位已有该 ID 则拒绝（防重复）
            if any(v == item for k, v in enumerate(container) if k != index):
                return False, None, 'duplicate'
        else:
            old = container[index]
        container[index] = item
        return True, old, None

    # ---------- 移动 ----------
    def move_item(self, src, dst):
        """把 src 槽位物品移到 dst（与 dst 原有物品交换/互换），原子执行。

        跨存储桶移动仅允许物品归入其自然类型桶；存储桶内或快捷栏内可自由移动/交换。
        返回 (ok, reason)；失败时两侧槽位保持原样。
        """
        src_slot = self._bucket_slot(src)
        dst_slot = self._bucket_slot(dst)
        if not src_slot or not dst_slot:
            return False, 'invalid'
        a = self.peek(src)
        b = self.peek(dst)
        if a is None:
            return False, 'empty'
        src_cont, src_i, src_cat = src_slot
        dst_cont, dst_i, dst_cat = dst_slot
        if src_cont is dst_cont and src_i == dst_i:
            return True, None
        # 校验交换后 dst 桶与 src 桶都不混类、不产生同桶重复 ID
        if dst_cat is not None:
            if category_of(a) != dst_cat:
                return False, 'wrong_category'
            skip_dst = {dst_i, src_i} if src_cont is dst_cont else {dst_i}
            if any(v == a for k, v in enumerate(dst_cont) if k not in skip_dst):
                return False, 'duplicate'
        if src_cat is not None and b is not None:
            if category_of(b) != src_cat:
                return False, 'wrong_category'
            skip_src = {src_i, dst_i} if src_cont is dst_cont else {src_i}
            if any(v == b for k, v in enumerate(src_cont) if k not in skip_src):
                return False, 'duplicate'
        dst_cont[dst_i] = a
        src_cont[src_i] = b
        return True, None

    def return_item(self, item, origin=None):
        """把光标/外部物品收回背包（优先回原槽，其次分类空槽），尽量避免物品丢失。"""
        if item not in BLOCKS:
            return False
        if origin is not None and self.peek(origin) is None:
            ok, _old, _r = self.put(origin, item)
            if ok:
                return True
        ok, reason, _slot = self.add_item(item)
        if ok or reason == 'duplicate':
            return True
        if origin is not None:
            ok2, _old, _r = self.put(origin, item)
            if ok2:
                return True
        for i in range(len(self.hotbar)):
            if self.hotbar[i] is None:
                self.hotbar[i] = item
                return True
        return False

    # ---------- 查询 / 筛选 / 排序 ----------
    def _matches(self, block_id, needle):
        if not needle:
            return True
        name = i18n.block_name(block_id, BLOCK_NAMES.get(block_id, block_id))
        english = BLOCK_NAMES.get(block_id, '')
        n = needle.lower()
        return n in name.lower() or n in english.lower() or n in block_id.lower()

    @staticmethod
    def _sort_records(records, sort):
        if sort == 'name':
            key = lambda r: (i18n.block_name(r['id'], BLOCK_NAMES.get(r['id'], r['id'])),
                             r['id'])
        elif sort == 'color':
            key = lambda r: _color_key(r['id'])
        elif sort == 'type':
            key = lambda r: (_CAT_RANK.get(r['category'], 99), r['category'], r['id'])
        else:  # default：存储位置顺序（分类视图即槽位顺序）
            key = lambda r: (_CAT_RANK.get(r['category'], 99), r['index'])
        return sorted(records, key=key)

    def query(self, text='', category=FILTER_ALL, sort='default', include_hotbar=False):
        """查询存储桶物品，返回 [{'id','category','index','loc'}...] 记录列表。"""
        cats = CATEGORIES if category == FILTER_ALL else (
            (category,) if category in self.buckets else ())
        records = []
        for cat in cats:
            for idx, item in enumerate(self.buckets[cat]):
                if item is not None and self._matches(item, text.strip()):
                    records.append({'id': item, 'category': cat, 'index': idx,
                                    'source': 'inv', 'loc': ('inv', cat, idx)})
        if include_hotbar:
            for idx, item in enumerate(self.hotbar):
                if item is not None and self._matches(item, text.strip()):
                    records.append({'id': item, 'category': category_of(item),
                                    'index': idx, 'source': 'hotbar',
                                    'loc': ('hotbar', idx)})
        return self._sort_records(records, sort)

    def query_library(self, text='', category=FILTER_ALL, sort='default'):
        """查询创造物品目录（全部 BLOCK_IDS），用于“添加物品”来源列表。"""
        cats = CATEGORIES if category == FILTER_ALL else (
            (category,) if category in self.buckets else ())
        records = []
        for bid in BLOCK_IDS:
            cat = category_of(bid)
            if cat in cats and self._matches(bid, text.strip()):
                records.append({'id': bid, 'category': cat, 'index': 0,
                                'source': 'library', 'loc': None})
        # default 排序在物品库中保持 BLOCK_IDS 稳定顺序
        if sort == 'default':
            order = {bid: i for i, bid in enumerate(BLOCK_IDS)}
            return sorted(records, key=lambda r: order[r['id']])
        return self._sort_records(records, sort)

    def stored_ids(self):
        """所有存储桶中非空物品 ID 列表（兼容旧 ui.inventory 扁平读取）。"""
        return [x for cat in CATEGORIES for x in self.buckets[cat] if x is not None]

    def summary(self):
        """按分类生成可输出的容量与数量说明文本。"""
        lines = []
        for cat in CATEGORIES:
            used, cap = self.used(cat), self.capacities[cat]
            lines.append(f"{i18n.t('inv.cat.' + cat)}: {used}/{cap}")
        used_total, cap_total = self.total_usage()
        lines.append(f"{i18n.t('inventory.total_capacity')}: {used_total}/{cap_total}")
        return '\n'.join(lines)

    # ---------- 存档 ----------
    def to_dict(self):
        """紧凑序列化：每桶保存非空物品列表，保持桶内当前排列顺序。"""
        return {cat: [x for x in self.buckets[cat] if x is not None]
                for cat in CATEGORIES}

    def restore_dict(self, raw):
        """从 to_dict 结构恢复存储桶；忽略非法/重复/超容量条目，返回恢复个数。"""
        if not isinstance(raw, dict):
            return 0
        for cat in CATEGORIES:
            self.buckets[cat] = [None] * self.capacities[cat]
        count = 0
        # 按分类键顺序恢复，item 最终都归入自然分类桶
        for cat in CATEGORIES:
            items = raw.get(cat)
            if not isinstance(items, list):
                continue
            for item in items[:100000]:
                ok, _r, _s = self.add_item(item)
                if ok:
                    count += 1
        return count
