"""LAN P2P Chat & File Sharing — Giao diện Modern Dark (Slate / Indigo).

Mỗi người dùng chạy CÙNG MỘT chương trình này (không cần bật server trung tâm):
    py -X utf8 p2p_chat.py --name "Minh Khang" --port 5001
    py -X utf8 p2p_chat.py --name "Thái Hoà" --port 5002

File này CHỈ là tầng giao diện: mọi thao tác mạng đi qua API của `P2PNode`.
Logic TCP/UDP, các luồng nền và hàm gửi/nhận nằm nguyên trong p2p_node.py, discovery.py,
protocol.py, transport.py. Sự kiện mạng được đọc từ hàng đợi mỗi 40 ms trên luồng Tk nên
giao diện không bao giờ bị treo khi socket đang lắng nghe hoặc đang truyền file.

Cấu trúc file (chỉnh giao diện ở mục 1):
    1. Design tokens   — Theme (màu), Metrics (kích thước), FontSet (font)
    2. Tiện ích hệ thống — DPI, thanh tiêu đề tối, IME tiếng Việt, tham số dòng lệnh
    3. Widget tùy biến   — RoundedPanel, PillButton, StatusBadge, Avatar, ChatBubble, PeerList
    4. P2PChatGUI        — bố cục, lệnh /list /chat /send /status /help /leave /quit, xử lý sự kiện
"""

import argparse
import ctypes
from datetime import datetime
import gc
import io
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, font as tkfont, ttk
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from discovery import DEFAULT_UDP_PORT
from p2p_node import (
    ChatRecord,
    P2P_EVENT_CHAT,
    P2P_EVENT_CONNECTED,
    P2P_EVENT_DISCONNECTED,
    P2P_EVENT_ERROR,
    P2P_EVENT_FILE_PROGRESS,
    P2P_EVENT_FILE_RECEIVED,
    P2P_EVENT_FILE_SENT,
    P2P_EVENT_PEER_DISCOVERED,
    P2P_EVENT_PEER_LEFT,
    P2P_EVENT_PEER_STATUS,
    P2PEvent,
    P2PNode,
    PeerConversation,
)
from protocol import FILE_CHUNK_SIZE, MAX_FILE_SIZE, VALID_PEER_STATUSES, make_message
from transport import MAX_SIZE

try:
    from PIL import Image, ImageTk

    HAS_PIL = True
except Exception:
    HAS_PIL = False

POLL_INTERVAL_MS = 40
MAX_PREVIEW_DIM = 300
MAX_LOG_LINES = 400
DEFAULT_PORT_CANDIDATES = range(5001, 5030)
IMAGE_EXTENSIONS = {".png", ".gif", ".jpg", ".jpeg", ".bmp", ".webp"}


# =============================================================================
# 1. DESIGN TOKENS — đổi màu / kích thước / font toàn bộ ứng dụng tại đây
# =============================================================================


class Theme:
    """Bảng màu Modern Dark (Slate + Indigo)."""

    # Nền
    BG = "#0F172A"  # Nền chính vùng chat
    BG_DEEP = "#0A1020"  # Network Log, ô nhập địa chỉ
    SURFACE = "#1E293B"  # Sidebar
    CARD = "#162033"  # Thẻ trong sidebar, thẻ hệ thống
    ELEVATED = "#273449"  # Bong bóng nhận, thanh nhập tin
    ELEVATED_HOVER = "#334155"
    BORDER = "#2A3A55"
    ROW_HOVER = "#243149"
    ROW_SELECTED = "#2A3360"

    # Màu nhấn
    ACCENT = "#6366F1"
    ACCENT_HOVER = "#4F46E5"
    ACCENT_PRESSED = "#4338CA"
    ACCENT_META = "#C7D2FE"

    # Trạng thái kết nối
    SUCCESS = "#22C55E"
    SUCCESS_SOFT = "#0F2A1C"
    WARNING = "#F59E0B"
    WARNING_SOFT = "#2F2310"
    DANGER = "#EF4444"
    DANGER_SOFT = "#3A161B"
    DANGER_HOVER = "#4C1B22"
    DANGER_TEXT = "#FCA5A5"
    INFO = "#38BDF8"
    INFO_SOFT = "#0C2437"

    # Chữ
    TEXT = "#F8FAFC"
    TEXT_2 = "#CBD5E1"
    MUTED = "#94A3B8"
    FAINT = "#64748B"

    # Bong bóng tin nhắn
    BUBBLE_OUT = ACCENT
    BUBBLE_OUT_TEXT = "#FFFFFF"
    BUBBLE_OUT_META = "#C7D2FE"
    BUBBLE_IN = ELEVATED
    BUBBLE_IN_TEXT = TEXT
    BUBBLE_IN_META = MUTED

    # Network Log theo loại sự kiện
    LOG_COLORS = {
        "SYS": "#94A3B8",
        "UDP": "#A78BFA",
        "TCP": "#34D399",
        "FILE": "#60A5FA",
        "WARN": "#FBBF24",
        "ERR": "#F87171",
    }

    AVATAR_PALETTE = (
        "#6366F1",
        "#0EA5E9",
        "#10B981",
        "#F59E0B",
        "#EC4899",
        "#8B5CF6",
        "#14B8A6",
        "#F97316",
    )


class Metrics:
    """Kích thước ở mật độ 96 DPI — tự nhân theo tỉ lệ màn hình (125%, 150%, 175%...)."""

    SIDEBAR_WIDTH = 280
    GUTTER = 20  # Lề trái/phải vùng chat
    CARD_RADIUS = 12
    BUBBLE_RADIUS = 16
    BUBBLE_TAIL_RADIUS = 5
    BUTTON_RADIUS = 9
    BUBBLE_MAX_RATIO = 0.68  # Bong bóng rộng tối đa 68% khung chat
    WINDOW_SIZE = (1100, 720)
    MIN_WINDOW_SIZE = (700, 480)
    LOG_HEIGHT_LINES = 5


class FontSet:
    """Chọn font đẹp nhất có sẵn trên máy (Inter → Segoe UI…, JetBrains Mono → Cascadia → Consolas)."""

    UI_CANDIDATES = ("Inter", "Segoe UI Variable Text", "Segoe UI", "Roboto", "Helvetica Neue", "Arial")
    MONO_CANDIDATES = ("JetBrains Mono", "Cascadia Mono", "Cascadia Code", "Consolas", "Menlo", "Courier New")

    def __init__(self, root: tk.Misc) -> None:
        families = set(tkfont.families(root))
        ui = next((f for f in self.UI_CANDIDATES if f in families), "TkDefaultFont")
        mono = next((f for f in self.MONO_CANDIDATES if f in families), "TkFixedFont")

        def make(family: str, size: int, weight: str = "normal") -> tkfont.Font:
            return tkfont.Font(root=root, family=family, size=size, weight=weight)

        self.ui = make(ui, 11)
        self.ui_bold = make(ui, 11, "bold")
        self.small = make(ui, 9)
        self.small_bold = make(ui, 9, "bold")
        self.caption = make(ui, 8, "bold")
        self.title = make(ui, 14, "bold")
        self.brand = make(ui, 15, "bold")
        self.logo = make(ui, 9, "bold")
        self.body = make(ui, 12)
        self.meta = make(ui, 8)
        self.badge = make(ui, 8, "bold")
        self.icon = make(ui, 14)
        self.avatar = make(ui, 12, "bold")
        self.avatar_small = make(ui, 10, "bold")
        self.mono = make(mono, 10)
        self.mono_bold = make(mono, 11, "bold")
        self.mono_small = make(mono, 9)


# =============================================================================
# 2. TIỆN ÍCH HỆ THỐNG
# =============================================================================


def now_hhmmss() -> str:
    return datetime.now().strftime("%H:%M:%S")


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def measure_chat_bytes(text: str, sender: str = "") -> int:
    raw = json.dumps(
        make_message("chat", text=text, sender=sender, timestamp="00:00:00"),
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return len(raw)


def valid_port_or_zero(value: str) -> int:
    try:
        port = int(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError("Port phải là số nguyên") from err
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("Port phải nằm trong khoảng 0 đến 65535")
    return port


def valid_nonzero_port(value: str) -> int:
    port = valid_port_or_zero(value)
    if port == 0:
        raise argparse.ArgumentTypeError("Port UDP phải từ 1 đến 65535")
    return port


def pick_available_tcp_port(bind_host: str) -> int:
    """Ưu tiên chọn tự động cổng đẹp 5001..5029 nếu người dùng không truyền `--port`."""
    for candidate in DEFAULT_PORT_CANDIDATES:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((bind_host, candidate))
                return candidate
            except OSError:
                continue
    return 0


def enable_windows_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def enable_windows_dark_titlebar(window: tk.Misc) -> None:
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            hwnd = window.winfo_id()
        value = ctypes.c_int(1)
        for attr in (20, 19):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
            )
    except Exception:
        pass


def sync_windows_ime_font(widget: tk.Widget) -> None:
    """Đồng bộ font cho khung ghép từ IME Windows để không bị lệch cỡ chữ."""
    try:
        if widget.tk.call("tk", "windowingsystem") != "win32":
            return
        import ctypes.wintypes as wt

        class LOGFONTW(ctypes.Structure):
            _fields_ = [
                ("lfHeight", wt.LONG),
                ("lfWidth", wt.LONG),
                ("lfEscapement", wt.LONG),
                ("lfOrientation", wt.LONG),
                ("lfWeight", wt.LONG),
                ("lfItalic", wt.BYTE),
                ("lfUnderline", wt.BYTE),
                ("lfStrikeOut", wt.BYTE),
                ("lfCharSet", wt.BYTE),
                ("lfOutPrecision", wt.BYTE),
                ("lfClipPrecision", wt.BYTE),
                ("lfQuality", wt.BYTE),
                ("lfPitchAndFamily", wt.BYTE),
                ("lfFaceName", wt.WCHAR * 32),
            ]

        imm32 = ctypes.windll.imm32
        imm32.ImmGetContext.argtypes = [wt.HWND]
        imm32.ImmGetContext.restype = wt.HANDLE
        imm32.ImmReleaseContext.argtypes = [wt.HWND, wt.HANDLE]
        imm32.ImmReleaseContext.restype = wt.BOOL
        imm32.ImmSetCompositionFontW.argtypes = [wt.HANDLE, ctypes.POINTER(LOGFONTW)]
        imm32.ImmSetCompositionFontW.restype = wt.BOOL

        font_spec = widget.cget("font")
        actual = tkfont.Font(root=widget, font=font_spec).actual()
        size = int(actual.get("size", 12))
        dpi = max(96.0, float(widget.winfo_fpixels("1i")))
        lf_height = -abs(size) if size < 0 else -int(round(abs(size) * dpi / 72.0))

        lf = LOGFONTW()
        lf.lfHeight = lf_height
        lf.lfWeight = 700 if actual.get("weight") == "bold" else 400
        lf.lfItalic = 1 if actual.get("slant") == "italic" else 0
        lf.lfCharSet = 1
        lf.lfFaceName = str(actual.get("family", "Segoe UI"))[:31]

        hwnd = widget.winfo_id()
        himc = imm32.ImmGetContext(hwnd)
        if himc:
            try:
                imm32.ImmSetCompositionFontW(himc, ctypes.byref(lf))
            finally:
                imm32.ImmReleaseContext(hwnd, himc)
    except Exception:
        pass


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="LAN Chat & File Sharing Peer-to-Peer (UDP Discovery + Direct TCP)"
    )
    parser.add_argument(
        "--name", "--n", default="Minh Khang", help="Tên hiển thị của bạn trên mạng LAN"
    )
    parser.add_argument(
        "--port",
        "--p",
        type=valid_port_or_zero,
        default=None,
        help="Cổng TCP lắng nghe của peer này (bỏ trống sẽ tự chọn 5001, 5002...)",
    )
    parser.add_argument(
        "--bind",
        "--b",
        default="0.0.0.0",
        help="Địa chỉ IPv4 bind cho TCP Acceptor (mặc định: 0.0.0.0)",
    )
    parser.add_argument(
        "--udp-port",
        "--u",
        type=valid_nonzero_port,
        default=DEFAULT_UDP_PORT,
        help=f"Cổng UDP Broadcast khám phá peer (mặc định: {DEFAULT_UDP_PORT})",
    )
    parser.add_argument(
        "--downloads",
        "--d",
        default="downloads",
        help="Thư mục tự động lưu các file nhận được (mặc định: downloads/)",
    )
    parser.add_argument(
        "--status",
        choices=sorted(VALID_PEER_STATUSES),
        default="online",
        help="Trạng thái hiện diện ban đầu (online hoặc away)",
    )
    return parser.parse_args(argv)


# =============================================================================
# 3. WIDGET TÙY BIẾN (Tkinter thuần — không cần cài thêm thư viện trên máy khác)
# =============================================================================


def _rounded_points(
    x1: float, y1: float, x2: float, y2: float, radii: Sequence[float]
) -> List[float]:
    """Toạ độ đa giác bo góc (dùng với smooth=True); radii = (trên-trái, trên-phải, dưới-phải, dưới-trái)."""
    limit = max(0.0, min((x2 - x1) / 2.0, (y2 - y1) / 2.0))
    tl, tr, br, bl = (max(0.0, min(float(r), limit)) for r in radii)
    return [
        x1 + tl, y1, x1 + tl, y1,
        x2 - tr, y1, x2 - tr, y1,
        x2, y1,
        x2, y1 + tr, x2, y1 + tr,
        x2, y2 - br, x2, y2 - br,
        x2, y2,
        x2 - br, y2, x2 - br, y2,
        x1 + bl, y2, x1 + bl, y2,
        x1, y2,
        x1, y2 - bl, x1, y2 - bl,
        x1, y1 + tl, x1, y1 + tl,
        x1, y1,
    ]


def _avatar_color(name: str) -> str:
    return Theme.AVATAR_PALETTE[sum(ord(ch) for ch in name) % len(Theme.AVATAR_PALETTE)]


def _initials(name: str) -> str:
    words = [w for w in name.strip().split() if w]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:1].upper()
    return (words[0][:1] + words[-1][:1]).upper()


def _wheel_steps(event: tk.Event) -> int:
    num = getattr(event, "num", None)
    if num == 4:
        return -1
    if num == 5:
        return 1
    delta = getattr(event, "delta", 0)
    if not delta:
        return 0
    steps = int(-delta / 120)
    return steps if steps else (-1 if delta > 0 else 1)


class RoundedPanel(tk.Canvas):
    """Khung bo góc; đặt widget con vào `panel.inner`."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        outer_bg: str,
        fill: str,
        radius: int,
        pad: int,
        border: str = "",
    ) -> None:
        super().__init__(master, bg=outer_bg, highlightthickness=0, bd=0, width=1, height=1)
        self._fill = fill
        self._radius = radius
        self._pad = pad
        self._border = border
        self._shape = self.create_polygon(
            0, 0, 1, 1, 0, 1, smooth=True, fill=fill, outline=border or fill, width=1
        )
        self.inner = tk.Frame(self, bg=fill)
        self._window = self.create_window(pad, pad, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._on_inner_configure, add="+")
        self.bind("<Configure>", self._on_configure, add="+")

    def _on_inner_configure(self, event: tk.Event) -> None:
        want_h = max(event.height, self.inner.winfo_reqheight()) + 2 * self._pad
        if int(float(self.cget("height"))) != want_h:
            self.configure(height=want_h)

    def _on_configure(self, event: tk.Event) -> None:
        w, h = max(2, event.width), max(2, event.height)
        self.itemconfigure(self._window, width=max(1, w - 2 * self._pad))
        want_h = self.inner.winfo_reqheight() + 2 * self._pad
        if want_h > 2 and int(float(self.cget("height"))) != want_h:
            self.configure(height=want_h)
            h = want_h
        r = self._radius
        self.coords(self._shape, *_rounded_points(1, 1, w - 1, h - 1, (r, r, r, r)))

    def set_border(self, color: str) -> None:
        self._border = color
        self.itemconfigure(self._shape, outline=color or self._fill)

    def set_fill(self, color: str) -> None:
        self._fill = color
        self.itemconfigure(self._shape, fill=color, outline=self._border or color)
        self.inner.configure(bg=color)


class PillButton(tk.Canvas):
    """Nút bo góc có hover / nhấn / vô hiệu hóa."""

    # variant: (nền, hover, nhấn, chữ, nền khi khóa, chữ khi khóa); None = trùng nền bên ngoài
    PALETTES: Dict[str, Tuple[Optional[str], str, str, str, Optional[str], str]] = {
        "primary": (Theme.ACCENT, Theme.ACCENT_HOVER, Theme.ACCENT_PRESSED, "#FFFFFF", "#2E3266", "#7C83B8"),
        "secondary": (Theme.ELEVATED, Theme.ELEVATED_HOVER, "#3B4A63", Theme.TEXT, "#1C2638", Theme.FAINT),
        "danger": (Theme.DANGER_SOFT, Theme.DANGER_HOVER, "#5E1F28", Theme.DANGER_TEXT, "#221519", "#6B4A4F"),
        "ghost": (None, Theme.ELEVATED, Theme.ELEVATED_HOVER, Theme.TEXT_2, None, Theme.FAINT),
        "segment_on": (Theme.ELEVATED, Theme.ELEVATED, Theme.ELEVATED_HOVER, Theme.TEXT, Theme.ELEVATED, Theme.FAINT),
        "segment_off": (None, Theme.ELEVATED, Theme.ELEVATED_HOVER, Theme.MUTED, None, Theme.FAINT),
    }

    def __init__(
        self,
        master: tk.Misc,
        text: str,
        command: Optional[Callable[[], None]] = None,
        *,
        outer_bg: str,
        font: tkfont.Font,
        variant: str = "secondary",
        padx: int = 14,
        pady: int = 7,
        radius: int = 9,
        min_width: int = 0,
    ) -> None:
        super().__init__(master, bg=outer_bg, highlightthickness=0, bd=0, cursor="hand2", takefocus=0)
        self._text = text
        self.command = command
        self._outer_bg = outer_bg
        self._font = font
        self._variant = variant
        self._padx = padx
        self._pady = pady
        self._radius = radius
        self._min_width = min_width
        self._enabled = True
        self._hover = False
        self._pressed = False
        self._shape = self.create_polygon(0, 0, 1, 1, 0, 1, smooth=True)
        self._label = self.create_text(0, 0, text=text, font=font, anchor="center")
        self._fit()
        self._paint()
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Configure>", lambda e: self._draw(e.width, e.height))

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    def _fit(self) -> None:
        w = max(self._min_width, self._font.measure(self._text) + 2 * self._padx)
        h = self._font.metrics("linespace") + 2 * self._pady
        self.configure(width=w, height=h)
        self._draw(w, h)

    def _draw(self, w: int, h: int) -> None:
        r = min(self._radius, h / 2.0)
        self.coords(self._shape, *_rounded_points(0, 0, max(2, w - 1), max(2, h - 1), (r, r, r, r)))
        self.coords(self._label, w / 2.0, h / 2.0)

    def _paint(self) -> None:
        fill, hover, pressed, fg, dis_fill, dis_fg = self.PALETTES[self._variant]
        if not self._enabled:
            color = dis_fill or self._outer_bg
            text_color = dis_fg
        elif self._pressed:
            color, text_color = pressed, fg
        elif self._hover:
            color, text_color = hover, fg
        else:
            color, text_color = fill or self._outer_bg, fg
        self.itemconfigure(self._shape, fill=color, outline=color)
        self.itemconfigure(self._label, fill=text_color)
        self.configure(cursor="hand2" if self._enabled else "arrow")

    def _on_enter(self, _e: tk.Event) -> None:
        self._hover = True
        self._paint()

    def _on_leave(self, _e: tk.Event) -> None:
        self._hover = False
        self._pressed = False
        self._paint()

    def _on_press(self, _e: tk.Event) -> None:
        if self._enabled:
            self._pressed = True
            self._paint()

    def _on_release(self, event: tk.Event) -> None:
        was_pressed = self._pressed
        self._pressed = False
        self._paint()
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        if was_pressed and inside and self._enabled:
            self.invoke()

    def invoke(self) -> None:
        if self._enabled and self.command is not None:
            self.command()

    def set_text(self, text: str) -> None:
        if text != self._text:
            self._text = text
            self.itemconfigure(self._label, text=text)
            self._fit()

    def set_enabled(self, enabled: bool) -> None:
        if bool(enabled) != self._enabled:
            self._enabled = bool(enabled)
            self._paint()

    def set_variant(self, variant: str) -> None:
        if variant != self._variant:
            self._variant = variant
            self._paint()

    def set_outer_bg(self, color: str) -> None:
        self._outer_bg = color
        self.configure(bg=color)
        self._paint()


class StatusBadge(tk.Canvas):
    """Huy hiệu trạng thái kết nối: ● CONNECTED / LISTENING / DISCONNECTED (có nhấp nháy)."""

    def __init__(self, master: tk.Misc, *, outer_bg: str, font: tkfont.Font, scale: float) -> None:
        super().__init__(master, bg=outer_bg, highlightthickness=0, bd=0, width=1, height=1)
        self._font = font
        self._scale = scale
        self._pulse_job: Optional[str] = None
        self._dot_on = True
        self._dot_id: Optional[int] = None
        self._color = Theme.FAINT
        self._soft = Theme.CARD
        self._state_key: Tuple[str, str, bool] = ("", "", False)

    def _s(self, v: float) -> int:
        return max(1, int(round(v * self._scale)))

    def set(self, text: str, color: str, soft: str, pulse: bool = False) -> None:
        key = (text, color, pulse)
        if key == self._state_key:
            return
        self._state_key = key
        self.stop()
        h = self._font.metrics("linespace") + self._s(10)
        dot = self._s(8)
        padx = self._s(12)
        w = padx + dot + self._s(8) + self._font.measure(text) + padx
        self.configure(width=w, height=h)
        self.delete("all")
        self.create_polygon(
            *_rounded_points(0, 0, w - 1, h - 1, (h / 2,) * 4), smooth=True, fill=soft, outline=soft
        )
        self._dot_id = self.create_oval(
            padx, h / 2 - dot / 2, padx + dot, h / 2 + dot / 2, fill=color, outline=color
        )
        self.create_text(padx + dot + self._s(8), h / 2, text=text, anchor="w", fill=color, font=self._font)
        self._color, self._soft = color, soft
        self._dot_on = True
        if pulse:
            self._pulse_job = self.after(550, self._pulse)

    def _pulse(self) -> None:
        self._pulse_job = None
        self._dot_on = not self._dot_on
        c = self._color if self._dot_on else self._soft
        try:
            if self._dot_id is not None:
                self.itemconfigure(self._dot_id, fill=c, outline=c)
            self._pulse_job = self.after(550, self._pulse)
        except tk.TclError:
            pass

    def stop(self) -> None:
        if self._pulse_job is not None:
            try:
                self.after_cancel(self._pulse_job)
            except Exception:
                pass
            self._pulse_job = None


class Avatar(tk.Canvas):
    """Ảnh đại diện tròn bằng chữ cái đầu + chấm trạng thái."""

    def __init__(self, master: tk.Misc, *, size: int, outer_bg: str, font: tkfont.Font) -> None:
        super().__init__(master, width=size, height=size, bg=outer_bg, highlightthickness=0, bd=0)
        self._size = size
        self._outer = outer_bg
        self._font = font
        self._state: Tuple[str, Optional[str], Optional[str], Optional[str]] = ("", None, None, None)

    def set(
        self,
        name: str,
        dot_color: Optional[str] = None,
        symbol: Optional[str] = None,
        fill: Optional[str] = None,
    ) -> None:
        state = (name, dot_color, symbol, fill)
        if state == self._state:
            return
        self._state = state
        self._redraw()

    def set_outer_bg(self, color: str) -> None:
        if color != self._outer:
            self._outer = color
            self.configure(bg=color)
            self._redraw()

    def _redraw(self) -> None:
        name, dot, symbol, fill = self._state
        s = self._size
        self.delete("all")
        color = fill or _avatar_color(name or "?")
        self.create_oval(1, 1, s - 1, s - 1, fill=color, outline=color)
        self.create_text(s / 2, s / 2, text=symbol or _initials(name), fill="#FFFFFF", font=self._font)
        if dot:
            d = s * 0.34
            x0 = s - d
            self.create_oval(x0 - 2, x0 - 2, s, s, fill=self._outer, outline=self._outer)
            self.create_oval(x0, x0, s - 2, s - 2, fill=dot, outline=dot)


class ChatBubble(tk.Canvas):
    """Bong bóng bo góc: tiêu đề (tùy chọn) + nội dung + dòng giờ/hành động; tự xuống dòng."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        outer_bg: str,
        fill: str,
        body: str,
        body_font: tkfont.Font,
        body_fg: str,
        meta: str = "",
        meta_font: Optional[tkfont.Font] = None,
        meta_fg: str = "",
        title: str = "",
        title_font: Optional[tkfont.Font] = None,
        title_fg: str = "",
        action_text: str = "",
        action_font: Optional[tkfont.Font] = None,
        action_fg: str = "",
        action_command: Optional[Callable[[], None]] = None,
        radii: Sequence[int] = (16, 16, 16, 16),
        padx: int = 12,
        pady: int = 8,
        gap: int = 4,
        border: str = "",
        max_width: int = 480,
        context_callback: Optional[Callable[[tk.Event, str], None]] = None,
        wheel_callback: Optional[Callable[[tk.Event], object]] = None,
        copy_text: str = "",
    ) -> None:
        super().__init__(master, bg=outer_bg, highlightthickness=0, bd=0, width=1, height=1)
        self._body = body
        self._title = title
        self._meta = meta
        self._action_text = action_text
        self._body_font = body_font
        self._meta_font = meta_font or body_font
        self._title_font = title_font or body_font
        self._action_font = action_font or self._meta_font
        self._radii = tuple(radii)
        self._padx, self._pady, self._gap = padx, pady, gap
        self._action_fg = action_fg

        self._shape = self.create_polygon(
            0, 0, 1, 1, 0, 1, smooth=True, fill=fill, outline=border or fill
        )
        self._title_id = (
            self.create_text(0, 0, text=title, font=self._title_font, fill=title_fg, anchor="nw")
            if title
            else None
        )
        self._body_id = self.create_text(0, 0, text=body, font=body_font, fill=body_fg, anchor="nw")
        self._meta_id = (
            self.create_text(0, 0, text=meta, font=self._meta_font, fill=meta_fg, anchor="ne")
            if meta
            else None
        )
        self._action_id = None
        if action_text and action_command is not None:
            self._action_id = self.create_text(
                0, 0, text=action_text, font=self._action_font, fill=action_fg, anchor="nw"
            )
            self.tag_bind(self._action_id, "<Button-1>", lambda _e: action_command())
            self.tag_bind(self._action_id, "<Enter>", lambda _e: self._hover_action(True))
            self.tag_bind(self._action_id, "<Leave>", lambda _e: self._hover_action(False))

        if context_callback is not None:
            text_to_copy = copy_text or body
            self.bind("<Button-3>", lambda e: context_callback(e, text_to_copy))
        if wheel_callback is not None:
            for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.bind(seq, wheel_callback)

        self.relayout(max_width)

    def _hover_action(self, on: bool) -> None:
        if self._action_id is not None:
            self.itemconfigure(self._action_id, fill=Theme.TEXT if on else self._action_fg)
            self.configure(cursor="hand2" if on else "arrow")

    @staticmethod
    def _natural_width(text: str, font: tkfont.Font) -> int:
        return max((font.measure(line) for line in text.split("\n")), default=0) + 2

    def relayout(self, max_width: int) -> None:
        padx, pady, gap = self._padx, self._pady, self._gap
        avail = max(40, max_width - 2 * padx)
        footer_w = 0
        if self._meta:
            footer_w += self._meta_font.measure(self._meta)
        if self._action_id is not None:
            footer_w += self._action_font.measure(self._action_text) + gap * 4
        content_w = max(
            self._natural_width(self._body, self._body_font),
            self._natural_width(self._title, self._title_font) if self._title else 0,
            footer_w,
        )
        inner_w = max(1, min(content_w, avail))

        y = pady
        if self._title_id is not None:
            self.itemconfigure(self._title_id, width=inner_w)
            self.coords(self._title_id, padx, y)
            bbox = self.bbox(self._title_id)
            y = (bbox[3] if bbox else y) + gap
        self.itemconfigure(self._body_id, width=inner_w)
        self.coords(self._body_id, padx, y)
        bbox = self.bbox(self._body_id)
        y = bbox[3] if bbox else y

        if self._meta_id is not None or self._action_id is not None:
            y += gap
            line_h = max(
                self._meta_font.metrics("linespace") if self._meta_id is not None else 0,
                self._action_font.metrics("linespace") if self._action_id is not None else 0,
            )
            if self._action_id is not None:
                self.coords(self._action_id, padx, y)
            if self._meta_id is not None:
                self.coords(self._meta_id, padx + inner_w, y)
            y += line_h

        w = inner_w + 2 * padx
        h = y + pady
        self.configure(width=w, height=h)
        self.coords(self._shape, *_rounded_points(0, 0, w - 1, h - 1, self._radii))


class _PeerRow(tk.Frame):
    """Một dòng peer: avatar + tên + IP:Port + huy hiệu (tin chưa đọc / away / TCP)."""

    def __init__(self, master: tk.Misc, owner: "PeerList", index: int) -> None:
        super().__init__(master, bg=Theme.SURFACE, cursor="hand2")
        self.owner = owner
        self.index = index
        self._hover = False
        self._selected = False
        self._data: Dict[str, object] = {}
        S, F = owner.S, owner.fonts
        self.columnconfigure(2, weight=1)

        self.strip = tk.Frame(self, bg=Theme.SURFACE, width=S(3))
        self.strip.grid(row=0, column=0, rowspan=2, sticky="ns")
        self.avatar = Avatar(self, size=S(36), outer_bg=Theme.SURFACE, font=F.avatar_small)
        self.avatar.grid(row=0, column=1, rowspan=2, padx=(S(9), S(10)), pady=S(7))
        self.name_label = tk.Label(self, bg=Theme.SURFACE, fg=Theme.TEXT, font=F.ui_bold, anchor="w")
        self.name_label.grid(row=0, column=2, sticky="sew", pady=(S(7), 0))
        self.sub_label = tk.Label(self, bg=Theme.SURFACE, fg=Theme.MUTED, font=F.mono_small, anchor="w")
        self.sub_label.grid(row=1, column=2, sticky="new", pady=(0, S(7)))
        self.badge = tk.Label(self, font=F.badge, padx=S(7), pady=S(1))
        self.badge.grid(row=0, column=3, rowspan=2, padx=(S(6), S(10)))

        for w in (self, self.strip, self.avatar, self.name_label, self.sub_label, self.badge):
            w.bind("<Button-1>", self._on_click, add="+")
            w.bind("<Enter>", self._on_enter, add="+")
            w.bind("<Leave>", self._on_leave, add="+")
            owner.bind_wheel(w)

    def apply(self, data: Dict[str, object], selected: bool) -> None:
        self._data = data
        self._selected = selected
        self._paint()

    def _paint(self) -> None:
        d = self._data
        if not d:
            return
        bg = Theme.ROW_SELECTED if self._selected else (Theme.ROW_HOVER if self._hover else Theme.SURFACE)
        presence = str(d.get("presence", "offline"))
        for w in (self, self.name_label, self.sub_label):
            w.configure(bg=bg)
        self.strip.configure(bg=Theme.ACCENT if self._selected else bg)
        dot = {"online": Theme.SUCCESS, "away": Theme.WARNING}.get(presence, Theme.FAINT)
        self.avatar.set_outer_bg(bg)
        self.avatar.set(str(d.get("name", "?")), dot_color=dot)
        self.name_label.configure(
            text=str(d.get("name", "")), fg=Theme.TEXT if presence != "offline" else Theme.MUTED
        )
        sub = f"{d.get('ip')}:{d.get('port')}"
        if d.get("connected"):
            sub += "  ·  ⚡ TCP"
        self.sub_label.configure(text=sub)

        unread = int(d.get("unread", 0) or 0)
        if unread > 0:
            self.badge.configure(text=f"{unread} mới", bg=Theme.DANGER, fg="#FFFFFF")
            self.badge.grid()
        elif presence == "away":
            self.badge.configure(text="AWAY", bg=Theme.WARNING_SOFT, fg=Theme.WARNING)
            self.badge.grid()
        elif presence == "offline":
            self.badge.configure(text="OFFLINE", bg=Theme.CARD, fg=Theme.FAINT)
            self.badge.grid()
        else:
            self.badge.grid_remove()

    def _on_click(self, _e: tk.Event) -> None:
        self.owner.select_index(self.index)

    def _on_enter(self, _e: tk.Event) -> None:
        if not self._hover:
            self._hover = True
            self._paint()

    def _on_leave(self, event: tk.Event) -> None:
        try:
            under = self.winfo_containing(event.x_root, event.y_root)
        except Exception:
            under = None
        if under is not None and str(under).startswith(str(self)):
            return
        if self._hover:
            self._hover = False
            self._paint()


class PeerList(tk.Frame):
    """Danh sách peer dạng thẻ; giữ API giống tk.Listbox (`size()`, `get(i)`) cho kiểm thử."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        fonts: FontSet,
        scale: float,
        on_select: Callable[[int], None],
    ) -> None:
        super().__init__(master, bg=Theme.SURFACE)
        self.fonts = fonts
        self._scale = scale
        self._on_select = on_select
        self._labels: List[str] = []
        self._rows: List[_PeerRow] = []

        self.canvas = tk.Canvas(self, bg=Theme.SURFACE, highlightthickness=0, bd=0, width=1, height=1)
        self.canvas.pack(fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=Theme.SURFACE)
        self._window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._sync_scrollregion, add="+")
        self.canvas.bind(
            "<Configure>", lambda e: self.canvas.itemconfigure(self._window, width=e.width), add="+"
        )

        self.empty_label = tk.Label(
            self.inner,
            text="📡  Đang dò tìm peer trên LAN…\nMở ứng dụng trên máy khác cùng Wi-Fi",
            bg=Theme.SURFACE,
            fg=Theme.MUTED,
            font=fonts.small,
            justify="center",
        )
        self.empty_label.pack(fill="x", pady=self.S(26))
        for w in (self.canvas, self.inner, self.empty_label):
            self.bind_wheel(w)

    def S(self, v: float) -> int:
        return max(1, int(round(v * self._scale)))

    def bind_wheel(self, widget: tk.Misc) -> None:
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(seq, self._on_wheel, add="+")

    def _on_wheel(self, event: tk.Event) -> str:
        if self.inner.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(_wheel_steps(event), "units")
        return "break"

    def _sync_scrollregion(self, _e: Optional[tk.Event] = None) -> None:
        self.canvas.configure(
            scrollregion=(0, 0, self.inner.winfo_reqwidth(), self.inner.winfo_reqheight())
        )

    # --- API tương thích tk.Listbox ---
    def size(self) -> int:
        return len(self._labels)

    def get(self, index: int) -> str:
        return self._labels[index]

    def select_index(self, index: int) -> None:
        if 0 <= index < len(self._labels):
            self._on_select(index)

    def set_rows(self, rows: List[Dict[str, object]], selected_index: Optional[int]) -> None:
        self._labels = [str(r["label"]) for r in rows]
        while len(self._rows) < len(rows):
            self._rows.append(_PeerRow(self.inner, self, len(self._rows)))
        while len(self._rows) > len(rows):
            self._rows.pop().destroy()
        for i, (row, data) in enumerate(zip(self._rows, rows)):
            row.index = i
            row.apply(data, selected=(i == selected_index))
            if not row.winfo_manager():
                row.pack(fill="x", padx=self.S(8), pady=(0, self.S(2)))
        if rows:
            self.empty_label.pack_forget()
        elif not self.empty_label.winfo_manager():
            self.empty_label.pack(fill="x", pady=self.S(26))
        self._sync_scrollregion()


# =============================================================================
# 4. GIAO DIỆN CHÍNH
# =============================================================================


_NON_TYPING_KEYSYMS = frozenset(
    {
        "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
        "Win_L", "Win_R", "Super_L", "Super_R", "Caps_Lock", "Num_Lock", "Scroll_Lock",
        "Escape", "Return", "KP_Enter", "Tab", "ISO_Left_Tab", "BackSpace", "Delete",
        "Insert", "Home", "End", "Prior", "Next", "Left", "Right", "Up", "Down",
        *(f"F{i}" for i in range(1, 13)),
    }
)

_BANNER_LEVELS = {
    "info": (Theme.INFO, Theme.INFO_SOFT, "ℹ"),
    "success": (Theme.SUCCESS, Theme.SUCCESS_SOFT, "✓"),
    "warning": (Theme.WARNING, Theme.WARNING_SOFT, "!"),
    "error": (Theme.DANGER, Theme.DANGER_SOFT, "⚠"),
}


class P2PChatGUI:
    """Giao diện P2P LAN Chat & File Sharing — Modern Dark, tối giản, dễ quay video demo."""

    def __init__(self, root: tk.Tk, node: P2PNode, auto_start_node: bool = True) -> None:
        self.root = root
        self.node = node
        if auto_start_node:
            self.node.start()

        self.scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
        self.fonts = FontSet(self.root)

        self._base_title = (
            f"LAN P2P Chat — {self.node.username} ({self.node.local_ip}:{self.node.tcp_port})"
        )
        self.root.title(self._base_title)
        self.root.configure(bg=Theme.BG)
        self.root.resizable(True, True)

        self._is_fullscreen = False
        self._ime_composing = False
        self._closed = False
        self._shutdown_thread: Optional[threading.Thread] = None
        self._poll_after_id: Optional[str] = None
        self._after_jobs: Dict[str, str] = {}

        self._peer_rows: List[PeerConversation] = []
        self._system_feed: List[ChatRecord] = []
        self._widget_refs: List[object] = []
        self._chat_widgets: List[tk.Widget] = []
        self._bubbles: List[Tuple[ChatBubble, str]] = []
        self._pending_chat_after_connect: Dict[str, List[str]] = {}
        self._connecting_keys: Set[str] = set()
        self._transfer_started: Dict[str, float] = {}
        self._last_line_dir: Optional[str] = None
        self._active_state: Optional[str] = None
        self._log_visible = True
        self._log_count = 0
        self._last_chat_width = 0

        self.direct_target_var = tk.StringVar(master=self.root)
        self.peer_count_var = tk.StringVar(master=self.root, value="0")
        self.progress_label_var = tk.StringVar(master=self.root, value="")
        self.progress_pct_var = tk.DoubleVar(master=self.root, value=0.0)
        self.progress_pct_text_var = tk.StringVar(master=self.root, value="0%")
        self.progress_detail_var = tk.StringVar(master=self.root, value="")
        self.byte_counter_var = tk.StringVar(master=self.root)
        self.log_count_var = tk.StringVar(master=self.root, value="0 sự kiện")

        self._setup_styles()
        self._build_layout()
        self._bind_events()
        self._refresh_status_controls()
        self._refresh_peer_sidebar()
        self._render_active_view()
        self._update_byte_counter()
        self._apply_dpi_safe_geometry()
        enable_windows_dark_titlebar(self.root)

        interval = getattr(self.node, "_broadcast_interval", 3.0)
        timeout = getattr(self.node, "_peer_timeout", 10.0)
        self._log("SYS", f"Khởi chạy P2P node '{self.node.username}' · peer_id={self.node.peer_id}")
        self._log("TCP", f"Acceptor đang lắng nghe {self.node.local_ip}:{self.node.tcp_port} (bind {self.node.bind_host})")
        self._log("UDP", f"Phát presence broadcast cổng {self.node.udp_port} mỗi {interval:g}s · loại peer sau {timeout:g}s")
        self._log("FILE", f"Tệp nhận được tự lưu vào {self.node.downloads_dir}")
        self._poll_after_id = self.root.after(POLL_INTERVAL_MS, self._poll_events)

    # ------------------------------------------------------------------
    # Tiện ích nội bộ
    # ------------------------------------------------------------------

    def S(self, px: float) -> int:
        """Đổi kích thước thiết kế (96 DPI) sang pixel thật theo tỉ lệ màn hình."""
        return max(1, int(round(px * self.scale)))

    def _schedule(self, name: str, delay_ms: int, callback: Callable[[], None]) -> None:
        self._cancel(name)
        if self._closed:
            return

        def run() -> None:
            self._after_jobs.pop(name, None)
            if not self._closed:
                callback()

        self._after_jobs[name] = self.root.after(delay_ms, run)

    def _cancel(self, name: str) -> None:
        job = self._after_jobs.pop(name, None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

    def _button(
        self,
        parent: tk.Misc,
        text: str,
        command: Optional[Callable[[], None]],
        *,
        outer_bg: str,
        variant: str = "secondary",
        small: bool = False,
        min_width: int = 0,
    ) -> PillButton:
        return PillButton(
            parent,
            text,
            command,
            outer_bg=outer_bg,
            font=self.fonts.small_bold if small else self.fonts.ui_bold,
            variant=variant,
            padx=self.S(10 if small else 14),
            pady=self.S(4 if small else 7),
            radius=self.S(7 if small else Metrics.BUTTON_RADIUS),
            min_width=min_width,
        )

    # ------------------------------------------------------------------
    # Style & Bố cục
    # ------------------------------------------------------------------

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        style.layout(
            "Slim.Vertical.TScrollbar",
            [("Vertical.Scrollbar.trough", {"children": [("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})], "sticky": "ns"})],
        )
        style.configure(
            "Slim.Vertical.TScrollbar",
            troughcolor=Theme.BG,
            background=Theme.ELEVATED,
            bordercolor=Theme.BG,
            lightcolor=Theme.ELEVATED,
            darkcolor=Theme.ELEVATED,
            gripcount=0,
            width=self.S(8),
        )
        style.map("Slim.Vertical.TScrollbar", background=[("active", Theme.ELEVATED_HOVER)])

        style.configure(
            "Accent.Horizontal.TProgressbar",
            troughcolor=Theme.ELEVATED,
            background=Theme.ACCENT,
            bordercolor=Theme.ELEVATED,
            lightcolor=Theme.ACCENT,
            darkcolor=Theme.ACCENT,
            thickness=self.S(6),
        )

        style.configure(
            "Field.TEntry",
            fieldbackground=Theme.BG_DEEP,
            foreground=Theme.TEXT,
            insertcolor=Theme.TEXT,
            bordercolor=Theme.BORDER,
            lightcolor=Theme.BORDER,
            darkcolor=Theme.BORDER,
            padding=(self.S(10), self.S(7)),
        )
        style.map(
            "Field.TEntry",
            bordercolor=[("focus", Theme.ACCENT)],
            lightcolor=[("focus", Theme.ACCENT)],
        )

    def _build_layout(self) -> None:
        self.root.columnconfigure(1, weight=1)
        self.root.rowconfigure(0, weight=1)
        self._ctx_menu = tk.Menu(
            self.root,
            tearoff=0,
            bg=Theme.ELEVATED,
            fg=Theme.TEXT,
            activebackground=Theme.ACCENT,
            activeforeground="#FFFFFF",
            bd=0,
            font=self.fonts.ui,
        )
        self._build_sidebar()
        self._build_main()

    def _build_sidebar(self) -> None:
        T, F, S = Theme, self.fonts, self.S
        pad = S(16)

        sb = tk.Frame(self.root, bg=T.SURFACE, width=S(Metrics.SIDEBAR_WIDTH))
        sb.grid(row=0, column=0, sticky="nsw")
        sb.grid_propagate(False)
        sb.columnconfigure(0, weight=1)
        sb.rowconfigure(3, weight=1)
        tk.Frame(self.root, bg=T.BORDER, width=1).grid(row=0, column=0, sticky="nse")

        # Logo & tên ứng dụng
        brand = tk.Frame(sb, bg=T.SURFACE)
        brand.grid(row=0, column=0, sticky="ew", padx=pad, pady=(S(18), S(14)))
        logo = tk.Canvas(brand, width=S(38), height=S(38), bg=T.SURFACE, highlightthickness=0, bd=0)
        logo.create_polygon(
            *_rounded_points(0, 0, S(38) - 1, S(38) - 1, (S(11),) * 4),
            smooth=True, fill=T.ACCENT, outline=T.ACCENT,
        )
        logo.create_text(S(19), S(19), text="P2P", fill="#FFFFFF", font=F.logo)
        logo.grid(row=0, column=0, rowspan=2, padx=(0, S(11)))
        tk.Label(brand, text="LAN Chat", bg=T.SURFACE, fg=T.TEXT, font=F.brand).grid(row=0, column=1, sticky="w")
        tk.Label(brand, text="TCP trực tiếp · UDP Discovery", bg=T.SURFACE, fg=T.MUTED, font=F.small).grid(
            row=1, column=1, sticky="w"
        )

        # Thẻ thiết bị của bạn
        card = RoundedPanel(sb, outer_bg=T.SURFACE, fill=T.CARD, radius=S(Metrics.CARD_RADIUS), pad=S(14))
        card.grid(row=1, column=0, sticky="ew", padx=pad, pady=(0, S(16)))
        c = card.inner
        c.columnconfigure(1, weight=1)
        self.self_avatar = Avatar(c, size=S(42), outer_bg=T.CARD, font=F.avatar)
        self.self_avatar.grid(row=0, column=0, rowspan=2, padx=(0, S(11)))
        tk.Label(c, text=self.node.username, bg=T.CARD, fg=T.TEXT, font=F.ui_bold, anchor="w").grid(
            row=0, column=1, sticky="sew"
        )
        self.presence_label = tk.Label(c, text="", bg=T.CARD, fg=T.SUCCESS, font=F.small_bold, anchor="w")
        self.presence_label.grid(row=1, column=1, sticky="new")

        tk.Label(c, text="ĐỊA CHỈ CỦA BẠN", bg=T.CARD, fg=T.FAINT, font=F.caption).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(S(14), S(4))
        )
        ep_row = tk.Frame(c, bg=T.CARD)
        ep_row.grid(row=3, column=0, columnspan=2, sticky="ew")
        ep_row.columnconfigure(0, weight=1)
        self.endpoint_label = tk.Label(
            ep_row,
            text=f"{self.node.local_ip}:{self.node.tcp_port}",
            bg=T.CARD,
            fg=T.TEXT,
            font=F.mono_bold,
            anchor="w",
        )
        self.endpoint_label.grid(row=0, column=0, sticky="ew")
        self.copy_btn = self._button(ep_row, "⧉ Copy", self.copy_local_endpoint, outer_bg=T.CARD, small=True)
        self.copy_btn.grid(row=0, column=1, padx=(S(8), 0))
        tk.Label(
            c,
            text=f"TCP listening · UDP :{self.node.udp_port}",
            bg=T.CARD,
            fg=T.MUTED,
            font=F.mono_small,
            anchor="w",
        ).grid(row=4, column=0, columnspan=2, sticky="ew", pady=(S(3), 0))

        seg = tk.Frame(c, bg=T.CARD)
        seg.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(S(14), 0))
        seg.columnconfigure(0, weight=1, uniform="seg")
        seg.columnconfigure(1, weight=1, uniform="seg")
        self.online_btn = self._button(
            seg, "● Online", lambda: self.set_presence_status("online"), outer_bg=T.CARD, variant="segment_on", small=True
        )
        self.online_btn.grid(row=0, column=0, sticky="ew", padx=(0, S(3)))
        self.away_btn = self._button(
            seg, "🌙 Away", lambda: self.set_presence_status("away"), outer_bg=T.CARD, variant="segment_off", small=True
        )
        self.away_btn.grid(row=0, column=1, sticky="ew", padx=(S(3), 0))

        # Danh sách peer
        ph = tk.Frame(sb, bg=T.SURFACE)
        ph.grid(row=2, column=0, sticky="ew", padx=pad, pady=(0, S(6)))
        tk.Label(ph, text="PEERS TRÊN LAN", bg=T.SURFACE, fg=T.FAINT, font=F.caption).pack(side="left")
        tk.Label(
            ph, textvariable=self.peer_count_var, bg=T.ELEVATED, fg=T.TEXT_2, font=F.badge, padx=S(7)
        ).pack(side="left", padx=(S(8), 0))

        self.peer_listbox = PeerList(sb, fonts=F, scale=self.scale, on_select=self._on_peer_row_selected)
        self.peer_listbox.grid(row=3, column=0, sticky="nsew", padx=S(4))

        # Kết nối thủ công IP:Port
        cc = RoundedPanel(sb, outer_bg=T.SURFACE, fill=T.CARD, radius=S(Metrics.CARD_RADIUS), pad=S(14))
        cc.grid(row=4, column=0, sticky="ew", padx=pad, pady=(S(10), S(10)))
        ci = cc.inner
        ci.columnconfigure(0, weight=1)
        ci.columnconfigure(1, weight=1)
        tk.Label(ci, text="KẾT NỐI THỦ CÔNG", bg=T.CARD, fg=T.FAINT, font=F.caption).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, S(6))
        )
        self.direct_entry = ttk.Entry(ci, textvariable=self.direct_target_var, style="Field.TEntry", font=F.mono)
        self.direct_entry.grid(row=1, column=0, columnspan=2, sticky="ew")
        tk.Label(ci, text="Ví dụ: 192.168.1.2:5002", bg=T.CARD, fg=T.FAINT, font=F.small).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(S(4), S(10))
        )
        self.direct_connect_btn = self._button(ci, "Kết nối", self.connect_manual_endpoint, outer_bg=T.CARD, variant="primary")
        self.direct_connect_btn.grid(row=3, column=0, sticky="ew", padx=(0, S(4)))
        self.disconnect_btn = self._button(ci, "Ngắt", self.leave_active_conversation, outer_bg=T.CARD, variant="danger")
        self.disconnect_btn.grid(row=3, column=1, sticky="ew", padx=(S(4), 0))

        # Chân sidebar
        ft = tk.Frame(sb, bg=T.SURFACE)
        ft.grid(row=5, column=0, sticky="ew", padx=pad, pady=(0, S(14)))
        ft.columnconfigure(0, weight=1)
        ft.columnconfigure(1, weight=1)
        self.open_downloads_btn = self._button(
            ft, "📂 downloads/", self.open_downloads_folder, outer_bg=T.SURFACE, variant="ghost", small=True
        )
        self.open_downloads_btn.grid(row=0, column=0, sticky="ew", padx=(0, S(3)))
        self.help_btn = self._button(ft, "❓ Trợ giúp", self.show_help_in_chat, outer_bg=T.SURFACE, variant="ghost", small=True)
        self.help_btn.grid(row=0, column=1, sticky="ew", padx=(S(3), 0))

    def _build_main(self) -> None:
        T, F, S = Theme, self.fonts, self.S
        G = S(Metrics.GUTTER)

        main = tk.Frame(self.root, bg=T.BG)
        main.grid(row=0, column=1, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(4, weight=1)
        self.main_frame = main

        # Header: peer đang chat + trạng thái kết nối
        hdr = tk.Frame(main, bg=T.BG)
        hdr.grid(row=0, column=0, sticky="ew", padx=G, pady=(S(14), S(12)))
        hdr.columnconfigure(1, weight=1)
        self.peer_avatar = Avatar(hdr, size=S(40), outer_bg=T.BG, font=F.avatar)
        self.peer_avatar.grid(row=0, column=0, rowspan=2, padx=(0, S(12)))
        self.header_title = tk.Label(hdr, text="", bg=T.BG, fg=T.TEXT, font=F.title, anchor="w")
        self.header_title.grid(row=0, column=1, sticky="sew")
        self.header_sub = tk.Label(hdr, text="", bg=T.BG, fg=T.MUTED, font=F.mono_small, anchor="w")
        self.header_sub.grid(row=1, column=1, sticky="new")
        self.status_badge = StatusBadge(hdr, outer_bg=T.BG, font=F.badge, scale=self.scale)
        self.status_badge.grid(row=0, column=2, rowspan=2, padx=(S(10), S(10)))
        self.leave_peer_btn = self._button(hdr, "Ngắt", self.leave_active_conversation, outer_bg=T.BG, variant="danger", small=True)
        self.leave_peer_btn.grid(row=0, column=3, rowspan=2, padx=(0, S(6)))
        self.log_toggle_btn = self._button(hdr, "▤ Log", self.toggle_network_log, outer_bg=T.BG, variant="segment_on", small=True)
        self.log_toggle_btn.grid(row=0, column=4, rowspan=2, padx=(0, S(6)))
        self.fullscreen_btn = self._button(hdr, "⛶", self.toggle_fullscreen, outer_bg=T.BG, variant="ghost", small=True)
        self.fullscreen_btn.grid(row=0, column=5, rowspan=2)
        tk.Frame(main, bg=T.BORDER, height=1).grid(row=1, column=0, sticky="ew")

        self._build_banner(main, G)
        self._build_progress(main, G)

        # Khung chat
        chat_wrap = tk.Frame(main, bg=T.BG)
        chat_wrap.grid(row=4, column=0, sticky="nsew")
        chat_wrap.columnconfigure(0, weight=1)
        chat_wrap.rowconfigure(0, weight=1)
        self.chat_text = tk.Text(
            chat_wrap,
            width=28,
            height=8,
            wrap="word",
            state="disabled",
            font=F.body,
            bg=T.BG,
            fg=T.TEXT_2,
            insertwidth=0,
            selectbackground=T.ROW_SELECTED,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=G,
            pady=S(10),
            cursor="arrow",
            takefocus=0,
        )
        self.chat_text.grid(row=0, column=0, sticky="nsew")
        chat_scroll = ttk.Scrollbar(chat_wrap, orient="vertical", command=self.chat_text.yview, style="Slim.Vertical.TScrollbar")
        chat_scroll.grid(row=0, column=1, sticky="ns", padx=(0, S(4)))
        self.chat_text.configure(yscrollcommand=chat_scroll.set)

        ct = self.chat_text
        ct.tag_configure("mirror", elide=True)
        ct.tag_configure("line_out", justify="right", spacing1=S(12))
        ct.tag_configure("line_out_cont", justify="right", spacing1=S(3))
        ct.tag_configure("line_in", justify="left", spacing1=S(12))
        ct.tag_configure("line_in_cont", justify="left", spacing1=S(3))
        ct.tag_configure("line_image_out", justify="right", spacing1=S(4))
        ct.tag_configure("line_image_in", justify="left", spacing1=S(4))
        ct.tag_configure("line_center", justify="center", spacing1=S(12), spacing3=S(2))
        ct.tag_configure("line_card", justify="left", spacing1=S(12))
        ct.tag_configure("line_welcome", justify="center", spacing1=S(20), spacing3=S(8))
        ct.tag_configure("notice", foreground=T.FAINT, font=F.small)
        ct.tag_configure("notice_warn", foreground=T.WARNING, font=F.small_bold)
        ct.tag_configure("notice_error", foreground=T.DANGER_TEXT, font=F.small_bold)

        # Thanh soạn tin bo góc
        comp_wrap = tk.Frame(main, bg=T.BG)
        comp_wrap.grid(row=5, column=0, sticky="ew", padx=G, pady=(S(8), S(4)))
        comp_wrap.columnconfigure(0, weight=1)
        self.composer = RoundedPanel(comp_wrap, outer_bg=T.BG, fill=T.ELEVATED, radius=S(14), pad=S(7), border=T.BORDER)
        self.composer.grid(row=0, column=0, sticky="ew")
        self.composer_frame = self.composer.inner
        self.composer_frame.columnconfigure(1, weight=1)

        self.attach_btn = PillButton(
            self.composer_frame, "📎", self.choose_and_send_file, outer_bg=T.ELEVATED, font=F.icon,
            variant="ghost", padx=S(9), pady=S(3), radius=S(10),
        )
        self.attach_btn.grid(row=0, column=0, sticky="s", padx=(0, S(4)), pady=S(1))
        self.input_text = tk.Text(
            self.composer_frame,
            width=22,
            height=1,
            wrap="word",
            font=F.body,
            bg=T.ELEVATED,
            fg=T.TEXT,
            insertbackground=T.TEXT,
            insertwidth=2,
            selectbackground=T.ACCENT,
            selectforeground="#FFFFFF",
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=S(6),
            pady=S(7),
            undo=True,
        )
        self.input_text.grid(row=0, column=1, sticky="ew", padx=(0, S(6)))
        self._input_placeholder = tk.Label(
            self.composer_frame, text="", bg=T.ELEVATED, fg=T.FAINT, font=F.body, cursor="xterm", anchor="w"
        )
        self._input_placeholder.bind("<Button-1>", self._focus_input_from_placeholder)
        self.send_btn = PillButton(
            self.composer_frame, "Gửi  ➤", self.send_current_message, outer_bg=T.ELEVATED, font=F.ui_bold,
            variant="primary", padx=S(16), pady=S(7), radius=S(10),
        )
        self.send_btn.grid(row=0, column=2, sticky="s", pady=S(1))

        hint = tk.Frame(main, bg=T.BG)
        hint.grid(row=6, column=0, sticky="ew", padx=G + S(4), pady=(0, S(10)))
        hint.columnconfigure(0, weight=1)
        tk.Label(
            hint,
            text="Enter: Gửi · Shift+Enter: Xuống dòng · Ctrl+L: Log · F11: Toàn màn hình · /help",
            bg=T.BG,
            fg=T.FAINT,
            font=F.small,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.byte_counter_label = tk.Label(hint, textvariable=self.byte_counter_var, bg=T.BG, fg=T.FAINT, font=F.mono_small)
        self.byte_counter_label.grid(row=0, column=1, sticky="e")

        self._build_log_panel(main)

    def _build_banner(self, main: tk.Frame, gutter: int) -> None:
        T, F, S = Theme, self.fonts, self.S
        self.banner_holder = tk.Frame(main, bg=T.BG)
        self.banner_holder.grid(row=2, column=0, sticky="ew", padx=gutter, pady=(S(10), 0))
        self.banner_holder.columnconfigure(0, weight=1)
        self.banner = RoundedPanel(self.banner_holder, outer_bg=T.BG, fill=T.INFO_SOFT, radius=S(10), pad=S(9))
        self.banner.grid(row=0, column=0, sticky="ew")
        b = self.banner.inner
        b.columnconfigure(1, weight=1)
        self.banner_icon = tk.Label(b, text="ℹ", bg=T.INFO_SOFT, fg=T.INFO, font=F.ui_bold, width=2)
        self.banner_icon.grid(row=0, column=0, padx=(S(2), S(6)))
        self.banner_label = tk.Label(b, text="", bg=T.INFO_SOFT, fg=T.TEXT, font=F.ui, anchor="w", justify="left")
        self.banner_label.grid(row=0, column=1, sticky="ew")
        self.banner_action_btn = self._button(b, "Xem", None, outer_bg=T.INFO_SOFT, small=True)
        self.banner_action_btn.grid(row=0, column=2, padx=(S(8), S(4)))
        self.banner_close = tk.Label(b, text="✕", bg=T.INFO_SOFT, fg=T.MUTED, font=F.ui, cursor="hand2", padx=S(6))
        self.banner_close.grid(row=0, column=3)
        self.banner_close.bind("<Button-1>", lambda _e: self._hide_banner())
        self.banner.bind(
            "<Configure>",
            lambda e: self.banner_label.configure(wraplength=max(self.S(200), e.width - self.S(190))),
            add="+",
        )
        self.banner_holder.grid_remove()

    def _build_progress(self, main: tk.Frame, gutter: int) -> None:
        T, F, S = Theme, self.fonts, self.S
        self.progress_frame = RoundedPanel(
            main, outer_bg=T.BG, fill=T.CARD, radius=S(Metrics.CARD_RADIUS), pad=S(12), border=T.BORDER
        )
        self.progress_frame.grid(row=3, column=0, sticky="ew", padx=gutter, pady=(S(10), 0))
        p = self.progress_frame.inner
        p.columnconfigure(1, weight=1)
        self.progress_icon = tk.Label(p, text="📤", bg=T.CARD, fg=T.TEXT, font=F.icon)
        self.progress_icon.grid(row=0, column=0, rowspan=3, padx=(S(2), S(12)))
        tk.Label(p, textvariable=self.progress_label_var, bg=T.CARD, fg=T.TEXT, font=F.ui_bold, anchor="w").grid(
            row=0, column=1, sticky="ew"
        )
        tk.Label(p, textvariable=self.progress_pct_text_var, bg=T.CARD, fg=T.ACCENT_META, font=F.mono_bold).grid(
            row=0, column=2, sticky="e", padx=(S(10), 0)
        )
        self.progressbar = ttk.Progressbar(
            p, variable=self.progress_pct_var, maximum=100.0, mode="determinate", style="Accent.Horizontal.TProgressbar"
        )
        self.progressbar.grid(row=1, column=1, columnspan=2, sticky="ew", pady=(S(7), S(5)))
        tk.Label(p, textvariable=self.progress_detail_var, bg=T.CARD, fg=T.MUTED, font=F.mono_small, anchor="w").grid(
            row=2, column=1, columnspan=2, sticky="ew"
        )
        self.progress_frame.grid_remove()

    def _build_log_panel(self, main: tk.Frame) -> None:
        T, F, S = Theme, self.fonts, self.S
        self.log_panel = tk.Frame(main, bg=T.BG_DEEP)
        self.log_panel.grid(row=7, column=0, sticky="ew")
        self.log_panel.columnconfigure(0, weight=1)
        tk.Frame(self.log_panel, bg=T.BORDER, height=1).grid(row=0, column=0, columnspan=2, sticky="ew")

        hdr = tk.Frame(self.log_panel, bg=T.BG_DEEP)
        hdr.grid(row=1, column=0, columnspan=2, sticky="ew", padx=S(16), pady=(S(8), S(2)))
        tk.Label(hdr, text="▤  NETWORK LOG", bg=T.BG_DEEP, fg=T.MUTED, font=F.caption).pack(side="left")
        tk.Label(hdr, textvariable=self.log_count_var, bg=T.BG_DEEP, fg=T.FAINT, font=F.mono_small).pack(
            side="left", padx=(S(10), S(14))
        )
        for cat in ("UDP", "TCP", "FILE", "ERR"):
            tk.Label(hdr, text=f"■ {cat}", bg=T.BG_DEEP, fg=T.LOG_COLORS[cat], font=F.mono_small).pack(
                side="left", padx=(0, S(10))
            )
        self._button(hdr, "Ẩn", self.toggle_network_log, outer_bg=T.BG_DEEP, variant="ghost", small=True).pack(side="right")
        self._button(hdr, "Xóa", self._clear_log, outer_bg=T.BG_DEEP, variant="ghost", small=True).pack(
            side="right", padx=(0, S(4))
        )

        self.log_text = tk.Text(
            self.log_panel,
            width=28,
            height=Metrics.LOG_HEIGHT_LINES,
            wrap="word",
            state="disabled",
            font=F.mono_small,
            bg=T.BG_DEEP,
            fg=T.TEXT_2,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=S(16),
            pady=S(4),
            cursor="arrow",
            takefocus=0,
            spacing1=S(1),
            spacing3=S(1),
        )
        self.log_text.grid(row=2, column=0, sticky="ew", pady=(0, S(8)))
        log_scroll = ttk.Scrollbar(self.log_panel, orient="vertical", command=self.log_text.yview, style="Slim.Vertical.TScrollbar")
        log_scroll.grid(row=2, column=1, sticky="ns", pady=(0, S(8)), padx=(0, S(4)))
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.tag_configure("log_time", foreground=T.FAINT)
        self.log_text.tag_configure("log_msg", foreground=T.TEXT_2)
        for cat, color in T.LOG_COLORS.items():
            self.log_text.tag_configure(f"log_{cat}", foreground=color, font=F.mono_small)

    def _apply_dpi_safe_geometry(self) -> None:
        self.root.update_idletasks()
        scr_w = self.root.winfo_screenwidth()
        scr_h = self.root.winfo_screenheight()
        min_w = min(self.S(Metrics.MIN_WINDOW_SIZE[0]), int(scr_w * 0.92))
        min_h = min(self.S(Metrics.MIN_WINDOW_SIZE[1]), int(scr_h * 0.80))
        init_w = min(max(min_w, self.S(Metrics.WINDOW_SIZE[0])), int(scr_w * 0.94))
        init_h = min(max(min_h, self.S(Metrics.WINDOW_SIZE[1])), int(scr_h * 0.88))
        self.root.minsize(min_w, min_h)
        self.root.geometry(f"{init_w}x{init_h}")

    def _bind_events(self) -> None:
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.bind("<F11>", self.toggle_fullscreen)
        self.root.bind("<Escape>", self.exit_fullscreen)
        self.root.bind("<Control-l>", lambda _e: self.toggle_network_log())
        self.root.bind("<Control-L>", lambda _e: self.toggle_network_log())
        self.input_text.bind("<Return>", self._on_enter_pressed)
        self.input_text.bind("<Shift-Return>", lambda _e: None)
        self.input_text.bind("<KeyPress>", self._on_input_keypress, add=True)
        self.input_text.bind("<KeyRelease>", lambda _e: self._update_byte_counter())
        self.input_text.bind("<FocusIn>", self._on_input_focus_in, add=True)
        self.input_text.bind("<FocusOut>", self._on_input_focus_out, add=True)
        self.input_text.bind("<Button-1>", lambda _e: sync_windows_ime_font(self.input_text), add=True)
        self.input_text.bind("<<Modified>>", self._on_text_modified)
        self.direct_entry.bind("<Return>", lambda _e: self.connect_manual_endpoint())
        self.direct_entry.bind("<FocusIn>", lambda _e: sync_windows_ime_font(self.direct_entry), add=True)
        self.chat_text.bind("<Configure>", self._on_chat_configure, add=True)

    # ------------------------------------------------------------------
    # Điều khiển cửa sổ
    # ------------------------------------------------------------------

    def toggle_fullscreen(self, _event=None) -> None:
        self._is_fullscreen = not self._is_fullscreen
        self.root.attributes("-fullscreen", self._is_fullscreen)
        self.fullscreen_btn.set_text("🗗" if self._is_fullscreen else "⛶")

    def exit_fullscreen(self, _event=None) -> None:
        if self._is_fullscreen:
            self.toggle_fullscreen()

    def toggle_network_log(self) -> None:
        self._log_visible = not self._log_visible
        if self._log_visible:
            self.log_panel.grid()
            self.log_text.see("end")
        else:
            self.log_panel.grid_remove()
        self.log_toggle_btn.set_variant("segment_on" if self._log_visible else "ghost")

    def _copy_to_clipboard(self, text: str, notice: str) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
        except tk.TclError:
            return
        self._show_banner(notice, "success", duration=2600)

    def copy_local_endpoint(self) -> None:
        endpoint = f"{self.node.local_ip}:{self.node.tcp_port}"
        self._copy_to_clipboard(endpoint, f"Đã sao chép {endpoint} — gửi cho máy kia để kết nối thủ công.")
        self.copy_btn.set_text("✓ Đã chép")
        self._schedule("copy_restore", 1600, lambda: self.copy_btn.set_text("⧉ Copy"))

    def _show_context_menu(self, event: tk.Event, text: str) -> None:
        menu = self._ctx_menu
        menu.delete(0, "end")
        menu.add_command(label="⧉  Sao chép nội dung", command=lambda: self._copy_to_clipboard(text, "Đã sao chép nội dung tin nhắn."))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # ------------------------------------------------------------------
    # Ô nhập tin nhắn
    # ------------------------------------------------------------------

    def _focus_input_from_placeholder(self, _event: tk.Event) -> None:
        self.input_text.focus_set()
        self.input_text.mark_set("insert", "end")
        sync_windows_ime_font(self.input_text)

    def _on_input_focus_in(self, _event: tk.Event) -> None:
        self.composer.set_border(Theme.ACCENT)
        sync_windows_ime_font(self.input_text)

    def _on_input_focus_out(self, _event: tk.Event) -> None:
        self._ime_composing = False
        self.composer.set_border(Theme.BORDER)
        self._update_input_placeholder()

    def _on_input_keypress(self, event: tk.Event) -> None:
        sync_windows_ime_font(self.input_text)
        keysym = getattr(event, "keysym", "")
        state = getattr(event, "state", 0)
        if keysym in ("BackSpace", "Delete", "Escape"):
            self._ime_composing = False
            self.root.after_idle(self._update_input_placeholder)
            return
        if state & 0x4:
            return
        if keysym not in _NON_TYPING_KEYSYMS:
            self._ime_composing = True
            self._input_placeholder.place_forget()

    def _auto_resize_input(self) -> None:
        content = self._get_input_content()
        if not content:
            desired_height = 1
        else:
            lines = content.count("\n") + 1
            try:
                if self.input_text.winfo_ismapped() and self.input_text.winfo_width() > 40:
                    res = self.input_text.count("1.0", "end", "displaylines")
                    if res and int(res[0]) > 0:
                        lines = max(lines, int(res[0]))
            except Exception:
                pass
            desired_height = max(1, min(5, lines))
        try:
            if int(self.input_text.cget("height")) != desired_height:
                self.input_text.configure(height=desired_height)
        except Exception:
            pass

    def _update_input_placeholder(self) -> None:
        if not hasattr(self, "_input_placeholder"):
            return
        content = self._get_input_content()
        if content:
            self._ime_composing = False
            self._input_placeholder.place_forget()
        elif self._ime_composing:
            self._input_placeholder.place_forget()
        else:
            self._input_placeholder.place(in_=self.input_text, x=self.S(8), rely=0.5, anchor="w")

    def _on_text_modified(self, _event: tk.Event) -> None:
        if self.input_text.edit_modified():
            self._update_byte_counter()
            self.input_text.edit_modified(False)

    def _on_enter_pressed(self, event: tk.Event) -> Optional[str]:
        if getattr(event, "state", 0) & 0x1:
            return None
        self.send_current_message()
        return "break"

    def _get_input_content(self) -> str:
        return self.input_text.get("1.0", "end-1c")

    def _clear_input(self) -> None:
        self._ime_composing = False
        self.input_text.delete("1.0", "end")
        self._update_byte_counter()

    def _update_byte_counter(self) -> None:
        content = self._get_input_content()
        byte_len = measure_chat_bytes(content, sender=self.node.username)
        self.byte_counter_var.set(f"{byte_len:,} / {MAX_SIZE:,} B")
        self.byte_counter_label.configure(fg=Theme.DANGER if byte_len > MAX_SIZE else Theme.FAINT)
        self._auto_resize_input()
        self._update_input_placeholder()
        self._update_action_states()

    def _update_action_states(self) -> None:
        """Khóa / mở các nút theo trạng thái mạng và nội dung ô nhập."""
        content = self._get_input_content().strip()
        over_limit = bool(content) and measure_chat_bytes(content, sender=self.node.username) > MAX_SIZE
        is_command = content.startswith("/")
        has_peer = self._active_state is not None
        self.send_btn.set_enabled(bool(content) and not over_limit and (is_command or has_peer))
        connected = self._active_state == "connected"
        self.attach_btn.set_enabled(connected)
        self.disconnect_btn.set_enabled(connected)
        self.leave_peer_btn.set_enabled(connected)

    # ------------------------------------------------------------------
    # Trạng thái hiện diện online / away
    # ------------------------------------------------------------------

    def _refresh_status_controls(self) -> None:
        if self.node.status == "online":
            self.presence_label.configure(text="● Online · mọi người thấy bạn", fg=Theme.SUCCESS)
            self.online_btn.set_variant("segment_on")
            self.away_btn.set_variant("segment_off")
            self.self_avatar.set(self.node.username, dot_color=Theme.SUCCESS)
        else:
            self.presence_label.configure(text="🌙 Away · đang vắng mặt", fg=Theme.WARNING)
            self.online_btn.set_variant("segment_off")
            self.away_btn.set_variant("segment_on")
            self.self_avatar.set(self.node.username, dot_color=Theme.WARNING)

    def toggle_presence_status(self) -> None:
        self.set_presence_status("away" if self.node.status == "online" else "online")

    def set_presence_status(self, target_status: str) -> None:
        self.node.set_status(target_status)
        self._refresh_status_controls()
        label = "Online" if target_status == "online" else "Away"
        self._log("UDP", f"▲ Phát presence ngay lập tức · status={target_status}")
        self._append_notice_current_view(f"Bạn đã chuyển sang {label} — đã quảng bá qua UDP.")

    # ------------------------------------------------------------------
    # Sidebar danh sách peer
    # ------------------------------------------------------------------

    def _refresh_peer_sidebar(self) -> None:
        rows = self.node.get_conversations_snapshot()
        self._peer_rows = rows
        self.peer_count_var.set(str(sum(1 for r in rows if r.discovered or r.connected)))

        active_key = self.node.active_peer_key
        data: List[Dict[str, object]] = []
        selected_idx: Optional[int] = None
        total_unread = 0
        for idx, conv in enumerate(rows):
            present = conv.discovered or conv.connected
            if conv.status == "online" and present:
                dot, presence = "●", "online"
            elif conv.status == "away" and present:
                dot, presence = "🌙", "away"
            else:
                dot, presence = "○", "offline"
            tcp_mark = "⚡" if conv.connected else "  "
            unread_badge = f"  [{conv.unread_count} mới]" if conv.unread_count > 0 else ""
            total_unread += conv.unread_count
            data.append(
                {
                    "label": f" {dot}{tcp_mark} {conv.name} ({conv.ip}:{conv.tcp_port}){unread_badge}",
                    "name": conv.name,
                    "ip": conv.ip,
                    "port": conv.tcp_port,
                    "presence": presence,
                    "connected": conv.connected,
                    "unread": conv.unread_count,
                }
            )
            if active_key and conv.peer_key == active_key:
                selected_idx = idx
        self.peer_listbox.set_rows(data, selected_idx)
        self.root.title(f"({total_unread}) {self._base_title}" if total_unread else self._base_title)

    def _on_peer_row_selected(self, idx: int) -> None:
        if 0 <= idx < len(self._peer_rows):
            chosen = self._peer_rows[idx]
            self.open_peer_conversation(chosen.ip, chosen.tcp_port, chosen.peer_key)

    def _open_conversation_by_key(self, peer_key: str) -> None:
        for conv in self.node.get_conversations_snapshot():
            if conv.peer_key == peer_key:
                self.open_peer_conversation(conv.ip, conv.tcp_port, conv.peer_key)
                return

    def open_peer_conversation(self, ip: str, tcp_port: int, peer_key: Optional[str] = None) -> None:
        if peer_key:
            self.node.set_active_peer(peer_key)
            self._connecting_keys.add(peer_key)
            self._refresh_peer_sidebar()
            self._render_active_view()
        self._log("TCP", f"→ Mở kết nối tới {ip}:{tcp_port} …")
        self.node.connect_to_peer_async(ip, tcp_port, peer_key_hint=peer_key, select_on_connect=True)

    def connect_manual_endpoint(self) -> None:
        raw = self.direct_target_var.get().strip()
        if not raw:
            self._show_banner("Nhập địa chỉ peer dạng IP:Port, ví dụ 192.168.1.2:5002.", "warning")
            self.direct_entry.focus_set()
            return
        resolved, err = self.node.resolve_peer_target(raw)
        if resolved is None:
            self._append_error_current_view(err)
            return
        ip, port, pkey = resolved
        self.direct_target_var.set("")
        self.open_peer_conversation(ip, port, pkey)

    def leave_active_conversation(self) -> None:
        peer_key = self.node.active_peer_key
        if peer_key is not None:
            self._pending_chat_after_connect.pop(peer_key, None)
            self._connecting_keys.discard(peer_key)
            self._log("TCP", "✕ /leave — đóng phiên TCP với peer hiện tại")
            self.node.disconnect_peer(peer_key)
        self.node.set_active_peer(None)
        self._refresh_peer_sidebar()
        self._render_active_view()

    # ------------------------------------------------------------------
    # Khung chat: header, bong bóng, thẻ hệ thống
    # ------------------------------------------------------------------

    def _get_active_conversation(self) -> Optional[PeerConversation]:
        active_key = self.node.active_peer_key
        if not active_key:
            return None
        for conv in self.node.get_conversations_snapshot():
            if conv.peer_key == active_key:
                return conv
        return None

    def _update_banner_and_composer_state(self, conv: Optional[PeerConversation]) -> None:
        """Cập nhật header (avatar, tên, IP, huy hiệu trạng thái) và placeholder ô nhập."""
        T = Theme
        if conv is None:
            self._active_state = None
            self.peer_avatar.set("Sảnh", symbol="⌂", fill=T.ELEVATED)
            self.header_title.configure(text="Sảnh chờ P2P")
            self.header_sub.configure(text=f"TCP {self.node.local_ip}:{self.node.tcp_port} · đang chờ peer")
            self.status_badge.set(f"LISTENING :{self.node.tcp_port}", T.WARNING, T.WARNING_SOFT)
            self.leave_peer_btn.grid_remove()
            self._input_placeholder.configure(text="Gõ /chat <tên> hoặc chọn một peer ở cột trái…")
        else:
            present = conv.discovered or conv.connected
            if conv.status == "online" and present:
                presence, dot = "Online", T.SUCCESS
            elif conv.status == "away" and present:
                presence, dot = "Away", T.WARNING
            else:
                presence, dot = "Offline", T.FAINT

            if conv.connected:
                self._active_state = "connected"
                self.status_badge.set("CONNECTED", T.SUCCESS, T.SUCCESS_SOFT)
                placeholder = f"Nhắn tin tới {conv.name}…"
            elif conv.peer_key in self._connecting_keys:
                self._active_state = "connecting"
                self.status_badge.set("CONNECTING…", T.WARNING, T.WARNING_SOFT, pulse=True)
                placeholder = f"Đang kết nối tới {conv.name}…"
            else:
                self._active_state = "offline"
                self.status_badge.set("DISCONNECTED", T.DANGER, T.DANGER_SOFT)
                placeholder = f"Gửi tin để tự kết nối lại tới {conv.name}…"

            self.peer_avatar.set(conv.name, dot_color=dot)
            self.header_title.configure(text=conv.name)
            self.header_sub.configure(text=f"{conv.ip}:{conv.tcp_port} · {presence}")
            self.leave_peer_btn.grid()
            self._input_placeholder.configure(text=placeholder)
        self._update_action_states()

    def _bubble_max_width(self, kind: str) -> int:
        width = self.chat_text.winfo_width()
        if width <= 10:
            width = self.S(820)
        usable = max(self.S(320), width - 2 * self.S(Metrics.GUTTER) - self.S(8))
        if kind == "card":
            return max(self.S(260), min(int(usable * 0.94), self.S(780)))
        if kind == "welcome":
            return max(self.S(260), min(int(usable * 0.9), self.S(600)))
        return max(self.S(200), min(int(usable * Metrics.BUBBLE_MAX_RATIO), self.S(620)))

    def _on_chat_configure(self, event: tk.Event) -> None:
        if abs(event.width - self._last_chat_width) < self.S(6):
            return
        self._last_chat_width = event.width
        self._schedule("relayout", 90, self._relayout_bubbles)

    def _relayout_bubbles(self) -> None:
        for widget, kind in list(self._bubbles):
            try:
                widget.relayout(self._bubble_max_width(kind))
            except tk.TclError:
                pass

    def _forward_wheel(self, event: tk.Event) -> str:
        self.chat_text.yview_scroll(_wheel_steps(event) * 3, "units")
        return "break"

    def _is_near_bottom(self) -> bool:
        try:
            return self.chat_text.yview()[1] >= 0.985
        except tk.TclError:
            return True

    def _scroll_to_end(self, force: bool = True) -> None:
        if not force:
            return
        self.chat_text.see("end")
        self._schedule("autoscroll", 30, lambda: self.chat_text.see("end"))

    def _clear_chat_widgets(self) -> None:
        for widget in self._chat_widgets:
            try:
                widget.destroy()
            except Exception:
                pass
        self._chat_widgets.clear()
        self._bubbles.clear()
        self._widget_refs.clear()
        self._last_line_dir = None
        self.chat_text.configure(state="normal")
        self.chat_text.delete("1.0", "end")
        self.chat_text.configure(state="disabled")

    def _line_start(self) -> str:
        self.chat_text.configure(state="normal")
        return self.chat_text.index("end-1c")

    def _line_end(self, start: str, line_tag: str) -> None:
        self.chat_text.insert("end", "\n")
        self.chat_text.tag_add(line_tag, start, "end-1c")
        self.chat_text.configure(state="disabled")

    def _insert_widget_line(self, widget: ChatBubble, mirror: str, line_tag: str, kind: str) -> None:
        start = self._line_start()
        if mirror:
            # Bản sao văn bản ẩn: giữ nội dung trong Text để tìm kiếm / kiểm thử tự động
            self.chat_text.insert("end", mirror.replace("\n", " "), ("mirror",))
        self.chat_text.window_create("end", window=widget)
        self._line_end(start, line_tag)
        self._chat_widgets.append(widget)
        self._bubbles.append((widget, kind))

    def _insert_notice(self, text: str, style: str = "notice", timestamp: str = "") -> None:
        start = self._line_start()
        stamp = f"{timestamp[:5]}  ·  " if timestamp else ""
        self.chat_text.insert("end", f"{stamp}{text}", (style,))
        self._line_end(start, "line_center")
        self._last_line_dir = None

    def _render_welcome_card(self) -> None:
        T, F, S = Theme, self.fonts, self.S
        endpoint = f"{self.node.local_ip}:{self.node.tcp_port}"
        body = (
            "①  Mở ứng dụng trên máy khác cùng Wi-Fi — peer tự hiện ở cột trái sau ~3 giây.\n"
            "②  Bấm vào một peer (hoặc gõ /chat <tên>) để mở kết nối TCP trực tiếp.\n"
            "③  Bấm 📎 hoặc gõ /send <đường_dẫn> để gửi file — bên nhận tự lưu vào downloads/.\n"
            f"\nĐịa chỉ của bạn: {endpoint}   ·   Gõ /help để xem toàn bộ lệnh"
        )
        card = ChatBubble(
            self.chat_text,
            outer_bg=T.BG,
            fill=T.CARD,
            border=T.BORDER,
            title="👋  Chào mừng tới LAN P2P Chat",
            title_font=F.title,
            title_fg=T.TEXT,
            body=body,
            body_font=F.ui,
            body_fg=T.TEXT_2,
            radii=(S(14),) * 4,
            padx=S(24),
            pady=S(18),
            gap=S(10),
            max_width=self._bubble_max_width("welcome"),
            wheel_callback=self._forward_wheel,
        )
        self._insert_widget_line(card, "", "line_welcome", "welcome")

    def _render_active_view(self) -> None:
        conv = self._get_active_conversation()
        self._update_banner_and_composer_state(conv)
        self._clear_chat_widgets()
        if conv is None:
            self._render_welcome_card()
            records = self._system_feed
        else:
            self._insert_notice(
                f"Cuộc trò chuyện trực tiếp với {conv.name} ({conv.ip}:{conv.tcp_port}) — dữ liệu đi thẳng qua TCP"
            )
            records = conv.messages
        for rec in records:
            self._render_record_line(rec, autoscroll=False)
        self._scroll_to_end(force=True)

    def _render_record_line(self, rec: ChatRecord, autoscroll: bool = True) -> None:
        stick = self._is_near_bottom() or rec.outgoing
        if rec.kind == "system":
            if rec.sender == "CARD":
                self._insert_card(rec.text, rec.timestamp)
            elif rec.sender == "ERROR":
                self._insert_notice(f"⚠  {rec.text}", "notice_error", rec.timestamp)
            elif rec.sender == "UNREAD":
                self._insert_notice(rec.text, "notice_warn", rec.timestamp)
            else:
                self._insert_notice(rec.text, "notice", rec.timestamp)
        elif rec.kind == "chat":
            self._insert_chat_bubble(rec)
        elif rec.kind == "file":
            self._insert_file_bubble(rec)
        if autoscroll:
            self._scroll_to_end(force=stick)

    def _insert_card(self, text: str, timestamp: str) -> None:
        T, F, S = Theme, self.fonts, self.S
        card = ChatBubble(
            self.chat_text,
            outer_bg=T.BG,
            fill=T.CARD,
            border=T.BORDER,
            body=text,
            body_font=F.mono_small,
            body_fg=T.TEXT_2,
            meta=timestamp[:5],
            meta_font=F.meta,
            meta_fg=T.FAINT,
            radii=(S(12),) * 4,
            padx=S(16),
            pady=S(12),
            gap=S(6),
            max_width=self._bubble_max_width("card"),
            context_callback=self._show_context_menu,
            wheel_callback=self._forward_wheel,
        )
        self._insert_widget_line(card, text, "line_card", "card")
        self._last_line_dir = None

    def _bubble_radii(self, outgoing: bool) -> Tuple[int, int, int, int]:
        big, small = self.S(Metrics.BUBBLE_RADIUS), self.S(Metrics.BUBBLE_TAIL_RADIUS)
        return (big, big, small, big) if outgoing else (big, big, big, small)

    def _insert_chat_bubble(self, rec: ChatRecord) -> None:
        T, F, S = Theme, self.fonts, self.S
        out = rec.outgoing
        direction = "out" if out else "in"
        cont = self._last_line_dir == direction
        bubble = ChatBubble(
            self.chat_text,
            outer_bg=T.BG,
            fill=T.BUBBLE_OUT if out else T.BUBBLE_IN,
            body=rec.text,
            body_font=F.body,
            body_fg=T.BUBBLE_OUT_TEXT if out else T.BUBBLE_IN_TEXT,
            meta=f"{rec.timestamp[:5]}  ✓" if out else rec.timestamp[:5],
            meta_font=F.meta,
            meta_fg=T.BUBBLE_OUT_META if out else T.BUBBLE_IN_META,
            radii=self._bubble_radii(out),
            padx=S(14),
            pady=S(9),
            gap=S(3),
            max_width=self._bubble_max_width("bubble"),
            context_callback=self._show_context_menu,
            wheel_callback=self._forward_wheel,
        )
        label = f"Bạn ({rec.sender})" if out else rec.sender
        line_tag = f"line_{direction}" + ("_cont" if cont else "")
        self._insert_widget_line(bubble, f"{label}: {rec.text}", line_tag, "bubble")
        self._last_line_dir = direction

    def _insert_file_bubble(self, rec: ChatRecord) -> None:
        T, F, S = Theme, self.fonts, self.S
        out = rec.outgoing
        direction = "out" if out else "in"
        cont = self._last_line_dir == direction
        ext = os.path.splitext(rec.filename)[1].lower()
        icon = "🖼" if ext in IMAGE_EXTENSIONS else "📄"
        if out:
            detail = f"{format_size(rec.file_size)} · đã gửi trực tiếp qua TCP"
        else:
            detail = f"{format_size(rec.file_size)} · đã lưu: downloads/{os.path.basename(rec.saved_path)}"
        can_open = bool(rec.saved_path) and os.path.exists(rec.saved_path)
        bubble = ChatBubble(
            self.chat_text,
            outer_bg=T.BG,
            fill=T.BUBBLE_OUT if out else T.BUBBLE_IN,
            title=f"{icon}  {rec.filename}",
            title_font=F.ui_bold,
            title_fg=T.BUBBLE_OUT_TEXT if out else T.BUBBLE_IN_TEXT,
            body=detail,
            body_font=F.small,
            body_fg=T.BUBBLE_OUT_META if out else T.MUTED,
            meta=f"{rec.timestamp[:5]}  ✓" if out else rec.timestamp[:5],
            meta_font=F.meta,
            meta_fg=T.BUBBLE_OUT_META if out else T.BUBBLE_IN_META,
            action_text="Mở tệp ↗" if can_open else "",
            action_font=F.small_bold,
            action_fg="#FFFFFF" if out else T.ACCENT_META,
            action_command=(lambda p=rec.saved_path: self._open_file_or_folder(p)) if can_open else None,
            radii=self._bubble_radii(out),
            padx=S(14),
            pady=S(10),
            gap=S(4),
            max_width=self._bubble_max_width("bubble"),
            context_callback=self._show_context_menu,
            wheel_callback=self._forward_wheel,
            copy_text=rec.saved_path or rec.filename,
        )
        label = f"Bạn ({rec.sender})" if out else rec.sender
        line_tag = f"line_{direction}" + ("_cont" if cont else "")
        self._insert_widget_line(bubble, f"{label} {rec.text} ({rec.filename})", line_tag, "bubble")

        preview = self._try_load_image_preview(rec.saved_path)
        if preview is not None:
            self._widget_refs.append(preview)
            start = self._line_start()
            self.chat_text.image_create("end", image=preview, padx=S(2), pady=S(2))
            self._line_end(start, "line_image_out" if out else "line_image_in")
        self._last_line_dir = direction

    def _try_load_image_preview(self, path: str) -> Optional[tk.PhotoImage]:
        if not path or not os.path.isfile(path):
            return None
        ext = os.path.splitext(path)[1].lower()
        if ext not in IMAGE_EXTENSIONS:
            return None
        try:
            if os.path.getsize(path) > MAX_FILE_SIZE:
                return None
            with open(path, "rb") as f:
                raw = f.read()
            if not raw:
                return None
            if HAS_PIL:
                pil_img = Image.open(io.BytesIO(raw))
                pil_img.thumbnail((MAX_PREVIEW_DIM, MAX_PREVIEW_DIM))
                return ImageTk.PhotoImage(pil_img, master=self.root)
            if ext in {".png", ".gif"}:
                img = tk.PhotoImage(data=raw, master=self.root)
                w, h = img.width(), img.height()
                if w > MAX_PREVIEW_DIM or h > MAX_PREVIEW_DIM:
                    factor = max(1, (max(w, h) + MAX_PREVIEW_DIM - 1) // MAX_PREVIEW_DIM)
                    img = img.subsample(factor, factor)
                return img
        except Exception:
            return None
        return None

    # ------------------------------------------------------------------
    # Ghi thông báo vào khung chat
    # ------------------------------------------------------------------

    def _append_overview_system(self, text: str, kind_tag: str = "SYSTEM") -> None:
        rec = ChatRecord(kind="system", sender=kind_tag, text=text, timestamp=now_hhmmss())
        self._system_feed.append(rec)
        if self.node.active_peer_key is None:
            self._render_record_line(rec)

    def _append_notice_current_view(self, text: str, kind_tag: str = "SYSTEM") -> None:
        rec = ChatRecord(kind="system", sender=kind_tag, text=text, timestamp=now_hhmmss())
        active_key = self.node.active_peer_key
        if active_key is None:
            self._system_feed.append(rec)
        else:
            with self.node._lock:
                conv = self.node._conversations.get(active_key)
                if conv is not None:
                    conv.messages.append(rec)
        self._render_record_line(rec)

    def _append_error_current_view(self, text: str) -> None:
        self._append_notice_current_view(f"[Lỗi] {text}", kind_tag="ERROR")
        self._show_banner(text, "error", duration=6000)

    # ------------------------------------------------------------------
    # Thanh thông báo (banner) & Network Log
    # ------------------------------------------------------------------

    def _show_banner(
        self,
        text: str,
        level: str = "info",
        action: Optional[Tuple[str, Callable[[], None]]] = None,
        duration: int = 4500,
    ) -> None:
        if self._closed:
            return
        color, soft, icon = _BANNER_LEVELS.get(level, _BANNER_LEVELS["info"])
        self.banner.set_fill(soft)
        self.banner_icon.configure(text=icon, bg=soft, fg=color)
        self.banner_label.configure(text=text, bg=soft)
        self.banner_close.configure(bg=soft)
        if action is not None:
            label, callback = action

            def run_action(cb: Callable[[], None] = callback) -> None:
                self._hide_banner()
                cb()

            self.banner_action_btn.set_outer_bg(soft)
            self.banner_action_btn.set_text(label)
            self.banner_action_btn.command = run_action
            self.banner_action_btn.grid()
        else:
            self.banner_action_btn.grid_remove()
        self.banner_holder.grid()
        if duration > 0:
            self._schedule("banner_hide", duration, self._hide_banner)
        else:
            self._cancel("banner_hide")

    def _hide_banner(self) -> None:
        self._cancel("banner_hide")
        if not self._closed:
            self.banner_holder.grid_remove()

    def _log(self, category: str, message: str) -> None:
        if self._closed:
            return
        lt = self.log_text
        lt.configure(state="normal")
        lt.insert("end", f"{now_hhmmss()}  ", ("log_time",))
        lt.insert("end", f"{category:<4}  ", (f"log_{category}",))
        lt.insert("end", f"{message}\n", ("log_msg",))
        line_count = int(lt.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            lt.delete("1.0", f"{line_count - MAX_LOG_LINES}.0")
        lt.see("end")
        lt.configure(state="disabled")
        self._log_count += 1
        self.log_count_var.set(f"{self._log_count} sự kiện")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self._log_count = 0
        self.log_count_var.set("0 sự kiện")

    # ------------------------------------------------------------------
    # Tiến độ truyền file
    # ------------------------------------------------------------------

    def _show_progress(self, icon: str, title: str, pct: float, detail: str) -> None:
        self.progress_icon.configure(text=icon)
        self.progress_label_var.set(title)
        self.progress_pct_var.set(pct)
        self.progress_pct_text_var.set(f"{pct:.0f}%")
        self.progress_detail_var.set(detail)
        self.progress_frame.grid()
        if pct >= 100:
            self._schedule("progress_hide", 5000, self.progress_frame.grid_remove)
        else:
            self._cancel("progress_hide")

    def _transfer_speed(self, file_id: str, done_bytes: int, total_bytes: int) -> str:
        started = self._transfer_started.setdefault(file_id, time.monotonic())
        elapsed = max(1e-3, time.monotonic() - started)
        speed = done_bytes / elapsed
        if done_bytes <= 0 or speed <= 0:
            return "đang khởi tạo…"
        remaining = max(0.0, (total_bytes - done_bytes) / speed)
        return f"{format_size(int(speed))}/s · còn ~{remaining:.0f}s"

    # ------------------------------------------------------------------
    # Gửi tin, gửi file & bộ lệnh "/" (Mục 4 & 5.3)
    # ------------------------------------------------------------------

    def send_current_message(self) -> None:
        raw_text = self._get_input_content()
        stripped = raw_text.strip()
        if not stripped:
            return

        if stripped.startswith("/"):
            self._clear_input()
            self.handle_slash_command(stripped)
            return

        active_key = self.node.active_peer_key
        if not active_key:
            self._append_error_current_view(
                "Bạn chưa chọn người nhận. Hãy bấm chọn một peer ở cột trái hoặc gõ /chat <tên>."
            )
            return

        payload_bytes = measure_chat_bytes(raw_text, sender=self.node.username)
        if payload_bytes > MAX_SIZE:
            self._append_error_current_view(
                f"Tin nhắn vượt quá giới hạn frame {MAX_SIZE:,} byte. Hãy rút gọn nội dung."
            )
            return

        try:
            rec = self.node.send_chat(active_key, raw_text)
            self._clear_input()
            self._render_record_line(rec)
            conv = self._get_active_conversation()
            target = conv.name if conv is not None else "peer"
            self._log("TCP", f"▶ chat  {payload_bytes + 4} B (header 4 + JSON {payload_bytes})  → {target}")
        except ConnectionError:
            conv = self._get_active_conversation()
            if conv is not None:
                self._pending_chat_after_connect.setdefault(active_key, []).append(raw_text)
                self._clear_input()
                self._append_notice_current_view(
                    f"Đang mở lại kết nối TCP tới {conv.name} ({conv.endpoint}) để gửi tin…"
                )
                self.open_peer_conversation(conv.ip, conv.tcp_port, active_key)
            else:
                self._append_error_current_view("Chưa có kết nối TCP trực tiếp tới peer này.")
        except Exception as err:
            self._append_error_current_view(str(err))

    def handle_slash_command(self, cmd_line: str) -> None:
        parts = cmd_line.strip().split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/help":
            self.show_help_in_chat()
            return

        if cmd == "/list":
            rows = self.node.get_conversations_snapshot()
            if not rows:
                self._append_notice_current_view(
                    "Danh sách peer trống — chưa phát hiện người dùng nào khác trên mạng LAN."
                )
                return
            lines = ["Danh sách peer (UDP Discovery & P2P):", ""]
            for idx, r in enumerate(rows, start=1):
                st = r.status if (r.discovered or r.connected) else "offline"
                tcp_txt = "đã nối TCP" if r.connected else "chưa nối TCP"
                unread_txt = f" · chưa đọc: {r.unread_count}" if r.unread_count else ""
                lines.append(f"{idx:>2}. {r.name}  ·  {r.ip}:{r.tcp_port}  ·  {st}  ·  {tcp_txt}{unread_txt}")
            self._append_notice_current_view("\n".join(lines), kind_tag="CARD")
            return

        if cmd == "/chat":
            resolved, err = self.node.resolve_peer_target(arg)
            if resolved is None:
                self._append_error_current_view(err)
                return
            ip, port, pkey = resolved
            self.open_peer_conversation(ip, port, pkey)
            return

        if cmd == "/status":
            target = arg.lower()
            if target not in VALID_PEER_STATUSES:
                self._append_error_current_view("Cách dùng: /status online  hoặc  /status away")
                return
            self.set_presence_status(target)
            return

        if cmd == "/send":
            active_key = self.node.active_peer_key
            if not active_key:
                self._append_error_current_view(
                    "Hãy chọn một peer để chat trước khi dùng lệnh /send <đường_dẫn_file>."
                )
                return
            cleaned_path = arg.strip().strip('"').strip("'")
            if not cleaned_path:
                self.choose_and_send_file()
                return
            self._start_file_transfer(active_key, cleaned_path)
            return

        if cmd == "/leave":
            if self.node.active_peer_key is None:
                self._append_notice_current_view("Bạn đang ở sảnh chờ P2P.")
            else:
                self.leave_active_conversation()
            return

        if cmd == "/quit":
            self.on_close()
            return

        self._append_error_current_view(
            f"Lệnh '{cmd}' không hợp lệ. Gõ /help để xem trợ giúp "
            "(/list, /chat, /send, /status, /leave, /quit)."
        )

    def show_help_in_chat(self) -> None:
        help_text = (
            "Các lệnh P2P LAN Chat & File Sharing\n"
            "\n"
            "/list                        Danh sách peer: tên, IP, TCP port, trạng thái, tin chưa đọc\n"
            "/chat <tên | STT | ip:port>  Mở kết nối TCP trực tiếp và chuyển sang hội thoại\n"
            "/send <đường_dẫn_file>       Gửi file cho peer đang chat (bên nhận tự lưu downloads/)\n"
            "/status <online|away>        Đổi trạng thái hiện diện và phát qua UDP\n"
            "/leave                       Đóng TCP với peer hiện tại, quay về sảnh chờ\n"
            "/quit                        Rời mạng, đóng mọi kết nối và thoát chương trình\n"
            "/help                        Hiện lại bảng hướng dẫn này"
        )
        self._append_notice_current_view(help_text, kind_tag="CARD")

    def choose_and_send_file(self) -> None:
        active_key = self.node.active_peer_key
        if not active_key:
            self._append_error_current_view("Hãy chọn một peer để gửi tệp.")
            return
        filepath = filedialog.askopenfilename(
            parent=self.root,
            title="Chọn tệp hoặc hình ảnh gửi trực tiếp qua TCP P2P",
            filetypes=[
                ("Tất cả tệp & hình ảnh", "*.*"),
                ("Hình ảnh (PNG, GIF, JPG, WebP)", "*.png *.gif *.jpg *.jpeg *.bmp *.webp"),
                ("Tài liệu & Nén", "*.pdf *.txt *.docx *.xlsx *.pptx *.zip"),
            ],
        )
        if not filepath:
            return
        self._start_file_transfer(active_key, filepath)

    def _start_file_transfer(self, peer_key: str, filepath: str) -> None:
        try:
            self.node.send_file_async(peer_key, filepath)
        except Exception as err:
            self._append_error_current_view(str(err))

    def open_downloads_folder(self) -> None:
        os.makedirs(self.node.downloads_dir, exist_ok=True)
        self._open_file_or_folder(self.node.downloads_dir)

    @staticmethod
    def _open_file_or_folder(target_path: str) -> None:
        try:
            if sys.platform.startswith("win"):
                os.startfile(target_path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", target_path])
            else:
                subprocess.Popen(["xdg-open", target_path])
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Nhận sự kiện từ P2PNode (hàng đợi → luồng Tk, không chặn giao diện)
    # ------------------------------------------------------------------

    def _poll_events(self) -> None:
        if self._closed:
            return
        try:
            while True:
                ev = self.node.events.get_nowait()
                self._handle_p2p_event(ev)
        except queue.Empty:
            pass
        if not self._closed:
            self._poll_after_id = self.root.after(POLL_INTERVAL_MS, self._poll_events)

    def _handle_p2p_event(self, ev: P2PEvent) -> None:
        etype = ev.type
        d = ev.data
        active = self.node.active_peer_key == ev.peer_key

        if etype == P2P_EVENT_PEER_DISCOVERED:
            self._refresh_peer_sidebar()
            self._log("UDP", f"▼ presence  {d['name']}  {d['ip']}:{d['tcp_port']}  status={d['status']}  → peer mới")
            self._show_banner(f"{d['name']} vừa online trên LAN ({d['ip']}:{d['tcp_port']}).", "success", duration=3000)
            if active:
                self._update_banner_and_composer_state(self._get_active_conversation())
            return

        if etype == P2P_EVENT_PEER_LEFT:
            self._refresh_peer_sidebar()
            why = "đã thoát" if d.get("reason") == "bye" else "mất tín hiệu quá 10 giây"
            msg = f"{d['name']} ({d['ip']}:{d['tcp_port']}) đã offline — {why}."
            self._log("UDP", f"✕ {d['name']} offline ({why})")
            if active:
                self._append_notice_current_view(msg)
                self._update_banner_and_composer_state(self._get_active_conversation())
                self._show_banner(msg, "warning")
            return

        if etype == P2P_EVENT_PEER_STATUS:
            self._refresh_peer_sidebar()
            if active:
                self._update_banner_and_composer_state(self._get_active_conversation())
            if d.get("status_changed"):
                self._log("UDP", f"▼ {d['name']} đổi trạng thái → {d['status']}")
                if active:
                    self._append_notice_current_view(f"{d['name']} chuyển sang '{d['status']}'.")
            return

        if etype == P2P_EVENT_CONNECTED:
            self._connecting_keys.discard(ev.peer_key)
            if d.get("select"):
                self.node.set_active_peer(ev.peer_key)

            queued = self._pending_chat_after_connect.pop(ev.peer_key, [])
            for text in queued:
                try:
                    self.node.send_chat(ev.peer_key, text)
                    self._log("TCP", f"▶ chat (hàng chờ) → {d['name']}")
                except Exception as err:
                    self._append_error_current_view(str(err))

            self._refresh_peer_sidebar()
            how = "tái sử dụng phiên đang mở" if d.get("reused") else "bắt tay hello hai chiều OK"
            self._log("TCP", f"⇄ {how}  {d['name']}  {d['ip']}:{d['tcp_port']}")
            if self.node.active_peer_key == ev.peer_key:
                self._render_active_view()
                if not d.get("reused"):
                    self._append_notice_current_view(
                        f"Đã thiết lập kết nối TCP trực tiếp với {d['name']} ({d['ip']}:{d['tcp_port']})."
                    )
            else:
                self._show_banner(
                    f"⚡ {d['name']} ({d['ip']}:{d['tcp_port']}) đã kết nối trực tiếp tới bạn.",
                    "info",
                    action=("Mở chat", lambda k=ev.peer_key: self._open_conversation_by_key(k)),
                    duration=6000,
                )
            return

        if etype == P2P_EVENT_DISCONNECTED:
            self._pending_chat_after_connect.pop(ev.peer_key, None)
            self._connecting_keys.discard(ev.peer_key)
            self._refresh_peer_sidebar()
            reason = str(d.get("reason") or "Đã ngắt kết nối TCP.")
            self._log("TCP", f"✕ đóng phiên  {d.get('name', '')}: {reason}")
            if active:
                self._update_banner_and_composer_state(self._get_active_conversation())
                self._append_notice_current_view(reason)
                self._show_banner(reason, "warning")
            return

        if etype == P2P_EVENT_CHAT:
            self._refresh_peer_sidebar()
            sender, text = str(d["sender"]), str(d["text"])
            self._log("TCP", f"◀ chat  {measure_chat_bytes(text, sender) + 4} B  ← {sender}")
            if active:
                self._render_record_line(
                    ChatRecord(kind="chat", sender=sender, text=text, timestamp=str(d["timestamp"]), outgoing=False)
                )
            else:
                preview = text if len(text) <= 60 else text[:57] + "…"
                self._show_banner(
                    f"💬 {sender}: {preview}   (chưa đọc: {d['unread_count']})",
                    "info",
                    action=("Xem", lambda k=ev.peer_key: self._open_conversation_by_key(k)),
                    duration=6000,
                )
            return

        if etype == P2P_EVENT_FILE_PROGRESS:
            fid = str(d["file_id"])
            pct = float(d["percent"])
            done_b, total_b = int(d["bytes_done"]), int(d["total_bytes"])
            fname, pname = str(d["filename"]), str(d["peer_name"])
            sending = d["direction"] == "send"
            if fid not in self._transfer_started:
                chunks = (total_b + FILE_CHUNK_SIZE - 1) // FILE_CHUNK_SIZE
                arrow = "▶" if sending else "◀"
                self._log("FILE", f"{arrow} file_start  {fname}  {format_size(total_b)}  ({chunks} chunk × 48 KiB)  {'→' if sending else '←'} {pname}")
            speed = self._transfer_speed(fid, done_b, total_b)
            title = f"Đang gửi {fname} tới {pname}" if sending else f"Đang nhận {fname} từ {pname}"
            self._show_progress(
                "📤" if sending else "📥",
                title,
                pct,
                f"{format_size(done_b)} / {format_size(total_b)}  ·  {speed}",
            )
            return

        if etype == P2P_EVENT_FILE_SENT:
            fname, size, pname = str(d["filename"]), int(d["size"]), str(d["peer_name"])
            speed = self._transfer_speed(str(d["file_id"]), size, size)
            self._transfer_started.pop(str(d["file_id"]), None)
            self._log("FILE", f"✔ file_end  đã gửi {fname} ({format_size(size)}) → {pname}")
            self._show_progress("✅", f"Đã gửi {fname} tới {pname}", 100.0, f"{format_size(size)}  ·  {speed}")
            if active:
                self._render_record_line(
                    ChatRecord(
                        kind="file",
                        sender=self.node.username,
                        text=f"Đã gửi tệp: {fname}",
                        timestamp=str(d["timestamp"]),
                        outgoing=True,
                        filename=fname,
                        file_size=size,
                        saved_path=str(d["source_path"]),
                    )
                )
            return

        if etype == P2P_EVENT_FILE_RECEIVED:
            fname, size = str(d["filename"]), int(d["size"])
            saved_path, sender = str(d["saved_path"]), str(d["sender"])
            speed = self._transfer_speed(str(d["file_id"]), size, size)
            self._transfer_started.pop(str(d["file_id"]), None)
            self._log("FILE", f"✔ file_end  đã nhận {fname} ({format_size(size)}) ← {sender} · lưu downloads/")
            self._show_progress("✅", f"Đã nhận {fname} từ {sender} → downloads/", 100.0, f"{format_size(size)}  ·  {speed}")
            self._refresh_peer_sidebar()
            if active:
                self._render_record_line(
                    ChatRecord(
                        kind="file",
                        sender=sender,
                        text=f"Đã nhận tệp: {fname}",
                        timestamp=str(d["timestamp"]),
                        outgoing=False,
                        filename=fname,
                        file_size=size,
                        saved_path=saved_path,
                    )
                )
            else:
                self._show_banner(
                    f"📥 {sender} vừa gửi tệp {fname} — đã tự lưu vào downloads/.",
                    "success",
                    action=("Xem", lambda k=ev.peer_key: self._open_conversation_by_key(k)),
                    duration=6000,
                )
            return

        if etype == P2P_EVENT_ERROR:
            message = str(d.get("message", "Đã xảy ra lỗi."))
            if ev.peer_key:
                self._connecting_keys.discard(ev.peer_key)
            self._log("ERR", message)
            self._append_error_current_view(message)
            if active:
                self._update_banner_and_composer_state(self._get_active_conversation())
            return

    # ------------------------------------------------------------------
    # Đóng ứng dụng
    # ------------------------------------------------------------------

    def on_close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._poll_after_id is not None:
            try:
                self.root.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None
        for name in list(self._after_jobs):
            self._cancel(name)
        try:
            self.status_badge.stop()
        except Exception:
            pass

        # Dừng UDP và join luồng có thể mất thời gian; không bao giờ làm trên luồng Tk.
        self._shutdown_thread = threading.Thread(
            target=self.node.stop,
            name="p2p-shutdown-worker",
            daemon=False,
        )
        self._shutdown_thread.start()

        try:
            self._clear_chat_widgets()
        except Exception:
            pass
        self._widget_refs.clear()

        for var_attr in (
            "direct_target_var",
            "peer_count_var",
            "progress_label_var",
            "progress_pct_var",
            "progress_pct_text_var",
            "progress_detail_var",
            "byte_counter_var",
            "log_count_var",
        ):
            setattr(self, var_attr, None)

        try:
            self.root.destroy()
        except Exception:
            pass
        gc.collect()


def main(argv=None) -> None:
    args = parse_args(argv)
    enable_windows_dpi_awareness()

    chosen_port = args.port if args.port is not None else pick_available_tcp_port(args.bind)
    node = P2PNode(
        username=args.name,
        bind_host=args.bind,
        tcp_port=chosen_port,
        udp_port=args.udp_port,
        initial_status=args.status,
        downloads_dir=args.downloads,
    )

    root = tk.Tk()
    P2PChatGUI(root, node=node, auto_start_node=True)
    root.mainloop()


if __name__ == "__main__":
    main()
