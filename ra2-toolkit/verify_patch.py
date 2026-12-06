# -*- coding: utf-8 -*-
"""离线校验：补丁表里的 RVA / 原字节 / 补丁字节是否与 gamemd.exe 一致。"""
import struct
import server

PATH = r"D:\Red Alert 2 Yuri's Revenge\gamemd.exe"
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
