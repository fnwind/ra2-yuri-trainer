# -*- coding: utf-8 -*-
"""离线校验：补丁表里的 RVA / 原字节 / 补丁字节是否与 gamemd.exe 一致。

用法：
  python verify_patch.py                       # 自动探测 gamemd.exe
  python verify_patch.py "D:\\Games\\RA2\\gamemd.exe"   # 显式指定
  set GAMEMD_EXE=D:\\Games\\RA2\\gamemd.exe     # 或用环境变量
"""
import os
import struct
import sys

import server


def find_gamemd():
    """按优先级找 gamemd.exe：命令行参数 > 环境变量 > 脚本目录 > 常见安装目录。"""
    # 1) 命令行参数
    if len(sys.argv) > 1:
        p = os.path.expandvars(sys.argv[1].strip('"'))
        if os.path.isfile(p):
            return p
        print(f"[警告] 命令行指定的路径不存在：{p}")

    # 2) 环境变量
    env = os.environ.get("GAMEMD_EXE")
    if env and os.path.isfile(env):
        return env

    # 3) 脚本所在目录
    local = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gamemd.exe")
    if os.path.isfile(local):
        return local

    # 4) 常见安装目录（Retail / CnCNet / Steam / Origin）
    candidates = [
        os.path.join(os.environ.get("ProgramFiles", ""), "Red Alert 2 Yuri's Revenge", "gamemd.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Red Alert 2 Yuri's Revenge", "gamemd.exe"),
        os.path.join(os.environ.get("ProgramFiles", ""), "Steam", "steamapps", "common",
                     "red alert 2 yuri's revenge", "gamemd.exe"),
        os.path.join(os.environ.get("ProgramFiles", ""), "Origin Games",
                     "Command and Conquer Red Alert II", "gamemd.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "CNCNet", "yr", "gamemd.exe"),
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return None


PATH = find_gamemd()
if not PATH:
    print("[错误] 找不到 gamemd.exe。请任选一种方式指定：")
    print("  1) python verify_patch.py \"<gamemd.exe 完整路径>\"")
    print("  2) set GAMEMD_EXE=<gamemd.exe 完整路径>")
    print("  3) 把 gamemd.exe 放到本脚本同目录")
    raise SystemExit(1)

print(f"gamemd.exe = {PATH}\n")
with open(PATH, "rb") as f:
    pe = f.read()

e_lfanew = struct.unpack_from("<I", pe, 0x3C)[0]
coff = e_lfanew + 4
nsec, = struct.unpack_from("<H", pe, coff + 2)
optsize, = struct.unpack_from("<H", pe, coff + 16)
opt = coff + 20
image_base, = struct.unpack_from("<I", pe, opt + 28)
secs = []
so = opt + optsize
for i in range(nsec):
    off = so + i * 40
    vsize, vaddr, rawsize, rawptr = struct.unpack_from("<IIII", pe, off + 8)
    secs.append((vaddr, vsize, rawsize, rawptr))


def rva_to_off(rva):
    for vaddr, vsize, rawsize, rawptr in secs:
        if vaddr <= rva < vaddr + max(vsize, rawsize):
            return rawptr + (rva - vaddr)
    return None


print(f"imagebase = 0x{image_base:08X}")
ok_all = True
for key, label, off_b, on_b in server.BA_PATCH_TEMPLATES:
    rva = server.DEFAULT_CFG[key]
    o = rva_to_off(rva)
    cur = pe[o:o + len(off_b)]
    good = cur == off_b
    ok_all &= good
    print(f"[{'OK ' if good else 'BAD'}] {label:8} RVA=0x{rva:06X} VA=0x{image_base + rva:08X}")
    print(f"        文件读到 {cur.hex(' ')}  期望原版 {off_b.hex(' ')}")
    print(f"        将改为 {on_b.hex(' ')}  (长度 {len(on_b)} / 原来 {len(off_b)})")

print("\n全部匹配" if ok_all else "\n有不匹配，需修正")
