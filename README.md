<div align="center">

# WorldBox

**一个用 Python + Ursina 写的小型体素沙盒 —— 可编辑方块世界、资源包、全屏地图与可自定义按键。**

[English](README_EN.md) · 简体中文

[![Build](https://github.com/EndlessPixel/WorldBox/actions/workflows/build.yml/badge.svg)](https://github.com/EndlessPixel/WorldBox/actions/workflows/build.yml)
[![Release](https://img.shields.io/github/v/release/EndlessPixel/WorldBox?label=Release)](https://github.com/EndlessPixel/WorldBox/releases/latest)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-Apache--2.0-green.svg)](LICENSE)

[⬇️ 下载 Windows 版](https://github.com/EndlessPixel/WorldBox/releases/latest) · [⬇️ 下载 Linux AppImage](https://github.com/EndlessPixel/WorldBox/releases/latest)

</div>

---

## 📖 目录

- [✨ 特性](#-特性)
- [🕹️ 操作](#️操作)
- [🚀 快速开始](#-快速开始)
- [📦 构建产物](#-构建产物)
- [🧩 项目结构](#-项目结构)
- [⚙️ 配置](#️配置)
- [🎨 资源包](#-资源包)
- [💾 存档与数据](#-存档与数据)
- [🔄 发布流程](#-发布流程)
- [❓ 常见问题](#-常见问题)
- [🤝 参与贡献](#-参与贡献)
- [📄 许可与致谢](#-许可与致谢)

---

## ✨ 特性

- **真正的体素世界** —— 128×128 米、按 16×16 分块合并渲染，只生成暴露面，挖掘/放置只重建受影响的区块。
- **完整的玩家体积** —— AABB 碰撞体积，脚部/头部分别判定；身体任意一角仍压在方块上就不会掉下去；水平移动拆成 ≤0.05m 子步，杜绝掉帧穿墙。
- **潜行防坠** —— 按住 `Shift` 不会走下悬崖，脚下被挖空也不会坠落，松开立即恢复重力。
- **512 种方块：楼梯、半砖与大量变种** —— 203 种楼梯与 106 种半砖：每一种整块方块都提供对应楼梯变种（包括原木/去皮原木/菌柄、16 色羊毛/混凝土/陶瓦、铜氧化与涂蜡系列、冰、矿物块、平滑石头、切制砂岩等），以及 13 套木材全套构件、花岗岩/闪长岩/安山岩、深板岩、黑石、砂岩、石英、紫珀、海晶石、凝灰岩、铜氧化与涂蜡系列、16 色羊毛/混凝土/陶瓦、矿物块等大量方块变种。楼梯按玩家朝向自动决定 `facing`（高阶在上行方向），只有点击方块底面（天花板下）才放倒置楼梯（`half=top`），点击顶面/侧面均正放（`half=bottom`）；相邻楼梯按 Minecraft 规则自动拼成直跑/内转角/外转角（`shape=straight/inner_*/outer_*`，放置及拆除时同层 3×3 邻域自动重算并随存档保存，读旧存档也会自动拼角），网格、碰撞支撑与射线检测均按真实转角方块盒计算；半砖可上下堆叠，原木按放置面决定纹理方向。荧石、海晶灯、菌光体（及其半砖/楼梯变种）会自发光：夜里周围环境变暗时依然保持明亮，并把邻近格子的表面按距离照亮。
- **分帧加载页** —— 从存档列表开始游戏或新建世界进入游戏时先进入独立加载页：醒目的标题、当前阶段说明、实时进度条与百分比，按帧推进真实的材质/地形/区块网格构建（每帧可及时重绘），完成后自动进入世界；布局与字号按窗口宽高比实时自适应窄屏/宽屏。
- **资源包系统** —— 用一份 JSON 描述纹理来源，运行时下载到自己的命名空间；支持在游戏内切换、下载、查看状态。
- **全屏地图（`M`）** —— 128×128 色块俯视图，用方块颜色绘制地形，红色标记玩家位置。
- **创造背包与物品栏** —— 左侧按物品类型分 7 类（楼梯、半砖、木材、石料、彩色、金属、自然）+ 全部视图，展示该类型全部方块数量；创造模式物品目录取用不消耗，从背包拿出的方块不会消失。左键物品放入当前选中的快捷栏格，右键物品放入第一个空位，左键快捷栏格选中、右键快捷栏格丢弃，侧栏底部「清空快捷栏」一键丢弃全部装备；悬停提示名称、分类、ID 和颜色。快捷栏随存档保存。
- **按键绑定** —— 12 个动作全部可重绑定，冲突自动互换，配置持久化到 `config/keys.json`。
- **设置面板** —— 语言、资源包、自动跳跃与高度、视距、FOV、视角晃动、亮度，修改即时生效。
- **中英双语** —— 完整 i18n，界面语言可随时切换。
- **昼夜与视野** —— 180 秒一昼夜的太阳光照、视距剔除、移动视角晃动。
- **跨平台输入** —— Linux 走 X11、Windows 走 Win32 物理轮询，绕开 Ursina 事件层丢按键的问题。
- **玩家模型与纯色皮肤** —— 按 Minecraft 基础体型比例（头 8×8×8、躯干 8×12×4、臂/腿 4×12×4）与 64×64 标准皮肤 UV 布局制作的 6 部件方块人，4 套程序生成的纯色皮肤；位姿快照支持插值与多实例管理，联机远端玩家直接复用同一套动画，支持走路、跑步、潜行、破坏、放置动画与第一/第三人称手持方块，`V` 键可切第三人称视角；不含 3D 皮肤外层。
- **局域网联机（WebSocket）** —— 主页面「多人游戏」支持添加/编辑/删除服务器、直接连接与局域网广播发现；单人世界在 `ESC → 局域网联机` 可开启服务端（默认 `0.0.0.0:19630`、ws 协议，可配置最大人数与 MOTD）。聊天、方块、位置、动作、快捷栏与存档由服务端权威同步，并校验可达距离、放置条件与消息序号。房主退出游戏或关闭联机时会广播关服通知并关闭全部连接，客户端立即终止当前联机会话并返回多人游戏页面；客户端只按 `服务器地址:端口` 复用唯一的同步缓存目录（不在单人存档列表重复显示），相同内容不重复写盘。

---

## 🕹️ 操作

| 按键 | 功能 | 按键 | 功能 |
| --- | --- | --- | --- |
| `W` `A` `S` `D` | 移动 | `Ctrl` | 疾跑 |
| `Space` | 跳跃 | `Shift` | 蹲下 / 潜行防坠 |
| `C` | 放大视角 | `M` | 全屏地图 |
| `V` | 切换第一/第三人称 | `F3` | 调试面板 |
| 左键 | 挖掘方块 | 右键 | 放置方块 |
| 中键 | 取样方块到快捷栏 | 滚轮 | 切换快捷栏 |
| `1` ~ `9` | 选择快捷栏 | `E` | 打开背包 |
| `G` | 丢弃当前方块 | `M` | 全屏地图 |
| `ESC` | 暂停菜单 / 返回 | `F5` | 立即存档 |

> 所有按键都可以在 **ESC → 按键绑定** 里重新指定。

---

## 🚀 快速开始

### 从源码运行

```bash
git clone https://github.com/EndlessPixel/WorldBox.git
cd WorldBox

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python app.py
```

需要 Python 3.12 或更高版本、Linux/macOS 上的 X11 或 Windows 桌面环境。

### 直接下载玩

从 [Releases](https://github.com/EndlessPixel/WorldBox/releases/latest) 下载：

| 平台 | 文件 | 说明 |
| --- | --- | --- |
| Windows | `WorldBox-<版本>-windows-x86_64.zip` | 解压后运行 `WorldBox.exe`，请保留整个目录 |
| Linux | `WorldBox-<版本>-linux-x86_64.AppImage` | `chmod +x` 后直接运行，需要 FUSE（或 `--appimage-extract-and-run`） |

---

## 📦 构建产物

两个打包器各司其职，CI 会同时产出：

- **PyInstaller → Windows `.exe`**：`build_exe.py` 把 Ursina/Panda3D 运行时、方块表、资源包定义和中文字体一起打进单目录 exe 包，并额外生成 zip 便于分发。
- **Briefcase → Linux `.AppImage`**：`build_appimage.py` 用 Briefcase 生成 AppDir，再由 linuxdeploy 封装成单文件 AppImage。

```bash
# Windows（只能在 Windows 上构建）
pip install -r requirements-build.txt
python build_exe.py                 # 产物：dist/WorldBox/ 与 dist/WorldBox-<版本>-windows-x86_64.zip

# Linux
pip install -r requirements-build.txt
python build_appimage.py             # 产物：dist/WorldBox-<版本>-linux-x86_64.AppImage
```

构建脚本会顺带准备 Briefcase 所需的源目录、生成应用图标，并把官方 AppImage 模板补上缺失的 `host_arch` 变量。

---

## 🧩 项目结构

```
WorldBox/
├── app.py                  # 入口：创建窗口、装配 Game
├── world/                  # 游戏主体
│   ├── game.py             # 编排：输入分发、挖掘/放置、昼夜、存档
│   ├── player.py           # 移动、跳跃、AABB 碰撞、潜行防坠
│   ├── player_model.py     # MC 64x64 UV 玩家模型、纯色皮肤、位姿快照与多实例管理
│   ├── voxel.py            # 体素数据、区块网格、发光面、DDA 射线
│   ├── blocks.py           # 方块表（读 config/blocks.json）
│   ├── inventory.py        # 创造背包模型（分类目录/筛选/排序/快捷栏）
│   ├── materials.py        # 纹理图集与等距 3D 物品图标
│   ├── mapview.py          # M 键全屏地图（顶点色色块）
│   ├── ui.py               # HUD / 背包 / 菜单 / 设置 / 资源包 / 按键绑定
│   ├── net.py              # WebSocket 服务端/客户端、消息信封、局域网广播
│   ├── multiplayer.py      # 服务端权威校验、同步与进服流程
│   ├── keybinds.py         # 按键绑定与翻译
│   ├── inputs.py           # X11 / Win32 物理输入轮询
│   ├── i18n.py             # 中英文案
│   ├── packs.py            # 资源包扫描与下载
│   ├── storage.py          # 存档读写（原子替换）
│   └── config.py           # 常量与 setting.json 读写
├── config/
│   ├── blocks.json         # 方块定义（id / name / color）
│   └── resource_packs/     # 资源包定义
├── assets/                 # 运行时资源（纹理、字体；不入库）
├── build_exe.py            # PyInstaller 打包
├── build_appimage.py       # Briefcase 打包
├── make_release_notes.py   # 生成发布说明
└── .github/workflows/      # CI：构建 + 发布
```

---

## ⚙️ 配置

### 设置项

`config/setting.json`（首次运行自动生成）：

| 键 | 说明 | 默认 |
| --- | --- | --- |
| `language` | 界面语言 `zh` / `en` | `zh` |
| `resource_pack` | 资源包 id，空字符串表示默认 | `""` |
| `skin` | 玩家模型纯色皮肤 `classic` / `crimson` / `forest` / `ender` | `classic` |
| `auto_jump` | 自动跳上 1 格台阶 | `true` |
| `auto_jump_height` | 自动跳跃可跨越的高度 | `1.0` |
| `view_distance` | 区块可见距离（米） | `96` |
| `fov` | 视场角 | `40` |
| `view_bob` | 移动视角晃动幅度 | `0.03` |
| `brightness` | 画面亮度 | `1.0` |
| `lan_port` | 局域网联机端口（ws 协议） | `19630` |
| `lan_max_players` | 局域网联机最大人数 | `8` |
| `lan_motd` | 局域网联机 MOTD 信息 | `""` |

游戏内 **ESC → 设置** 可直接调整，改动即时生效并原子写回文件；局域网人数与 MOTD 在 **ESC → 局域网联机** 中配置。

### 窗口行为与双窗口联机互测

默认情况下程序不会主动移动或缩放窗口：初始位置与大小由 Ursina / 窗口管理器决定，玩家拖拽调整后的位置和尺寸会被保持。鼠标锁定/解锁与光标显隐使用只含单一字段的全新 `WindowProperties` 请求，不会把启动时缓存的旧原点或旧尺寸重发回去（旧实现会在开关菜单、切焦点锁鼠标时把窗口拽回原位并每次偏移边框高度）。

需要同机双窗口并排互测时，启动时显式指定一次位置与大小即可（无需锁定位置，之后仍可自由拖拽）：

```bash
python app.py --window-x 40 --window-y 40 --window-size 900,700
python app.py --window-x 980 --window-y 40 --window-size 900,700
```

显式参数只在启动时应用一次，之后不再触碰窗口位置或尺寸。焦点判断在 X11 下按真实键盘焦点（`XGetInputFocus` 窗口树）判定，而不是恒为 True 的 `is_active()`：只有真正获得键盘焦点的那个游戏窗口才会锁定鼠标并响应全局物理按键、滚轮和点击，后台窗口不会抢鼠标或抢按键。仅当额外传入 `--lock-window-position` 时才锁定原点（玩家仍可缩放）。

### 按键绑定

`config/keys.json` 保存 12 个动作对应的物理键名：

```json
{
  "forward": "w", "back": "s", "left": "a", "right": "d",
  "jump": "space", "crouch": "shift", "sprint": "ctrl",
  "zoom": "c", "inventory": "e", "menu": "escape",
  "save": "f5", "map": "m"
}
```

在 **ESC → 按键绑定** 中用 ↑↓ 选择、回车后按任意新键完成重绑定、`R` 恢复默认；重复绑定会自动与原动作互换。游戏内部始终使用默认键名判定动作，因此自定义键位不会影响其它逻辑。

---

## 🎨 资源包

资源包就是一份 `cdn-assets.json`：顶层 `id` 是命名空间，其余是 `URL -> 相对路径` 的映射。

```json
{
  "id": "minecraft",
  "https://assets.mcasset.cloud/26.4.1/assets/minecraft/textures/block/stone.png": "assets/worldbox/blocks/stone.png"
}
```

- 下载位置会被重写到 `assets/<id>/blocks/`，因此不同资源包互不覆盖。
- 放在 `config/resource_packs/` 下的文件会自动出现在游戏内的 **资源包** 页面。
- 页面里 ↑↓ 选择、**回车**应用、**R**下载、**ESC** 返回；应用后会重建纹理图集、区块网格与所有物品图标，无需重启。
- **启动不阻塞下载**：启动/切换资源包只使用本地（及安装包内置）已有贴图，缺失项立即以颜色材质兜底并在后台 8 线程并发下载（超时 8s、失败 1 次即过），完成后在主线程自动热刷新材质；打包脚本会把构建机上已下载的贴图一起打进发行包。
- 未显式声明 `textures` 的方块会按 ID 后缀推导贴图（`worldbox:oak_planks_stairs.block` / `_slab` 都会去掉后缀找 `oak_planks.png`）；楼梯/半砖条目通常直接在 `blocks.json` 中声明好 `textures`，不依赖基方块文件同名。

---

## 💾 存档与数据

| 数据 | Windows | Linux AppImage |
| --- | --- | --- |
| 存档 `world_save.json` | exe 同目录 | `~/.local/share/WorldBox/` |
| 设置 `config/setting.json` | exe 同目录 | `~/.local/share/WorldBox/` |
| 按键 `config/keys.json` | exe 同目录 | `~/.local/share/WorldBox/` |
| 资源包纹理 | `assets/<id>/` | `~/.local/share/WorldBox/assets/<id>/` |

存档采用「写临时文件再原子替换」，只记录玩家改动过的方块，损坏条目会被跳过。

---

## 🔄 发布流程

`.github/workflows/build.yml` 三个 job：

1. **windows** —— PyInstaller 打包 → 启动自检（`WorldBox.exe --smoke`）→ 上传 zip。
2. **linux** —— Briefcase 打包 → 上传 AppImage。
3. **release** —— 汇总产物、计算 SHA-256、生成发布说明并发布。

发布策略：

- 推送到 `main` → **覆盖**固定的 `latest` 发布（先清理旧资产，再更新说明与产物）。
- 手动发版 → 在 Actions 页面填入版本号，或：
  ```bash
  gh workflow run build.yml -f version=1.0.0
  ```
  会同步 `pyproject.toml` 版本号并创建 `v1.0.0` 发布，不影响 `latest`。

发布说明按统一模板生成，包含提交信息、构建详情（版本号 / 提交哈希 / 构建时间）、SHA-256 校验哈希。

---

## ❓ 常见问题

**Q：界面中文显示成方块或乱码？**
缺少中文字体。把任意中文字体（例如 SIL OFL 授权的 Noto Sans CJK）放到 `assets/fonts/`，或在 CI 构建时自动下载；文件名支持 `.ttc` / `.otf` / `.ttf`。

**Q：方块看起来是彩色噪点，不是纹理？**
默认不附带任何纹理，方块用 `blocks.json` 里的颜色生成噪点材质。到 **ESC → 资源包** 下载一个资源包即可。

**Q：Windows 上传完 zip 后运行exe 提示缺少文件？**
请分发整个 `WorldBox/` 目录，运行时依赖在 `_internal/` 里。

**Q：AppImage 双击没反应？**
需要 FUSE（`libfuse2`）；无 FUSE 时用 `./WorldBox-x.y.z-x86_64.AppImage --appimage-extract-and-run`。

**Q：想让世界更大 / 加新方块？**
世界尺寸在 `world/config.py` 的 `WORLD_SIZE`，新方块加到 `config/blocks.json`（`id` / `name` / `color` 等）后会自动归入 `inventory.py` 对应类型的分类桶并出现在创造背包中。

---

## 🤝 参与贡献

1. Fork 仓库并新建分支：`git checkout -b feature/your-feature`
2. 本地跑通：`pip install -r requirements.txt && python app.py`
3. 提交前确保改动在 Windows 与 Linux 上都能启动
4. 推送并发起 Pull Request，CI 会自动构建两个平台的产物

代码风格保持与现有模块一致：中文注释、类型提示、模块顶部 docstring。

---

## 📄 许可与致谢

- **代码**：Apache License 2.0，见 [LICENSE](LICENSE)。
- **字体**：CI 使用 SIL Open Font License 1.1 的 Noto Sans CJK，许可文本随产物分发（`assets/fonts/OFL.txt`）。
- **Minecraft 纹理**：仅在运行时由用户自行从 `assets.mcasset.cloud` 下载，**不随本仓库分发**，版权归 Mojang Studios / Microsoft 所有。

<div align="center">
  <sub>用 Python + Ursina + Panda3D 造的小世界 🚀</sub>
</div>
