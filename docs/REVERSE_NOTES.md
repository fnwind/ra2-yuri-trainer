# 逆向笔记 — gamemd.exe (尤里的复仇 1.001)

> 目标文件：`gamemd.exe`，文件版本 1.11，映像基址 `0x00400000`
> 本文只记录**已实测验证**的结论，以及**已验证是错的**思路。改任何偏移前，请按第 1 节的方法重跑一次验证。

---

## 1. 通用定位套路（下次直接照做）

### 1.1 找 INI 键对应的结构体字段

1. 在 exe 里搜 `\0<键名>\0`（INI 键名在 `.data` 段以 `"键\0"` 形式存放）
2. 扫 `.text` 找 `push imm32`，其 imm32 等于该字符串的 VA
3. 读引用点上下文，找 `mov [reg+disp32], al/eax` —— **disp32 就是字段偏移**

实例：

```
push 0x0081AD04 ("UnitsGainSelfHeal")
...
mov [ebp+0x1568], eax          → UnitsGainSelfHeal = +0x1568
```

注意 `mov al,[reg+disp]` / `mov [reg+disp],al` 表示该字段是 **byte**，不要按 int 处理。

### 1.2 找「某个行为」的状态位（配合用户操作）

不要靠猜偏移。流程：

1. **先让该行为出现在游戏里**（用户点一下按钮 / 让单位受伤 / 发动维修）
2. **自动找出目标对象**：间隔采样所有对象的某个指标，数值正在变化的那个就是目标。
   例：维修中的建筑血量会上升，采样 3 秒即可定位，**不需要用户告知是哪一个**。
3. **与同类其他对象逐字节对比**（`0x000`-`0x1000`），取「只有目标非零、其余全 0」的偏移
4. **反向写入验证**：写 1 看是否触发行为
5. **务必测收尾**：行为结束后该标志是否被游戏自动清除（否则会一直挂着）

实例：建筑维修标志 `BuildingClass+0x6E8` 就是这样找到的。

### 1.3 找「代码补丁点」

1. 用行为特征（如"哪里能放建筑"）反查函数
2. **优先改条件跳转，不要改函数入口**：
   - 改 `jnz/jz` → `jmp` 或 `nop` 时，栈平衡不受影响
   - 改函数入口必须确认 `ret n` 的 n，否则参数无人清理 → 崩溃
3. 改跳转后要确认目标出口处的 `push/pop` 与函数序言**严格配对**

---

## 2. 关键地址链（已实测）

### 2.1 玩家与资源

```
base + 0x683D4C → HouseClass*         当前玩家
HouseClass + 0x30C  → 金钱  int32
```

### 2.2 选中对象

```
base + 0x68ECBC → 指针数组（每元素 4 字节）
base + 0x68ECC8 → 数量 int32
```

### 2.3 己方建筑列表

`HouseClass` 里有一排 `DynamicVectorClass`，布局 `vtable(4) + Items(4) + Count(4) + Capacity(4) ...`，**每组 0x18**：

```
house + 0x050, 0x068, 0x080, 0x098, 0x0B0, 0x0C8,
        0x0E0, 0x0F8, 0x110, 0x128, 0x140     （共 11 组）
```

- 这批列表装的是**建筑**（步兵/车辆不在这里，见 2.5）
- `house + 0x254`（vtable `0x7F3FE8`）**不是 Techno 列表**，硬写会破坏内存，必须跳过
- 校验方式：抽样前 4 个元素，需满足 `0 < Type+0xA0 <= 1e6` 且 `0 <= Health <= Type+0xA0`

### 2.4 对象字段（ObjectClass）

```
+0x06C  int32  Health             当前血量，写入立即生效
+0x070  int32  EstimatedHealth    AI 估算值，平滑跟随 Health —— 不是上限！
+0x150  float  Veterancy          0 = 无星, 1.0 = 老兵, 2.0 = 精英三星
+0x520  void*  Type               TechnoTypeClass 指针
+0x6E8  byte   IsRepairing        （建筑专用）维修中标志
+0x1180 byte   建造范围/可放置相关（BuildingClass）
```

典型 vtable：

| 类别 | vtable |
|------|--------|
| 建筑 | `0x007E3EBC` |
| 步兵 | `0x007EB058` |
| 车辆 | `0x007F5C70` |

### 2.5 Type 字段（TechnoTypeClass / BuildingTypeClass）

```
+0x0A0   int32  MaxHealth (Strength)    真实血量上限，不随当前血量变化
+0x1564  int32  InfantryGainSelfHeal    医院 → 全部步兵回血
+0x1568  int32  UnitsGainSelfHeal       机械商店 → 全部车辆回血
+0x16A9  byte   UnitRepair
+0x16C1  byte   Hospital
+0x16C2  byte   Armory
+0x1703  byte   PlaceAnywhere
```

### 2.6 回血池（引擎原生，等价于占领中立建筑）

游戏每帧遍历己方建筑，把类型属性累加到玩家身上：

```
mov eax,[building+0x520]     ; Type
mov ecx,[eax+0x1564]         ; InfantryGainSelfHeal
add [eax+0x164], ecx         ; → 步兵池

mov ecx,[eax+0x1568]         ; UnitsGainSelfHeal
add [eax+0x168], ecx         ; → 车辆池
```

- `HouseClass + 0x164` = 每个己方步兵每帧回多少血
- `HouseClass + 0x168` = 每个己方车辆每帧回多少血
- **写 1 就等于「拥有 1 座科技医院 / 1 座科技机械商店」**，速率与原生一致
- 两个池都持久、不被消耗；到对象自己的上限就停，由引擎 clamp
- 键大于 1 相当于多座同类建筑叠加（游戏本身支持叠加）

实测数据：

```
步兵 pool=2 → 10 → 50 → 90 → 125（上限），约每 0.7s +40
车辆 pool=1 → 63 → 68 → 73，约每 1s +5
```

### 2.7 建筑维修标志

```
BuildingClass + 0x6E8  byte  = 1 表示维修中
```

- 写 1 → 引擎开始维修（**扣钱**、显示扳手、血量渐进上升）
- **修满后游戏自动清回 0**，不需要我们善后
- 实测：`375 → 399 → 431 → 463`；满血后 `675 → 715 → 747 → 750`，flag `1 → 0`

### 2.8 地形物件（树木 / 冰 / 箱子 / 矿）

**RTTI 已确认**：`.?AVTerrainClass@@`（`vtable[-1]` → TypeDescriptor）。
TerrainClass 是**四重继承**，对象起始处连着 4 个 vtable 槽（offset 0/4/8/12 的基类子对象）：

```
+0x000 = 0x007F522C   ← 主 vtable（offset 0）
+0x004 = 0x007F5200
+0x008 = 0x007F5224
+0x00C = 0x007F521C   ← ★ 这个最显眼，但它是第 4 个基类槽，不是对象起点！
```

**致命陷阱**：全进程扫 `0x007F521C` 能找到所有物件，但那个地址是**对象起点 +0xC**。
早期所有偏移都据此少算了 `0xC`（`+0x60`→其实是 `+0x6C`，`+0x90`→`+0x9C`…）。
**正确做法：从容器数组（见下）拿到的指针才是对象起点。**

**对象（相对对象起点）**

```
+0x000      主 vtable
+0x010  u32 = Object ID（如 0x0FC734）
+0x060      = 某标志（攻击后会清零）
+0x06C u32  = Health（当前血量）★ 和建筑类同一个偏移
+0x070 u32  = 上限相关（255）
+0x090      = 子对象字段
+0x09C u32  = 世界坐标 X（1/256 格）
+0x0A0 u32  = 世界坐标 Y（1/256 格）
+0x0C8 ptr  = TerrainType*  ★（早期误记为 +0xBC）
```

**类型（TerrainType，vtable `0x007F5458`）**

```
+0x024 = 名字（内嵌 char 数组，"TREE01"/"TIBTRE01"/"ICE01"/"BOXES09"）
+0x0A0 = Strength（树实测 200）
```

**权威容器（比扫 vtable 更快更准）**

```
0x00A8E988 = DynamicVectorClass<TerrainClass*>   （RTTI 已确认）
  +0x04 = Items 数组指针
  +0x08 = Capacity
  +0x10 = Count        ★ 真正的 count 在 +0x10，不是 +0x08
0x00A8E9A8 = DynamicVectorClass<AnimClass*>      （动画/特效容器）
```

**地图格（Grid）**

```
MapClass = 0x0087F7E8
MapClass+0x13C = CellClass*[] 数组基址（262144 项 = 512×512）
MapClass+0x140 = 262144
索引 = (Y>>8) * 512 + (X>>8)        ← 见 0x565730
cell +0x0E4 = 该格的 TerrainClass*  ← 删树时清 0
cell +0x0EC = 1（有树）/ 7（无树）
cell +0x122 = byte 计数
cell +0x124 = dword 标志，删树时 &= ~0x40
```

**实测**：237 个物件，226 棵 `TREE01~TREE19`，其余矿苗等。

**引擎销毁地形物件的官方流程（远程调用已验证安全）**

```
AnimClass 容器里会临时新增对象；对象本身走
  vtable[8] = 0x0071D350  scalar deleting destructor
      call 0x0071B7AD  析构体：从容器 Remove + 设标志 + 清 cell
      call 0x006A8B40  operator delete
远程调用 shellcode：push 1; mov ecx,<obj>; call 0x71D350; ret 4
实测：对象消失、地形容器 count 自减、游戏稳定。
```

**未解决：删除后画面不自动刷新**
- 树画在地表缓存里；引擎攻击树/坦克炮击时会额外生成一个 `AnimClass`（特效），
  特效绘制过程顺带触发该格重绘 —— 这才是"打掉树画面自动消失"的真正原因
- 直接调 deleter 只删对象、不生成那种特效 → 画面要等格子离开视口再回来才刷新
- 排除的"重绘开关"：MapClass +0x074/0x078/0x07C 三个镜像计数器（删树 +4，但手动改无效）、
  cell +0x120 的 bit16、方向键抖动（用户明确否决）、极小鼠标拖动（格子未离开视口，无效）
- `0x4D7D50` 是 TechnoClass::Take_Damage，对树调用会崩（树不是 TechnoClass）——**别再试**
- `CellClass vtable[8]` → `0x487E80` → `0x47BB60` 是 cell 的**析构/清理**（重建基类 vtable + 清 `+0xE4`），
  不是重绘函数，别指望它刷画面
- `0x421EA0` = AnimClass 构造函数（被调 145 次），`push 0x600` 是常见动画参数；
  复刻"攻击特效"理论可行但参数多、风险高，未实测

**结论（给产品决策）**：用户实测「随处建造」**本来就能在有树的地方摆建筑**，
所以清树不是功能阻碍、纯属视觉美化。自动无感重绘在纯外部内存读写下成本过高，
建议交付形态 = 安全删除对象 + 提示用户滚一下画面（或干脆不做）。

---

## 3. 代码补丁点

### 3.1 随处建造（两处，改条件跳转，可字节还原）

**基地范围（主关口）**

```
0x004A8EC3   0F 85 93 01 00 00   jnz 0x004A905C
        →    E9 94 01 00 00 90   jmp
```

被跳过的出口正好是配对的收尾：

```
0x004A905C   5F                  pop edi
0x004A905D   B0 01               mov al,1        ← 返回"可以放"
0x004A905F   5E                  pop esi
0x004A9060   83 C4 20            add esp,0x20
0x004A9063   C2 10 00            ret 0x10
```

`push esi/push edi/sub esp,0x20` 在函数开头，与此处收尾严格配对，**栈平衡**。

**地形校验**

```
0x00464AC0   8A 81 03 17 00 00   mov al,[ecx+0x1703]   ; PlaceAnywhere
0x00464AC8   74 05               jz +5
        →    90 90
```

---

## 4. 已排除的错误路径（**别再试**）

| 错误假设 | 实测结果 |
|---|---|
| `+0x070` 是 MaxHealth | 错。它跟随 Health 缩放（1000→50 时它也变 50） |
| `+0x544` 是 MaxHealth | 错。同样跟随缩放 |
| 用「`Health == EstimatedHealth`」判断满血，据此采样上限 | **错。** EstimatedHealth 平滑跟随，残血时两者照样相等，于是把残血值当成上限 → 表现为"修了一点但永远修不满" |
| `0x464AC0`（CanPlaceAt）是放置主关口 | 错。整份 `.text` 里**没有任何直接 `call`**，只在 rdata `0x7E4618` 出现一次（虚表槽）。单改它 → 实测无效 |
| `Type->RepairStep`(+0x16CC) 控制维修 | 错。19 种建筑类型全为 0，`test al,al / jz` 直接跳过整段 |
| `BuildingClass+0x6E4` 是维修标志 | 错。原值本来就是 1 |
| `BuildingClass+0x083` 是维修标志 | 错。写 1 后血量纹丝不动 |
| `0x0087E294`（对象 +0x048/+0x05C 指向它）是类型对象 | 不是。所有建筑都指向它，是某个全局结构 |
| RTTI 可用来识别对象类 | 这份 exe 用 `/GR-` 编译，没有 CompleteObjectLocator 表，vtable 前取不到类名 |
| `MapClass+0x90` 是挂物件的 CellClass 数组 | 错。它是 3600 个 `0x24` 字节的粗格（对应 `0x7ED5A0`，全进程共 4950 个 = 3600+900+450），**里面没有任何对象指针**，建筑指针在里面 0 命中 |
| 对象里存着指向自己 cell 的指针 | 错。扫建筑对象前 `0x1000` 字节，指向 cell 区的命中都是 `Owner(House*)` 和固定全局 |
| `MapClass+0x68 = 0x116EB930` / `+0x6C = 14641` 是 121×121 的 CellClass 数组 | 错。那块**全是 dword `7`**，是地形高度/通行表，不是格子 |
| `0x1018A000` 那批 `TREE01`… 是运行期 Type | 错。那是 `art.ini` 的**原始条目表**（名字在 `+0x30`、间隔 `0x170`），全进程没有任何对象指向它 |
| 名字偏移对所有人都是 `+0x30` | 错。运行期 Type 名字在 **`+0x24`**（`GACNST`/`GAPOWR`/`TREE01` 全部吻合） |
| 地形对象 `Type` 在 `+0x1AC` | **半错，最坑的一条。** 以 `0x7F521C` 槽为基准时，`+0x1AC` 确实读得出正确名字，但那是**下一个对象**的 Type（`0x1AC = 0xF0 + 0xBC`）。以该槽为基准应是 `+0xBC`，换算成对象起点是 `+0xC8` —— 两者是同一处，别混用坐标系。判据：相邻对象间距必须是 `0xF0` |
| `MapClass` 尾部 `0x0E8xxxxx` 是指向地形容器的指针 | 错。那是音频/资源对象（能读到 `Music Stream` 字样） |
| `0x7F521C` 是 TerrainClass 对象起点 | 错。那是第 4 个基类槽（对象 `+0xC`）。对象起点从容器数组取 |
| 地形容器的 `Count` 在 `+0x08` | 错。`+0x08` 是 Capacity，Count 在 **`+0x10`** |
| 删树后画面不刷新是"血量/标志没清干净" | 错。cell 清到和引擎删完一模一样，画面仍不刷新。是**地表缓存**问题 |
| 手动把 MapClass `+0x074/+0x078/+0x07C` 计数器 +4 能触发重绘 | 错。那只是统计值（删树时确实 +4），手动改无视觉效果 |
| 给 cell `+0x120` 补 bit16 能触发重绘 | 错。补到与引擎删后一致，画面仍不刷新 |
| 方向键左右抖动 / 鼠标拖 2 像素触发重绘 | 用户明确否决（影响体验）；且 2 像素不足以让格子离开视口，无效 |
| 对树调用 `0x4D7D50`（Take_Damage） | **会崩游戏**。那是 TechnoClass 的方法，树是 TerrainClass |

**教训**：
1. 「满血时两个字段相等」是**最危险的信号** —— 平滑跟随字段在残血时也会相等
2. 单看静态引用数量就能排除错误关口（0 处 `call` 的一定不是主路径）
3. 写任何标志位前，先读它的**原值**（`+0x6E4` 原值就是 1）
4. **偏移差恰好等于对象大小**时，说明读到了邻居，不是自己。任何「结构内偏移」都要用「相邻对象间距」反证一遍
5. 找对象最好的入口是 **vtable**，不是「谁指向我」 —— 全进程扫 vtable 只要 5 秒（355 MB）

---

## 5. 调试手段

| 手段 | 用法 |
|------|------|
| `/api/debug_repair` | 返回每个建筑的 `cur / limit`，看上限判断对不对 |
| `/api/status` | 含 `ba_state`、`repair_active`、`repair_last`、`repair_ticks`（心跳，用来确认 tick 循环没断） |
| `ra2-yuri-trainer/verify_patch.py` | 离线校验补丁点字节与 `gamemd.exe` 是否一致，**不需要游戏运行** |
| dry-run | `repair_all(dry_run=True)` 只统计不写入，验证列表识别是否正确 |

---

## 6. 环境陷阱（本机实测）

- `Ctrl+Alt+字母` 全部被输入法占用；全局热键改用 `Alt+单字母`
- `RegisterHotKey(hwnd=NULL)` 必须与消息循环**在同一线程**；跨线程注册用 `PostThreadMessageW` 投递
- `RegisterHotKey` 是异步完成的，日志里的"已注册 N 个"必须用 `Event` 等注册真正完成，否则永远是 0
- 补丁 `.text` 段需要先 `VirtualProtectEx` 改成可写，写完还原
- 游戏需以管理员身份启动，否则 `OpenProcess` 拿不到足够权限
