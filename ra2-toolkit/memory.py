# -*- coding: utf-8 -*-
"""
memory.py —— 红警2/YR 进程内存读写核心模块

通过 Windows API 附加到 gamemd.exe 进程，读取/写入内存。
不修改任何游戏文件，不注入 DLL，纯外部读写。
"""
import ctypes
import struct
from ctypes import wintypes

# ---------------------------------------------------------------------------
# Windows API 常量
# ---------------------------------------------------------------------------
PROCESS_ALL_ACCESS = 0x1F0FFF
PROCESS_VM_READ = 0x0010
PROCESS_VM_WRITE = 0x0020
PROCESS_VM_OPERATION = 0x0008
PROCESS_QUERY_INFORMATION = 0x0400

TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010

SE_DEBUG_NAME = "SeDebugPrivilege"
TOKEN_ADJUST_PRIVILEGES = 0x0020
TOKEN_QUERY = 0x0008
SE_PRIVILEGE_ENABLED = 0x00000002

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

# ---------------------------------------------------------------------------
# 结构体定义
# ---------------------------------------------------------------------------
class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class MODULEENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("th32ModuleID", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("GlblcntUsage", wintypes.DWORD),
        ("ProccntUsage", wintypes.DWORD),
        ("modBaseAddr", ctypes.POINTER(ctypes.c_byte)),
        ("modBaseSize", wintypes.DWORD),
        ("hModule", wintypes.HMODULE),
        ("szModule", wintypes.WCHAR * 256),
        ("szExePath", wintypes.WCHAR * 260),
    ]


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.DWORD)]


class LUID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]


class TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("PrivilegeCount", wintypes.DWORD),
                ("Privileges", LUID_AND_ATTRIBUTES * 1)]


# ---------------------------------------------------------------------------
# API 原型
# ---------------------------------------------------------------------------
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Module32FirstW.restype = wintypes.BOOL
kernel32.Module32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
kernel32.Module32NextW.restype = wintypes.BOOL
kernel32.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.ReadProcessMemory.restype = wintypes.BOOL
kernel32.ReadProcessMemory.argtypes = [wintypes.HANDLE, wintypes.LPCVOID,
                                       wintypes.LPVOID, ctypes.c_size_t,
                                       ctypes.POINTER(ctypes.c_size_t)]
kernel32.WriteProcessMemory.restype = wintypes.BOOL
kernel32.WriteProcessMemory.argtypes = [wintypes.HANDLE, wintypes.LPVOID,
                                        wintypes.LPCVOID, ctypes.c_size_t,
                                        ctypes.POINTER(ctypes.c_size_t)]

advapi32.OpenProcessToken.restype = wintypes.BOOL
advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.HANDLE)]
advapi32.LookupPrivilegeValueW.restype = wintypes.BOOL
advapi32.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR,
                                           ctypes.POINTER(LUID)]
advapi32.AdjustTokenPrivileges.restype = wintypes.BOOL
advapi32.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL,
                                           ctypes.POINTER(TOKEN_PRIVILEGES),
                                           wintypes.DWORD, ctypes.c_void_p,
                                           ctypes.POINTER(wintypes.DWORD)]


def enable_debug_privilege():
    """尝试给自己加上 SeDebugPrivilege，读系统进程内存需要。需要管理员权限。"""
    h_proc = kernel32.GetCurrentProcess()
    h_token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(h_proc, TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY,
                                     ctypes.byref(h_token)):
        return False, "OpenProcessToken 失败"
    luid = LUID()
    if not advapi32.LookupPrivilegeValueW(None, SE_DEBUG_NAME, ctypes.byref(luid)):
        kernel32.CloseHandle(h_token)
        return False, "LookupPrivilegeValue 失败"
    tp = TOKEN_PRIVILEGES()
    tp.PrivilegeCount = 1
    tp.Privileges[0].Luid = luid
    tp.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED
    ok = advapi32.AdjustTokenPrivileges(h_token, False, ctypes.byref(tp),
                                        ctypes.sizeof(tp), None, None)
    err = ctypes.get_last_error()
    kernel32.CloseHandle(h_token)
    if not ok or err:
        return False, "提升权限失败（请以管理员身份运行工具）"
    return True, "已获取调试权限"


def find_process(names):
    """
    按进程名查找 PID。names 可以是字符串或字符串列表（不区分大小写）。
    返回 (pid, 实际进程名) 或 (None, None)
    """
    if isinstance(names, str):
        names = [names]
    names = [n.lower() for n in names]
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == wintypes.HANDLE(-1).value or not snap:
        return None, None
    found = {}  # lower name -> (pid, actual name)
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                low = entry.szExeFile.lower()
                if low in names and low not in found:
                    found[low] = (entry.th32ProcessID, entry.szExeFile)
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    # Return by the priority order of `names`, not OS enumeration order.
    for n in names:
        if n in found:
            return found[n]
    return None, None


def get_module_base(pid, module_name):
    """获取指定进程中某个模块的基址。返回整数地址，失败返回 None。"""
    snap = kernel32.CreateToolhelp32Snapshot(
        TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return None
    try:
        entry = MODULEENTRY32W()
        entry.dwSize = ctypes.sizeof(MODULEENTRY32W)
        if kernel32.Module32FirstW(snap, ctypes.byref(entry)):
            while True:
                if entry.szModule.lower() == module_name.lower():
                    return ctypes.cast(entry.modBaseAddr, ctypes.c_void_p).value
                if not kernel32.Module32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return None


class ProcessMemory:
    """对单个进程的读写封装。"""

    def __init__(self, pid):
        self.pid = pid
        self.handle = kernel32.OpenProcess(PROCESS_ALL_ACCESS, False, pid)
        if not self.handle or self.handle == wintypes.HANDLE(-1).value:
            raise PermissionError(
                f"无法打开进程 {pid}（错误码 {ctypes.get_last_error()}）。"
                "请确认以管理员身份运行本工具。")

    def close(self):
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None

    def is_alive(self):
        if not self.handle:
            return False
        code = wintypes.DWORD()
        ok = kernel32.GetExitCodeProcess(self.handle, ctypes.byref(code))
        return bool(ok) and code.value == 259  # STILL_ACTIVE

    def read(self, address, size):
        buf = ctypes.create_string_buffer(size)
        nread = ctypes.c_size_t(0)
        if not kernel32.ReadProcessMemory(self.handle, ctypes.c_void_p(address),
                                          buf, size, ctypes.byref(nread)):
            raise OSError(f"读取内存失败 @ 0x{address:X}（错误码 {ctypes.get_last_error()}）")
        return buf.raw[:nread.value]

    def write(self, address, data):
        nwritten = ctypes.c_size_t(0)
        if not kernel32.WriteProcessMemory(self.handle, ctypes.c_void_p(address),
                                           data, len(data), ctypes.byref(nwritten)):
            raise OSError(f"写入内存失败 @ 0x{address:X}（错误码 {ctypes.get_last_error()}）")
        return nwritten.value

    def read_u32(self, address):
        return int.from_bytes(self.read(address, 4), "little", signed=False)

    def read_i32(self, address):
        return int.from_bytes(self.read(address, 4), "little", signed=True)

    def write_u32(self, address, value):
        return self.write(address, int(value).to_bytes(4, "little", signed=False))

    # ---- 字节级读写（用于代码补丁） ----
    def read_bytes(self, address, size):
        return self.read(address, size)

    def write_bytes(self, address, data):
        """写入任意字节。若目标页只读（.text 段），自动临时改页保护。"""
        data = bytes(data)
        old = self.unprotect(address, len(data))
        try:
            return self.write(address, data)
        finally:
            if old is not None:
                self.reprotect(address, len(data), old)

    def unprotect(self, address, size):
        """把目标页改成可读写执行，返回原保护值；失败返回 None。"""
        old = wintypes.DWORD(0)
        # PAGE_EXECUTE_READWRITE = 0x40
        ok = kernel32.VirtualProtectEx(self.handle, ctypes.c_void_p(address),
                                       ctypes.c_size_t(size), 0x40, ctypes.byref(old))
        return old.value if ok else None

    def reprotect(self, address, size, old_protect):
        prev = wintypes.DWORD(0)
        kernel32.VirtualProtectEx(self.handle, ctypes.c_void_p(address),
                                  ctypes.c_size_t(size), old_protect, ctypes.byref(prev))

    def read_u8(self, address):
        return self.read(address, 1)[0]

    def write_u8(self, address, value):
        return self.write(address, bytes([int(value) & 0xFF]))

    def read_float(self, address):
        return struct.unpack("<f", self.read(address, 4))[0]

    def write_float(self, address, value):
        return self.write(address, struct.pack("<f", float(value)))


if __name__ == "__main__":
    print("调试权限:", enable_debug_privilege())
    pid, name = find_process(["gamemd.exe", "ra2md.exe", "yuri.exe"])
    print("找到进程:", pid, name)
    if pid:
        base = get_module_base(pid, "gamemd.exe")
        print("gamemd 基址:", hex(base) if base else None)
