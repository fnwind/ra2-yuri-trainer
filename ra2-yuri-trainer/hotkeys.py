# -*- coding: utf-8 -*-
"""
hotkeys.py —— Windows 全局热键（纯 ctypes）

用 RegisterHotKey(hwnd=NULL) 把热键注册到专用线程的消息队列，
该线程跑 GetMessage 循环接收 WM_HOTKEY。这样游戏全屏时也能触发。
"""
import ctypes
import threading
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_APP_REGISTER = 0x8001
WM_QUIT = 0x0012

VK_NAMES = {0x08:"Backspace",0x09:"Tab",0x0D:"Enter",0x1B:"Esc",0x20:"Space",
            0x21:"PageUp",0x22:"PageDown",0x23:"End",0x24:"Home",0x25:"Left",
            0x26:"Up",0x27:"Right",0x28:"Down",0x2D:"Insert",0x2E:"Delete"}
for _i in range(10): VK_NAMES[0x30+_i] = str(_i)
for _c in range(26): VK_NAMES[0x41+_c] = chr(0x41+_c)
for _i in range(1,13): VK_NAMES[0x6F+_i] = f"F{_i}"
for _i in range(10): VK_NAMES[0x60+_i] = f"Num{_i}"


class MSG(ctypes.Structure):
    _fields_ = [("hwnd",wintypes.HWND),("message",wintypes.UINT),
                ("wParam",wintypes.WPARAM),("lParam",wintypes.LPARAM),
                ("time",wintypes.DWORD),("pt",wintypes.POINT)]


kernel32.GetCurrentThreadId.restype = wintypes.DWORD
kernel32.GetCurrentThreadId.argtypes = []
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.LONG
user32.PeekMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL


def format_hotkey(hk):
    if not hk or not hk.get("key"): return "未设置"
    p=[]
    if hk.get("ctrl"): p.append("Ctrl")
    if hk.get("alt"): p.append("Alt")
    if hk.get("shift"): p.append("Shift")
    if hk.get("win"): p.append("Win")
    k=int(hk["key"]); p.append(VK_NAMES.get(k, chr(k) if 32<=k<127 else f"0x{k:X}"))
    return "+".join(p)


def parse_hotkey(hk):
    mod = MOD_NOREPEAT
    if hk.get("alt"): mod |= MOD_ALT
    if hk.get("ctrl"): mod |= MOD_CONTROL
    if hk.get("shift"): mod |= MOD_SHIFT
    if hk.get("win"): mod |= MOD_WIN
    return mod, int(hk["key"])


class HotkeyManager:
    def __init__(self, on_trigger, on_error=None):
        self.on_trigger = on_trigger
        self.on_error = on_error or (lambda m: None)
        self._thread = None
        self._thread_id = None
        self._ready = None
        self._done = threading.Event()   # 一轮注册完成的信号
        self._registered = []   # [(hotkey, action_id)] 已成功注册
        self._pending = []      # 待注册列表

    def start(self):
        if self._thread and self._thread.is_alive(): return
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="HotkeyManager")
        self._thread.start()
        self._ready.wait(timeout=3)

    def _run(self):
        self._thread_id = kernel32.GetCurrentThreadId()
        # Force message queue creation
        probe = MSG()
        user32.PeekMessageW(ctypes.byref(probe), None, 0, 0, 0)
        self._ready.set()

        msg = MSG()
        while True:
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0: break
            if msg.message == WM_APP_REGISTER:
                self._do_register()
            elif msg.message == WM_HOTKEY:
                idx = int(msg.wParam)
                if 0 <= idx < len(self._registered):
                    action_id = self._registered[idx][1]
                    try:
                        self.on_trigger(action_id)
                    except Exception as e:
                        self.on_error(f"热键动作 {action_id} 执行失败: {e}")

    def _do_register(self):
        """在热键线程内注册（hwnd=NULL，消息发到本线程队列）。"""
        try:
            for i, (hk, action_id) in enumerate(self._pending):
                mod, vk = parse_hotkey(hk)
                if user32.RegisterHotKey(None, i, mod, vk):
                    self._registered.append((hk, action_id))
                else:
                    self.on_error(
                        f"热键注册失败: {format_hotkey(hk)} -> {action_id}"
                        f"（错误码 {ctypes.get_last_error()}，可能被其他程序占用）")
        finally:
            self._done.set()

    def register_all(self, bindings):
        self.unregister_all()
        if not self._thread or not self._thread.is_alive():
            self.start()
        if self._ready: self._ready.wait(timeout=3)
        self._pending = [(hk, aid) for hk, aid in bindings if hk and hk.get("key")]
        self._registered = []
        self._done.clear()
        # 投递注册请求到热键线程，确保注册与消息循环同线程
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_APP_REGISTER, 0, 0)
            self._done.wait(timeout=3)   # 等注册真正完成，调用方拿到的计数才是准的
        else:
            self._do_register()

    def unregister_all(self):
        for i in range(len(self._registered)):
            user32.UnregisterHotKey(None, i)
        self._registered = []

    def stop(self):
        self.unregister_all()
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread = None
        self._thread_id = None
