# -*- coding: utf-8 -*-
"""
RA2 Yuri Trainer —— 本地 Web 后端（动作 + 全局热键版）

用 Python 标准库 http.server 提供 HTTP API，配合 hotkeys.py 注册系统级热键。
零第三方依赖。

启动： python server.py  →  浏览器打开 http://127.0.0.1:8777
"""
import os
import json
import time
import itertools
import threading
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

from memory import (
    find_process, get_module_base, ProcessMemory, enable_debug_privilege
)
from hotkeys import HotkeyManager, format_hotkey

HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# 内存地址配置（尤里的复仇 1.001，映像基址 0x00400000）
# ---------------------------------------------------------------------------
DEFAULT_CFG = {
    "process_names": ["gamemd.exe", "ra2md.exe", "yuri.exe"],
    "module": "gamemd.exe",
    "money_pointer_offset": 0x683D4C,
    "money_value_offset": 0x30C,
    "sel_list_offset": 0x68ECBC,
    "sel_count_offset": 0x68ECC8,
    "veterancy_offset": 0x150,
    "ba_range_offset": 0xA8EC3,
    "ba_terrain_offset": 0x64AC8,
}
CFG_FILE = os.path.join(HERE, "addresses.json")

# ---------------------------------------------------------------------------
# 自动维修：己方所有 Techno（建筑/车辆/步兵/飞机）血量写满
#
# HouseClass 里有一排 DynamicVectorClass（vtable + Items + Count + Capacity，
# 每个占 0x18）：house + 0x050、0x068 …… 0x140 共 11 个。
# 逐个校验后再处理——只有元素满足 0 < Health <= EstimatedHealth <= 1e6 才当作
# Techno 列表，否则跳过（house+0x254 那个列表就不是，硬写会破坏内存）。
#
# 对象字段：
#   +0x06C  int32  Health            （当前血量，可写，立即生效）
#   +0x070  int32  EstimatedHealth   （AI 估算值，会"平滑"跟随 Health，不能当上限）
#   +0x520  void*  Type              （TechnoTypeClass 指针）
#   Type+0xa0 int32 MaxHealth        （真实血量上限 Strength，不随当前血量变化）
#
# 曾经用「cur == EstimatedHealth 时视为满血」来采样上限，这是错的：
# EstimatedHealth 是平滑跟随的，残血时两者照样相等，于是把残血值当成上限，
# 表现出来就是"修了一点但永远修不满"。改为直接读 Type+0xa0 后，残血对象
# （如 987/1000、215/400）都能正确修满。
# ---------------------------------------------------------------------------
HOUSE_LIST_OFFSETS = [0x050, 0x068, 0x080, 0x098, 0x0B0, 0x0C8,
                      0x0E0, 0x0F8, 0x110, 0x128, 0x140]
HEALTH_OFF = 0x06C
EST_HEALTH_OFF = 0x070
OBJ_TYPE_OFF = 0x520
TYPE_HEALTH_OFF = 0xA0
HEALTH_MAX_SANE = 1_000_000

# ---------------------------------------------------------------------------
# 步兵原生回血（等价于占领科技医院）
#
# 游戏每帧遍历己方建筑，把带医院属性的建筑的 InfantryGainSelfHeal 累加进
# HouseClass+0x164：
#     mov eax,[building+0x520]      ; Type
#     mov ecx,[eax+0x1564]          ; Type->InfantryGainSelfHeal
#     test ecx,ecx / jz
#     mov eax,[building+0x21C]      ; 所属 HouseClass
#     add [eax+0x164], ecx
#
# 步兵池来自 InfantryGainSelfHeal(+0x1564)，车辆池来自 UnitsGainSelfHeal(+0x1568)，
# 两者都由游戏每帧按「己方带该属性的建筑数量」累加：
#     add [house+0x164], Type->InfantryGainSelfHeal    ; 医院 → 全部步兵
#     add [house+0x168], Type->UnitsGainSelfHeal       ; 机械商店 → 全部车辆
#
# 实测结论：
#   - 步兵 vtable 0x7EB058，写 0x164=2 → 血量 10→50→90→125，约每 0.7s +40
#   - 车辆 vtable 0x7F5C70，写 0x168=1 → 血量 63→68→73，约每 1s +5
#   - 两个池都持久、不被消耗，到对象上限就停，由引擎 clamp
#
# 所以写 1 就等于「拥有 1 座科技医院 / 1 座科技机械商店」，速率与原生完全一致。
# ---------------------------------------------------------------------------
HEAL_POOL_OFF = 0x164        # 步兵
VEHICLE_POOL_OFF = 0x168     # 车辆
HEAL_POOL_VALUE = 1          # 1 = 一座同类建筑的效果

# ---------------------------------------------------------------------------
# 建筑「维修中」标志：BuildingClass+0x6E8
#
# 定位方式：先采样找出血量正在上涨的建筑（用户手动点扳手维修的那个），
# 再与其余未维修建筑做字节对比 —— 只有它 +0x6E8 为 1。
# 实测：
#   - 对残血建筑写 1 → 血量 375→399→431→463 持续上升，引擎自己修（并扣钱）
#   - 修满后游戏自动把它清回 0（675→715→747→750，flag 1→0）
#   - 写 +0x083 无效（已排除）
# 所以只需对残血建筑置 1，剩下交给引擎。
# ---------------------------------------------------------------------------
BUILD_REPAIR_FLAG_OFF = 0x6E8

# ---------------------------------------------------------------------------
# 「随处建造」补丁集
#
#  1) 基地范围（主补丁）—— 决定"光标所在格能不能放"，改无条件跳转：
#       0x004A8EC3  0F 85 93 01 00 00   jnz 0x004A905C
#     →             E9 94 01 00 00 90   jmp 0x004A905C
#     目标处正好是 pop edi / pop esi / add esp,0x20 / ret 0x10，
#     与函数开头的 push esi/edi、sub esp,0x20 严格配对，栈平衡。
#
#  2) 地形校验 —— BuildingTypeClass::CanPlaceAt 里的 PlaceAnywhere 分支：
#       0x00464AC0  8A 81 03 17 00 00   mov  al,[ecx+0x1703]
#       0x00464AC6  84 C0               test al,al
#       0x00464AC8  74 05               jz   +5
#       0x00464ACA  B0 01               mov  al,1
#       0x00464ACC  C2 08 00            ret  8
#     → 把 74 05 改成 90 90，不跳，永远走"返回可放"。
#     这是零售版 PlaceAnywhere=yes 建筑（AMMOCRAT/UFO）本来就走的分支。
#
# 两个补丁都只改条件跳转，可随时按字节原样还原。
# ---------------------------------------------------------------------------
BA_PATCH_TEMPLATES = [
    ("ba_range_offset",   "基地范围", b"\x0F\x85\x93\x01\x00\x00", b"\xE9\x94\x01\x00\x00\x90"),
    ("ba_terrain_offset", "地形校验", b"\x74\x05", b"\x90\x90"),
]


# ---------------------------------------------------------------------------
# 固定快捷键（写死，界面不可编辑）
#   Alt+M = Money 加钱    Alt+S = Star 星级
#   随处建造不占用快捷键，只在界面上开关
# ---------------------------------------------------------------------------
FIXED_HOTKEYS = {
    "money":         {"ctrl": False, "alt": True, "shift": False, "win": False, "key": 0x4D},
    "veterancy":     {"ctrl": False, "alt": True, "shift": False, "win": False, "key": 0x53},
    "buildanywhere": {"ctrl": False, "alt": False, "shift": False, "win": False, "key": 0},
    "repair":        {"ctrl": False, "alt": False, "shift": False, "win": False, "key": 0},
}

# ---------------------------------------------------------------------------
# 动作配置：每项 = 数值 + 快捷键 + 扩展选项
# type: money / veterancy / buildanywhere
# ---------------------------------------------------------------------------
DEFAULT_ACTIONS = [
    {
        "id": "money",
        "name": "修改金钱",
        "type": "money",
        "enabled": True,
        "value": 50000,
        "hotkey": dict(FIXED_HOTKEYS["money"]),
        "options": {"lock": True},
    },
    {
        "id": "veterancy",
        "name": "选中单位 → 设置星级",
        "type": "veterancy",
        "enabled": True,
        "value": 2,
        "hotkey": dict(FIXED_HOTKEYS["veterancy"]),
        "options": {},
    },
    {
        "id": "buildanywhere",
        "name": "随处建造",
        "type": "buildanywhere",
        "enabled": True,
        "value": 0,
        "hotkey": dict(FIXED_HOTKEYS["buildanywhere"]),
        "options": {},
    },
    {
        "id": "repair",
        "name": "自动维修",
        "type": "repair",
        "enabled": True,
        "value": 0,
        "hotkey": dict(FIXED_HOTKEYS["repair"]),
        "options": {"infantry": True, "vehicle": True, "building": True},
    },
]
ACTIONS_FILE = os.path.join(HERE, "actions.json")


def apply_fixed_hotkeys(actions):
    """把快捷键强制刷成固定值，忽略配置文件/前端传来的内容。"""
    for a in actions:
        hk = FIXED_HOTKEYS.get(a.get("id"))
        if hk is not None:
            a["hotkey"] = dict(hk)
    return actions




def load_cfg():
    cfg = dict(DEFAULT_CFG)
    if os.path.exists(CFG_FILE):
        try:
            with open(CFG_FILE, "r", encoding="utf-8") as f:
                u = json.load(f)
            for k, v in u.items():
                if k.endswith("offset") and isinstance(v, str):
                    v = int(v, 0)
                cfg[k] = v
        except Exception:
            pass
    return cfg


def save_cfg(cfg):
    with open(CFG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def load_actions():
    if os.path.exists(ACTIONS_FILE):
        try:
            with open(ACTIONS_FILE, "r", encoding="utf-8") as f:
                a = json.load(f)
            if isinstance(a, list):
                return apply_fixed_hotkeys(a)
        except Exception:
            pass
    return [dict(x) for x in DEFAULT_ACTIONS]


def save_actions(actions):
    with open(ACTIONS_FILE, "w", encoding="utf-8") as f:
        json.dump(actions, f, ensure_ascii=False, indent=2)


class Game:
    def __init__(self):
        self.cfg = load_cfg()
        self.pm = None
        self.base = None
        self.pid = None
        self.name = None
        self.lock = threading.Lock()

    def connect(self):
        with self.lock:
            pid, name = find_process(self.cfg["process_names"])
            if not pid:
                return {"ok": False, "msg": "未找到游戏进程。请先启动尤里的复仇并进入对局。"}
            base = get_module_base(pid, self.cfg["module"])
            if not base:
                return {"ok": False, "msg": f"找到进程 {name}(PID {pid})，但取不到模块 {self.cfg['module']} 的基址。"}
            try:
                pm = ProcessMemory(pid)
            except Exception as e:
                return {"ok": False, "msg": str(e)}
            self.pm, self.base, self.pid, self.name = pm, base, pid, name
            return {"ok": True, "msg": f"已连接 {name} (PID {pid})，基址 0x{base:08X}"}

    def disconnect(self):
        with self.lock:
            if self.pm and self.connected():
                # 断开前把步兵/车辆回血池清零，避免工具关了游戏里还在回血
                try:
                    house = self.pm.read_u32(self.base + 0x683D4C)
                    if house:
                        self.pm.write_u32(house + HEAL_POOL_OFF, 0)
                        self.pm.write_u32(house + VEHICLE_POOL_OFF, 0)
                except Exception:
                    pass
            if self.pm:
                self.pm.close()
            self.pm = self.base = self.pid = self.name = None
            REPAIR_STARTED.clear()   # 换进程后地址失效，日志去重记录一并作废
            return {"ok": True, "msg": "已断开"}

    def connected(self):
        return bool(self.pm and self.pm.is_alive())

    def status(self):
        if self.connected():
            return {"connected": True, "name": self.name, "pid": self.pid,
                    "base": f"0x{self.base:08X}", "ba_state": self.ba_state(),
                    "repair_active": bool(REPAIR_STATE.get("active")),
                    "repair_last": REPAIR_STATE.get("last"),
                    "repair_error": REPAIR_STATE.get("last_error"),
                    "repair_ticks": REPAIR_STATE.get("ticks")}
        return {"connected": False, "ba_state": None, "repair_active": False}

    def _money_addr(self):
        ptr_addr = self.base + self.cfg["money_pointer_offset"]
        house = self.pm.read_u32(ptr_addr)
        return house + self.cfg["money_value_offset"] if house else None

    def read_money(self):
        with self.lock:
            if not self.connected():
                raise RuntimeError("未连接游戏")
            addr = self._money_addr()
            return self.pm.read_i32(addr) if addr else None

    def write_money(self, value):
        with self.lock:
            if not self.connected():
                raise RuntimeError("未连接游戏")
            addr = self._money_addr()
            if not addr:
                raise RuntimeError("玩家指针为 0（可能未进入对局）")
            self.pm.write_u32(addr, int(value) & 0xFFFFFFFF)
            return int(value)

    def patch_build_anywhere(self, on):
        """开关「随处建造」补丁集。任一补丁点字节不符即回滚并抛异常。"""
        with self.lock:
            if not self.connected():
                raise RuntimeError("未连接游戏")
            notes = []
            done = []          # [(addr, old_bytes)] 用于失败回滚
            try:
                for key, label, off_b, on_b in BA_PATCH_TEMPLATES:
                    addr = self.base + self.cfg[key]
                    want = on_b if on else off_b
                    other = off_b if on else on_b
                    cur = self.pm.read_bytes(addr, len(want))
                    if cur == want:
                        notes.append(f"{label}·已{'开启' if on else '还原'}")
                        continue
                    if cur != other:
                        raise RuntimeError(
                            f"{label} 补丁点字节不符（0x{addr:08X} 读到 {cur.hex(' ')}，"
                            f"期望 {other.hex(' ')}），可能不是 1.001 原版，已中止")
                    self.pm.write_bytes(addr, want)
                    if self.pm.read_bytes(addr, len(want)) != want:
                        raise RuntimeError(f"{label} 写入后回读不一致")
                    done.append((addr, cur))
                    notes.append(f"{label}·已{'开启' if on else '还原'}")
            except Exception:
                for addr, old in done:       # 回滚已改的部分，避免半开状态
                    try:
                        self.pm.write_bytes(addr, old)
                    except Exception:
                        pass
                raise
            return "，".join(notes)

    def ba_state(self):
        """返回当前进程里补丁集的整体状态：True / False / None(不一致或未知)"""
        if not self.connected():
            return None
        on_n = off_n = 0
        with self.lock:
            for key, label, off_b, on_b in BA_PATCH_TEMPLATES:
                try:
                    cur = self.pm.read_bytes(self.base + self.cfg[key], len(on_b))
                except Exception:
                    return None
                if cur == on_b:
                    on_n += 1
                elif cur == off_b:
                    off_n += 1
        total = len(BA_PATCH_TEMPLATES)
        if on_n == total:
            return True
        if off_n == total:
            return False
        return None

    def selected_units(self):
        with self.lock:
            if not self.connected():
                raise RuntimeError("未连接游戏")
            count = self.pm.read_i32(self.base + self.cfg["sel_count_offset"])
            if count <= 0 or count > 5000:
                return []
            list_ptr = self.pm.read_u32(self.base + self.cfg["sel_list_offset"])
            if not list_ptr:
                return []
            units = []
            for i in range(count):
                try:
                    u = self.pm.read_u32(list_ptr + i * 4)
                    if u:
                        units.append(u)
                except Exception:
                    break
            return units

    def read_veterancy_safe(self):
        """读取当前选中第一个单位的星级；没连接或没选中时返回 None。"""
        if not self.connected():
            return None
        units = self.selected_units()
        if not units:
            return None
        with self.lock:
            return self.pm.read_float(units[0] + self.cfg["veterancy_offset"])

    def set_veterancy(self, level):
        units = self.selected_units()
        val = float(level)
        done = 0
        with self.lock:
            if not self.connected():
                raise RuntimeError("未连接游戏")
            for u in units:
                try:
                    self.pm.write_float(u + self.cfg["veterancy_offset"], val)
                    done += 1
                except Exception:
                    pass
        return done, len(units)

    def set_heal_pool(self, infantry=0, vehicle=0):
        """分别设置步兵池 / 车辆池。1 = 1 座科技医院 / 1 座科技机械商店，0 = 关闭。"""
        with self.lock:
            if not self.connected():
                return
            house = self.pm.read_u32(self.base + 0x683D4C)
            if house:
                self.pm.write_u32(house + HEAL_POOL_OFF, int(infantry))
                self.pm.write_u32(house + VEHICLE_POOL_OFF, int(vehicle))

    def get_heal_pool(self):
        with self.lock:
            if not self.connected():
                return None
            house = self.pm.read_u32(self.base + 0x683D4C)
            if not house:
                return None
            return {"infantry": self.pm.read_u32(house + HEAL_POOL_OFF),
                    "vehicle": self.pm.read_u32(house + VEHICLE_POOL_OFF)}

    def repair_all(self, dry_run=False):
        """对己方所有残血建筑置「维修中」标志，交给引擎自己花钱修。
        修满后游戏会自动把标志清回 0，无需我们善后。
        返回 (维修中数量, 扫描数, 命中列表数, 新发起数)。
        最后一个值用于日志：只在建筑首次进入维修状态时提示，避免 tick 刷屏。"""
        started = scanned = lists_ok = newly = 0
        still = set()
        with self.lock:
            if not self.connected():
                raise RuntimeError("未连接游戏")
            house = self.pm.read_u32(self.base + 0x683D4C)
            if not house:
                raise RuntimeError("玩家指针为 0（可能未进入对局）")
            for off in HOUSE_LIST_OFFSETS:
                try:
                    items = self.pm.read_u32(house + off + 4)
                    cnt = self.pm.read_u32(house + off + 8)
                except Exception:
                    continue
                if not (0x00100000 <= items <= 0x7FFFFFFF) or not (1 <= cnt <= 3000):
                    continue
                try:
                    arr = self.pm.read_bytes(items, cnt * 4)
                except Exception:
                    continue
                ptrs = [int.from_bytes(arr[i:i + 4], "little") for i in range(0, cnt * 4, 4)]
                # 抽样校验：确认这确实是 Techno 列表，并跳过指针垃圾
                ok = 0
                for p in ptrs[:4]:
                    if not (0x00100000 <= p <= 0x7FFFFFFF):
                        continue
                    try:
                        tp = self.pm.read_u32(p + OBJ_TYPE_OFF)
                        limit = self.pm.read_u32(tp + TYPE_HEALTH_OFF)
                        cur = self.pm.read_u32(p + HEALTH_OFF)
                    except Exception:
                        continue
                    if 0 < limit <= HEALTH_MAX_SANE and 0 <= cur <= limit:
                        ok += 1
                if ok == 0:
                    continue        # 不是 Techno 列表，跳过（避免误写）
                lists_ok += 1
                for p in ptrs:
                    if not (0x00100000 <= p <= 0x7FFFFFFF):
                        continue
                    try:
                        cur = self.pm.read_u32(p + HEALTH_OFF)
                        tp = self.pm.read_u32(p + OBJ_TYPE_OFF)
                        limit = self.pm.read_u32(tp + TYPE_HEALTH_OFF)
                    except Exception:
                        continue
                    scanned += 1
                    if not (0 < limit <= HEALTH_MAX_SANE):
                        continue
                    if cur <= 0 or cur >= limit:
                        continue        # 已毁或已满血，不用修
                    still.add(p)
                    if not dry_run:
                        try:
                            self.pm.write_u8(p + BUILD_REPAIR_FLAG_OFF, 1)
                        except Exception:
                            continue
                    started += 1
                    if p not in REPAIR_STARTED:
                        newly += 1
        # 只保留当前仍在维修的建筑：修满或已消失的会被移除，下次受伤可再次提示
        REPAIR_STARTED.clear()
        REPAIR_STARTED.update(still)
        return started, scanned, lists_ok, newly

    def debug_repair_dump(self):
        """诊断：返回本进程视角下每个对象的血量与真实上限。"""
        out = []
        with self.lock:
            if not self.connected():
                raise RuntimeError("未连接")
            house = self.pm.read_u32(self.base + 0x683D4C)
            for off in HOUSE_LIST_OFFSETS:
                try:
                    items = self.pm.read_u32(house + off + 4)
                    cnt = self.pm.read_u32(house + off + 8)
                except Exception:
                    continue
                if not (0x00100000 <= items <= 0x7FFFFFFF) or not (1 <= cnt <= 3000):
                    continue
                for i in range(cnt):
                    try:
                        p = self.pm.read_u32(items + i * 4)
                        cur = self.pm.read_u32(p + HEALTH_OFF)
                        tp = self.pm.read_u32(p + OBJ_TYPE_OFF)
                        limit = self.pm.read_u32(tp + TYPE_HEALTH_OFF)
                    except Exception:
                        continue
                    if 0 < limit <= HEALTH_MAX_SANE:
                        out.append({"list": hex(off), "addr": f"0x{p:08X}",
                                    "cur": cur, "limit": limit})
        return out

    def set_cfg(self, new_cfg):
        for k in self.cfg:
            if k in new_cfg and k.endswith("offset"):
                v = new_cfg[k]
                new_cfg[k] = int(v, 0) if isinstance(v, str) else int(v)
        self.cfg.update(new_cfg)
        save_cfg(self.cfg)
        return self.get_cfg()

    def get_cfg(self):
        return {k: (hex(v) if isinstance(v, int) and k.endswith("offset") else v)
                for k, v in self.cfg.items()}


GAME = Game()
LOG = []
_LOG_SEQ = itertools.count(1)          # 日志自增序号，SSE 端用它判断新旧
BOOT_ID = int(time.time())             # 本次启动标识：服务重启后序号归 1，前端靠它重置
LOCK_STATE = {}  # action_id -> {"active": bool, "value": int}
REPAIR_STATE = {"active": False, "last": None, "last_error": None, "ticks": 0}
REPAIR_STARTED = set()   # 已经记过日志的维修中建筑，避免 tick 每秒刷屏


def log(msg):
    """记录一条日志。时间在产生的这一刻就打上，前端直接显示，
    不能在前端渲染时取 new Date()——那会让历史日志全部变成同一个时间。
    seq 用于 SSE 去重，b 是本次启动标识（服务重启后前端靠它重置游标）。"""
    LOG.append({"b": BOOT_ID, "seq": next(_LOG_SEQ),
                "t": time.strftime("%H:%M:%S"), "m": msg})
    if len(LOG) > 200:
        LOG.pop(0)


# ---------------------------------------------------------------------------
# 动作执行
# ---------------------------------------------------------------------------
def execute_action(action):
    """执行一个动作配置。返回 (成功?, 描述)"""
    typ = action.get("type")
    value = action.get("value")
    name = action.get("name", action.get("id", "?"))
    try:
        if typ == "money":
            v = int(value)
            GAME.write_money(v)
            return True, f"{name}: 金钱 = {v:,}"
        elif typ == "veterancy":
            lv = int(value)
            done, total = GAME.set_veterancy(lv)
            label = {0: "无星", 1: "1 星老兵", 2: "3 星精英"}.get(lv, str(lv))
            if total == 0:
                return False, f"{name}: 当前没有选中任何单位"
            return True, f"{name}: {done}/{total} 个单位 → {label}"
        elif typ == "buildanywhere":
            on = bool(int(value))
            note = GAME.patch_build_anywhere(on)
            return True, f"{name}: {'已开启' if on else '已关闭'}（{note}）"
        elif typ == "repair":
            on = bool(int(value))
            REPAIR_STATE["active"] = on
            opts = action.get("options") or {}
            if not on:
                GAME.set_heal_pool(0, 0)
                return True, f"{name}: 已关闭"
            want_inf = bool(opts.get("infantry", True))
            want_veh = bool(opts.get("vehicle", True))
            want_bld = bool(opts.get("building", True))
            if not (want_inf or want_veh or want_bld):
                GAME.set_heal_pool(0, 0)
                return False, f"{name}: 步兵 / 坦克 / 建筑 都没有勾选"
            pool = HEAL_POOL_VALUE
            GAME.set_heal_pool(pool if want_inf else 0, pool if want_veh else 0)
            if want_bld:
                started, scanned, lists_ok, _newly = GAME.repair_all()
                REPAIR_STATE["last"] = (started, scanned, lists_ok)
            else:
                started = 0
            parts = []
            if want_inf:
                parts.append("步兵")
            if want_veh:
                parts.append("坦克")
            if want_bld:
                parts.append(f"建筑（本轮发起维修 {started} 个）")
            return True, f"{name}: 已开启 · 覆盖 {' / '.join(parts)}"
        else:
            return False, f"{name}: 未知类型 {typ}"
    except Exception as e:
        return False, f"{name}: {e}"



# ---------------------------------------------------------------------------
# 热键管理
# ---------------------------------------------------------------------------
ACTIONS = load_actions()
HK = None


def on_hotkey(action_id):
    action = next((a for a in ACTIONS if a.get("id") == action_id), None)
    if not action or not action.get("enabled", True):
        return
    if not GAME.connected():
        log(f"热键 [{format_hotkey(action.get('hotkey'))}] 触发，但游戏未连接")
        return
    # 随处建造是开关型：热键 = 切换状态
    if action.get("type") == "buildanywhere":
        action["value"] = 0 if int(action.get("value", 0)) else 1
        save_actions(ACTIONS)
    ok, msg = execute_action(action)
    log(f"[热键] {msg}" + ("" if ok else " (失败)"))



def hk_error(msg):
    log(f"[热键错误] {msg}")


def sync_lock_state():
    """把 ACTIONS 里的「锁定」意图同步到定时写回表。数值变化时必须调用。"""
    for a in ACTIONS:
        if a.get("type") == "money" and a.get("options", {}).get("lock"):
            LOCK_STATE[a["id"]] = {"active": True, "value": int(a.get("value", 0))}
        else:
            LOCK_STATE.pop(a["id"], None)


def register_hotkeys():
    """根据当前 ACTIONS 重新注册全局热键（快捷键固定，忽略配置内容）。"""
    if HK is None:
        return
    apply_fixed_hotkeys(ACTIONS)
    bindings = []
    for a in ACTIONS:
        if a.get("enabled", True) and a.get("hotkey", {}).get("key"):
            bindings.append((a["hotkey"], a["id"]))
    HK.register_all(bindings)
    sync_lock_state()



def tick_loop():
    """每 0.3 秒：把锁定金钱写回 + 自动维修己方对象。
    整体 try 包裹 + finally 重排定时器，避免任何异常打断循环链。"""
    try:
        REPAIR_STATE["ticks"] += 1
        if GAME.connected():
            for action_id, st in list(LOCK_STATE.items()):
                if not st.get("active"):
                    continue
                try:
                    GAME.write_money(st["value"])
                except Exception:
                    pass
            if REPAIR_STATE.get("active"):
                a = next((x for x in ACTIONS if x.get("type") == "repair"), None)
                opts = (a.get("options") if a else {}) or {}
                # 每轮续写回血池：换局/换玩家后 house 指针会变
                GAME.set_heal_pool(
                    HEAL_POOL_VALUE if opts.get("infantry", True) else 0,
                    HEAL_POOL_VALUE if opts.get("vehicle", True) else 0)
                if opts.get("building", True):
                    started, scanned, lists_ok, newly = GAME.repair_all()
                    REPAIR_STATE["last"] = (started, scanned, lists_ok)
                    REPAIR_STATE["last_error"] = None
                    # 只在建筑刚被打伤、首次发起维修时记一条，避免 tick 每秒刷屏
                    if newly:
                        log(f"[维修] 发起维修 {newly} 个残血建筑（当前共 {started} 个维修中）")
    except Exception as e:
        REPAIR_STATE["last_error"] = f"{type(e).__name__}: {e}"
    finally:
        threading.Timer(0.3, tick_loop).start()


# ---------------------------------------------------------------------------
# HTTP 路由
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    # HTTP/1.1 才能保持长连接，SSE 需要
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _stream_events(self):
        """SSE：把日志以事件流推给浏览器。
        - 连上先补发最近 50 条（含 seq / b，前端自行去重）
        - 之后有新日志立即推出，无新日志时每 15 秒发一次心跳注释保活
        - 客户端关闭会写失败，这里捕获后正常结束，线程回收
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")   # 防止反向代理缓冲
        self.end_headers()

        def emit(item):
            self.wfile.write(
                ("data: " + json.dumps(item, ensure_ascii=False) + "\n\n").encode("utf-8"))

        last_seq = 0
        try:
            for item in LOG[-50:]:
                emit(item)
                last_seq = item["seq"]
            self.wfile.flush()

            idle = 0.0
            while True:
                time.sleep(0.2)
                fresh = [x for x in LOG if x["seq"] > last_seq]
                if fresh:
                    for item in fresh:
                        emit(item)
                    self.wfile.flush()
                    last_seq = fresh[-1]["seq"]
                    idle = 0.0
                else:
                    idle += 0.2
                    if idle >= 15.0:          # 心跳，顺便探测连接是否已断
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        idle = 0.0
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                              # 浏览器关掉标签页 / 刷新，正常退出

    def _send(self, data, status=200, content_type="application/json; charset=utf-8"):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8") if isinstance(data, (dict, list)) else str(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, name, content_type):
        path = os.path.join(HERE, name)
        if not os.path.exists(path):
            self._send("Not Found", status=404, content_type="text/plain")
            return
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self._file("index.html", "text/html; charset=utf-8")
        elif path == "/api/status":
            self._send(GAME.status())
        elif path == "/api/money_read":
            try:
                self._send({"ok": True, "value": GAME.read_money()})
            except Exception as e:
                self._send({"ok": False, "msg": str(e)})
        elif path == "/api/veterancy":
            try:
                self._send({"ok": True, "value": GAME.read_veterancy_safe(),
                            "selected": len(GAME.selected_units()) if GAME.connected() else 0})
            except Exception as e:
                self._send({"ok": False, "msg": str(e)})
        elif path == "/api/actions":
            self._send({"actions": ACTIONS})
        elif path == "/api/log":
            self._send({"lines": LOG[-50:]})
        elif path == "/api/events":
            self._stream_events()
        elif path == "/api/debug_repair":
            try:
                self._send({"objs": GAME.debug_repair_dump()})
            except Exception as e:
                self._send({"ok": False, "msg": str(e)})
        elif path == "/api/config":
            self._send(GAME.get_cfg())
        else:
            self._send("Not Found", status=404, content_type="text/plain")

    def do_POST(self):
        path = self.path.split("?")[0]
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        try:
            req = json.loads(raw) if raw else {}
        except Exception:
            req = {}
        global ACTIONS
        try:
            if path == "/api/connect":
                r = GAME.connect()
                # 连上后把「自带状态」的开关型动作重新应用一遍
                if r.get("ok"):
                    for typ in ("buildanywhere", "repair"):
                        a = next((x for x in ACTIONS if x.get("type") == typ), None)
                        if a and a.get("enabled", True) and int(a.get("value", 0)):
                            ok2, msg2 = execute_action(a)
                            if not ok2:
                                log(f"[自动应用] {msg2}")
            elif path == "/api/disconnect":
                r = GAME.disconnect()
            elif path == "/api/action":
                action = req.get("action")
                if not action:
                    r = {"ok": False, "msg": "缺少 action"}
                else:
                    ok, msg = execute_action(action)
                    r = {"ok": ok, "msg": msg}
                    log(f"[手动] {msg}")
                    # 自带状态的开关型动作：立刻落盘，保证重连后能自动复现
                    if ok and action.get("type") in ("buildanywhere", "repair"):
                        for a in ACTIONS:
                            if a.get("id") == action.get("id"):
                                a["value"] = int(action.get("value", 0))
                                if action.get("type") == "repair" and "options" in action:
                                    a["options"] = action["options"]
                        save_actions(ACTIONS)
            elif path == "/api/action_update":
                # 单项即时更新：只改数值/选项，不重载热键（重载会短暂释放热键）
                aid = req.get("id")
                target = next((a for a in ACTIONS if a.get("id") == aid), None)
                if not target:
                    r = {"ok": False, "msg": f"未知动作 {aid}"}
                else:
                    old_enabled = target.get("enabled", True)
                    if "value" in req and req["value"] is not None:
                        target["value"] = int(req["value"])
                    if "options" in req:
                        target["options"] = req["options"] or {}
                    if "enabled" in req:
                        target["enabled"] = bool(req["enabled"])
                    apply_fixed_hotkeys(ACTIONS)
                    save_actions(ACTIONS)
                    sync_lock_state()
                    if target.get("enabled", True) != old_enabled:
                        register_hotkeys()   # 启用状态变了才需要动热键
                    r = {"ok": True, "msg": "已更新", "action": target}
            elif path == "/api/actions":
                ACTIONS = apply_fixed_hotkeys(req.get("actions", ACTIONS))
                save_actions(ACTIONS)
                register_hotkeys()
                r = {"ok": True, "msg": "配置已保存并重载热键", "actions": ACTIONS}
            elif path == "/api/actions/reset":
                ACTIONS = [dict(x) for x in DEFAULT_ACTIONS]
                save_actions(ACTIONS)
                register_hotkeys()
                r = {"ok": True, "actions": ACTIONS, "msg": "已恢复默认"}
            elif path == "/api/config":
                r = {"ok": True, "config": GAME.set_cfg(req)}
                register_hotkeys()
            else:
                self._send("Not Found", status=404, content_type="text/plain")
                return
        except Exception as e:
            r = {"ok": False, "msg": str(e)}
        log(f"{path} -> {'OK' if r.get('ok') else 'FAIL'} {r.get('msg', '')}")
        self._send(r)


def main():
    ok, msg = enable_debug_privilege()
    log(f"权限: {msg}")

    global HK
    HK = HotkeyManager(on_hotkey, hk_error)
    HK.start()
    register_hotkeys()
    log(f"已注册 {len(HK._registered)} 个全局热键")

    threading.Timer(0.3, tick_loop).start()

    port = 8777
    log(f"服务启动: http://127.0.0.1:{port}")
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    try:
        threading.Timer(0.8, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    except Exception:
        pass
    print(f"RA2 Yuri Trainer 已启动，请访问 http://127.0.0.1:{port}")
    print("按 Ctrl+C 退出")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")
        if HK:
            HK.stop()


if __name__ == "__main__":
    main()
