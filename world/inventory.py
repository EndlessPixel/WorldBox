"""创造模式分类背包模型：全部方块按类型分桶组成无限物品目录。

背包是创造模式的物品目录，取用只会把方块复制到快捷栏，不会从目录中移除；
快捷栏是独立的 9 格装备位，通过 equip / clear_hotbar_slot 维护。
与渲染/引擎无关，便于单独测试。
"""

import colorsys

from . import config, i18n
from .blocks import BLOCK_IDS, BLOCK_NAMES, BLOCKS, is_slab, is_stairs

CATEGORIES = ('stairs', 'slabs', 'wood', 'stone', 'colorful', 'metal', 'natural')
FILTER_ALL = 'all'
SORT_MODES = ('default', 'type', 'name', 'color')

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
    """创造物品目录：各分类桶始终包含该类型全部方块，取用不消耗。"""

    def __init__(self, hotbar=None):
        self.buckets = {cat: [bid for bid in BLOCK_IDS if category_of(bid) == cat]
                        for cat in CATEGORIES}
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

    # ---------- 统计 ----------
    def used(self, category):
        return len(self.buckets.get(category, ()))

    def usage_map(self):
        return {cat: len(self.buckets[cat]) for cat in CATEGORIES}

    def total_usage(self):
        counts = [len(self.buckets[cat]) for cat in CATEGORIES]
        return sum(counts), sum(counts)

    # ---------- 快捷栏 ----------
    def equip(self, block_id, slot):
        """把目录中的方块复制到快捷栏指定格，返回被替换的旧方块。"""
        if block_id not in BLOCKS:
            return None
        idx = int(slot)
        if not (0 <= idx < len(self.hotbar)):
            return None
        old = self.hotbar[idx]
        self.hotbar[idx] = block_id
        return old

    def clear_hotbar_slot(self, idx):
        """清空快捷栏一格（丢弃装备），返回原方块。"""
        if not (0 <= idx < len(self.hotbar)):
            return None
        old = self.hotbar[idx]
        self.hotbar[idx] = None
        return old

    def clear_hotbar(self):
        """清空整个快捷栏。"""
        for i in range(len(self.hotbar)):
            self.hotbar[i] = None

    def first_empty_hotbar(self):
        for i, item in enumerate(self.hotbar):
            if item is None:
                return i
        return None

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
        else:
            key = lambda r: (_CAT_RANK.get(r['category'], 99), r['index'])
        return sorted(records, key=key)

    def query(self, text='', category=FILTER_ALL, sort='default', include_hotbar=False):
        """查询创造物品目录，返回 [{'id','category','index','loc'}...] 记录列表。"""
        cats = CATEGORIES if category == FILTER_ALL else (
            (category,) if category in self.buckets else ())
        records = []
        for cat in cats:
            for idx, item in enumerate(self.buckets[cat]):
                if self._matches(item, text.strip()):
                    records.append({'id': item, 'category': cat, 'index': idx,
                                    'source': 'catalog', 'loc': None})
        if include_hotbar:
            for idx, item in enumerate(self.hotbar):
                if item is not None and self._matches(item, text.strip()):
                    records.append({'id': item, 'category': category_of(item),
                                    'index': idx, 'source': 'hotbar',
                                    'loc': ('hotbar', idx)})
        return self._sort_records(records, sort)

    def query_library(self, text='', category=FILTER_ALL, sort='default'):
        """兼容旧接口：创造目录查询等同于 query。"""
        return self.query(text=text, category=category, sort=sort)

    def stored_ids(self):
        """全部目录方块 ID（兼容旧 ui.inventory 扁平读取）。"""
        return [x for cat in CATEGORIES for x in self.buckets[cat]]

    def summary(self):
        """按分类生成物品数量说明文本。"""
        lines = [f"{i18n.t('inv.cat.' + cat)}: {len(self.buckets[cat])}"
                 for cat in CATEGORIES]
        lines.append(f"{i18n.t('inventory.total_capacity')}: {len(self.stored_ids())}")
        return '\n'.join(lines)

    # ---------- 存档 ----------
    def to_dict(self):
        """保存当前目录（创造模式下恒为完整目录）。"""
        return {cat: list(self.buckets[cat]) for cat in CATEGORIES}

    def restore_dict(self, raw):
        """旧存档兼容：创造目录始终完整，忽略存档里的旧库存子集。"""
        self.buckets = {cat: [bid for bid in BLOCK_IDS if category_of(bid) == cat]
                        for cat in CATEGORIES}
        return len(self.stored_ids())
