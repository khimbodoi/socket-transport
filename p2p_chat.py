"""Chương trình P2P LAN Chat & File Sharing hợp nhất (Giao diện Discord Dark Mode) — Đúng chuẩn đề bài.

Mỗi người dùng chạy CÙNG MỘT chương trình này (không cần bật server trung tâm):
    py -X utf8 p2p_chat.py --name "Minh Khang" --port 5001
    py -X utf8 p2p_chat.py --name "Thái Hoà" --port 5002

Đáp ứng trọn vẹn các yêu cầu kỹ thuật của đề:
1. Khám phá Peer qua UDP Broadcast mỗi 3 giây, bảng (name, IP, TCP port, status), tự xóa sau 10 giây mất tín hiệu.
2. Trạng thái hiện diện `online` / `away` do người dùng chọn (nút góc dưới trái hoặc `/status online|away`), phát qua UDP.
3. Mỗi tiến trình vừa có TCP Acceptor lắng nghe kết nối đến, vừa mở kết nối TCP trực tiếp tới peer được chọn.
4. Hỗ trợ nhiều kết nối peer đồng thời, lưu lịch sử hội thoại riêng từng người + đếm số tin chưa đọc (`unread count`).
5. Gửi file trực tiếp cho người đang chat kèm thanh tiến độ phần trăm (%), tự động lưu vào `downloads/` chống ghi đè,
   xóa file `.part` dở dang khi lỗi mạng, và vẫn chat bình thường trong lúc đang truyền file.
6. Hỗ trợ đầy đủ cả thao tác GUI lẫn bộ lệnh `/list`, `/chat`, `/send`, `/status`, `/help`, `/leave`, `/quit`
   và chặn báo trợ giúp ngắn khi gõ lệnh `/...` không hợp lệ.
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
import tkinter as tk
from tkinter import filedialog, font as tkfont, ttk
from typing import Dict, List, Optional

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
from protocol import MAX_FILE_SIZE, VALID_PEER_STATUSES, make_message
from transport import MAX_SIZE

try:
    from PIL import Image, ImageTk

    HAS_PIL = True
except Exception:
    HAS_PIL = False

POLL_INTERVAL_MS = 40
MAX_PREVIEW_DIM = 300
DEFAULT_PORT_CANDIDATES = range(5001, 5030)

# Bảng màu Dark Mode chuẩn phong cách Discord
DC_RAIL_BG = "#1E1F22"
DC_SIDEBAR_BG = "#2B2D31"
DC_USERBAR_BG = "#232428"
DC_CHAT_BG = "#313338"
DC_INPUT_BG = "#383A40"
DC_HOVER_BG = "#404249"
DC_DIVIDER = "#1F2023"
DC_TEXT_BRIGHT = "#F2F3F5"
DC_TEXT_BODY = "#DBDEE1"
DC_TEXT_MUTED = "#949BA4"
DC_TEXT_FAINT = "#80848E"
DC_BLURPLE = "#5865F2"
DC_BLURPLE_HOVER = "#4752C4"
DC_GREEN = "#23A55A"
DC_GREEN_BTN = "#248046"
DC_GREEN_HOVER = "#1A6334"
DC_RED_BTN = "#DA373C"
DC_RED_HOVER = "#A12828"
DC_RED_TEXT = "#F23F43"
DC_GOLD = "#F0B232"
DC_CYAN = "#00A8FC"

_NON_TYPING_KEYSYMS = frozenset(
    {
        "Shift_L",
        "Shift_R",
        "Control_L",
        "Control_R",
        "Alt_L",
        "Alt_R",
        "Win_L",
        "Win_R",
        "Super_L",
        "Super_R",
        "Caps_Lock",
        "Num_Lock",
        "Scroll_Lock",
        "Escape",
        "Return",
        "KP_Enter",
        "Tab",
        "ISO_Left_Tab",
        "BackSpace",
        "Delete",
        "Insert",
        "Home",
        "End",
        "Prior",
        "Next",
        "Left",
        "Right",
        "Up",
        "Down",
        *(f"F{i}" for i in range(1, 13)),
    }
)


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


class P2PChatGUI:
    """Giao diện P2P LAN Chat & File Sharing phong cách Discord Dark Mode."""

    def __init__(
        self,
        root: tk.Tk,
        node: P2PNode,
        auto_start_node: bool = True,
    ) -> None:
        self.root = root
        self.node = node
        if auto_start_node:
            self.node.start()

        self.root.title(
            f"LAN P2P Chat — {self.node.username} ({self.node.local_ip}:{self.node.tcp_port})"
        )
        self.root.configure(bg=DC_RAIL_BG)
        self.root.resizable(True, True)

        self._is_fullscreen = False
        self._ime_composing = False
        self._updating_peer_listbox = False
        self._closed = False
        self._shutdown_thread: Optional[threading.Thread] = None
        self._poll_after_id: Optional[str] = None

        self._peer_rows: List[PeerConversation] = []
        self._system_feed: List[ChatRecord] = []
        self._widget_refs: List[object] = []
        self._pending_chat_after_connect: Dict[str, List[str]] = {}

        self.direct_target_var = tk.StringVar(master=self.root)
        self.endpoint_info_var = tk.StringVar(
            master=self.root,
            value=(
                f"📡 Lắng nghe TCP: {self.node.local_ip}:{self.node.tcp_port}   •   "
                f"UDP Discovery: {self.node.udp_port}"
            ),
        )
        self.peer_count_var = tk.StringVar(master=self.root, value="PEERS TRÊN LAN (0)")
        self.chat_banner_var = tk.StringVar(master=self.root)
        self.progress_label_var = tk.StringVar(master=self.root, value="")
        self.progress_pct_var = tk.DoubleVar(master=self.root, value=0.0)
        self.byte_counter_var = tk.StringVar(master=self.root)
        self.user_status_text_var = tk.StringVar(master=self.root)

        self._setup_styles()
        self._build_layout()
        self._bind_events()
        self._refresh_status_controls()
        self._refresh_peer_sidebar()
        self._render_active_view()
        self._update_byte_counter()
        self._apply_dpi_safe_geometry()
        enable_windows_dark_titlebar(self.root)

        self._append_overview_system(
            f"Đã khởi chạy P2P Node '{self.node.username}' tại TCP {self.node.local_ip}:{self.node.tcp_port} "
            f"(UDP quảng bá cổng {self.node.udp_port} mỗi {self.node._broadcast_interval:g}s, "
            f"tự lưu file nhận vào '{self.node.downloads_dir}'). Gõ /help để xem danh sách lệnh."
        )
        self._poll_after_id = self.root.after(POLL_INTERVAL_MS, self._poll_events)

    # ------------------------------------------------------------------
    # Thiết lập Style & Bố cục Discord Dark Mode
    # ------------------------------------------------------------------

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        style.configure(
            "TopInfo.TLabel",
            background=DC_USERBAR_BG,
            foreground=DC_TEXT_BODY,
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "SidebarLabel.TLabel",
            background=DC_SIDEBAR_BG,
            foreground=DC_TEXT_MUTED,
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "SidebarCardLabel.TLabel",
            background=DC_USERBAR_BG,
            foreground=DC_TEXT_MUTED,
            font=("Segoe UI", 9, "bold"),
        )
        style.configure(
            "Hint.TLabel",
            background=DC_CHAT_BG,
            foreground=DC_TEXT_FAINT,
            font=("Segoe UI", 10),
        )

        style.configure(
            "Dark.TEntry",
            fieldbackground=DC_RAIL_BG,
            foreground=DC_TEXT_BRIGHT,
            insertcolor=DC_TEXT_BRIGHT,
            bordercolor=DC_DIVIDER,
            lightcolor=DC_DIVIDER,
            darkcolor=DC_DIVIDER,
            padding=(8, 6),
        )
        style.map(
            "Dark.TEntry",
            fieldbackground=[("disabled", "#26282C"), ("focus", "#18191C")],
            foreground=[("disabled", DC_TEXT_FAINT)],
            bordercolor=[("focus", DC_BLURPLE)],
        )

        style.configure(
            "Action.TButton",
            background=DC_BLURPLE,
            foreground="#FFFFFF",
            bordercolor=DC_BLURPLE,
            lightcolor=DC_BLURPLE,
            darkcolor=DC_BLURPLE,
            focusthickness=0,
            font=("Segoe UI", 11, "bold"),
            padding=(14, 7),
        )
        style.map(
            "Action.TButton",
            background=[("disabled", "#424678"), ("pressed", "#3C45A5"), ("active", DC_BLURPLE_HOVER)],
            foreground=[("disabled", "#949BA4")],
            bordercolor=[("disabled", "#424678"), ("active", DC_BLURPLE_HOVER)],
        )

        style.configure(
            "Secondary.TButton",
            background="#4E5058",
            foreground=DC_TEXT_BRIGHT,
            bordercolor="#4E5058",
            lightcolor="#4E5058",
            darkcolor="#4E5058",
            focusthickness=0,
            font=("Segoe UI", 10, "bold"),
            padding=(11, 6),
        )
        style.map(
            "Secondary.TButton",
            background=[("disabled", "#404249"), ("pressed", "#3F4147"), ("active", "#6D6F78")],
            foreground=[("disabled", "#80848E")],
            bordercolor=[("disabled", "#4E5058"), ("active", "#6D6F78")],
        )

        style.configure(
            "Danger.TButton",
            background=DC_RED_BTN,
            foreground="#FFFFFF",
            bordercolor=DC_RED_BTN,
            lightcolor=DC_RED_BTN,
            darkcolor=DC_RED_BTN,
            focusthickness=0,
            font=("Segoe UI", 10, "bold"),
            padding=(11, 6),
        )
        style.map(
            "Danger.TButton",
            background=[("disabled", "#5C2A2D"), ("pressed", "#8E2225"), ("active", DC_RED_HOVER)],
            foreground=[("disabled", "#949BA4")],
        )

        style.configure(
            "Inline.TButton",
            background="#404249",
            foreground=DC_TEXT_BODY,
            bordercolor="#4E5058",
            focusthickness=0,
            font=("Segoe UI", 10),
            padding=(8, 2),
        )
        style.map(
            "Inline.TButton",
            background=[("active", DC_BLURPLE)],
            foreground=[("active", "#FFFFFF")],
        )

        style.configure(
            "Discord.Horizontal.TProgressbar",
            troughcolor=DC_RAIL_BG,
            background=DC_BLURPLE,
            bordercolor=DC_RAIL_BG,
            lightcolor=DC_BLURPLE,
            darkcolor=DC_BLURPLE,
            thickness=10,
        )

        style.configure(
            "Discord.Vertical.TScrollbar",
            troughcolor=DC_SIDEBAR_BG,
            background="#1A1B1E",
            bordercolor=DC_SIDEBAR_BG,
            arrowcolor=DC_TEXT_MUTED,
            gripcount=0,
        )
        style.map("Discord.Vertical.TScrollbar", background=[("active", "#4E5058")])

    def _draw_rail_icon(self) -> None:
        c = self._rail_canvas
        c.delete("all")
        c.create_rectangle(0, 14, 5, 50, fill="#FFFFFF", outline="")
        c.create_oval(14, 8, 62, 56, fill=DC_BLURPLE, outline="")
        c.create_rectangle(24, 8, 52, 56, fill=DC_BLURPLE, outline="")
        c.create_rectangle(14, 18, 62, 46, fill=DC_BLURPLE, outline="")
        c.create_text(38, 32, text="P2P", fill="#FFFFFF", font=("Segoe UI", 12, "bold"))

    def _draw_user_avatar(self, dot_color: str) -> None:
        c = self._avatar_canvas
        c.delete("all")
        letter = (self.node.username.strip()[:1] or "U").upper()
        c.create_oval(2, 2, 44, 44, fill=DC_BLURPLE, outline="")
        c.create_text(23, 23, text=letter, fill="#FFFFFF", font=("Segoe UI", 14, "bold"))
        c.create_oval(30, 30, 46, 46, fill=DC_USERBAR_BG, outline="")
        c.create_oval(33, 33, 43, 43, fill=dot_color, outline="")

    def _build_layout(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        # 1. Thanh thông tin trên cùng
        top_bar = tk.Frame(self.root, bg=DC_USERBAR_BG, padx=14, pady=9)
        top_bar.grid(row=0, column=0, sticky="ew")
        top_bar.columnconfigure(0, weight=1)

        ttk.Label(top_bar, textvariable=self.endpoint_info_var, style="TopInfo.TLabel").grid(
            row=0, column=0, sticky="w"
        )

        self.open_downloads_btn = ttk.Button(
            top_bar,
            text="📂 Thư mục downloads/",
            style="Secondary.TButton",
            command=self.open_downloads_folder,
        )
        self.open_downloads_btn.grid(row=0, column=1, sticky="e", padx=(0, 8))

        self.help_btn = ttk.Button(
            top_bar,
            text="❓ Trợ giúp (/help)",
            style="Secondary.TButton",
            command=self.show_help_in_chat,
        )
        self.help_btn.grid(row=0, column=2, sticky="e", padx=(0, 8))

        self.fullscreen_btn = ttk.Button(
            top_bar,
            text="⛶ Toàn màn hình",
            style="Secondary.TButton",
            command=self.toggle_fullscreen,
        )
        self.fullscreen_btn.grid(row=0, column=3, sticky="e")

        tk.Frame(self.root, bg=DC_DIVIDER, height=1).grid(row=0, column=0, sticky="sew")

        # 2. Thân 3 cột phong cách Discord DM
        workspace = tk.Frame(self.root, bg=DC_RAIL_BG)
        workspace.grid(row=1, column=0, sticky="nsew")
        workspace.columnconfigure(2, weight=1)
        workspace.rowconfigure(0, weight=1)

        # 2A. Rail trái
        rail = tk.Frame(workspace, bg=DC_RAIL_BG, width=76)
        rail.grid(row=0, column=0, sticky="ns")
        rail.grid_propagate(False)

        self._rail_canvas = tk.Canvas(
            rail, width=74, height=64, bg=DC_RAIL_BG, highlightthickness=0
        )
        self._rail_canvas.pack(pady=(12, 6))
        self._draw_rail_icon()

        tk.Frame(rail, bg="#35363C", height=2, width=40).pack(pady=8)
        tk.Label(
            rail,
            text="UDP\n3s/10s",
            bg=DC_RAIL_BG,
            fg=DC_TEXT_FAINT,
            font=("Consolas", 9, "bold"),
            justify="center",
        ).pack(pady=4)

        # 2B. Sidebar danh sách Peer & Hồ sơ cá nhân
        sidebar = tk.Frame(workspace, bg=DC_SIDEBAR_BG)
        sidebar.grid(row=0, column=1, sticky="ns")
        sidebar.rowconfigure(2, weight=1)

        srv_hdr = tk.Frame(sidebar, bg=DC_SIDEBAR_BG, padx=14, pady=12)
        srv_hdr.grid(row=0, column=0, sticky="ew")
        srv_hdr.columnconfigure(0, weight=1)
        tk.Label(
            srv_hdr,
            text="Tin nhắn trực tiếp P2P",
            bg=DC_SIDEBAR_BG,
            fg=DC_TEXT_BRIGHT,
            font=("Segoe UI", 12, "bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        ttk.Button(
            srv_hdr,
            text="🏠 Sảnh",
            style="Inline.TButton",
            command=self.leave_active_conversation,
        ).grid(row=0, column=1, sticky="e")
        tk.Frame(sidebar, bg=DC_DIVIDER, height=1).grid(row=0, column=0, sticky="sew")

        ttk.Label(sidebar, textvariable=self.peer_count_var, style="SidebarLabel.TLabel").grid(
            row=1, column=0, sticky="w", padx=14, pady=(12, 6)
        )

        self.peer_listbox = tk.Listbox(
            sidebar,
            width=26,
            exportselection=False,
            activestyle="none",
            bg=DC_SIDEBAR_BG,
            fg=DC_TEXT_BODY,
            selectbackground=DC_HOVER_BG,
            selectforeground=DC_TEXT_BRIGHT,
            font=("Segoe UI", 11),
            relief="flat",
            bd=0,
            highlightthickness=0,
        )
        self.peer_listbox.grid(row=2, column=0, sticky="nsew", padx=10, pady=(0, 10))

        # Hộp kết nối thủ công IP:Port
        direct_box = tk.Frame(sidebar, bg=DC_USERBAR_BG, padx=12, pady=10)
        direct_box.grid(row=3, column=0, sticky="ew", padx=10, pady=(0, 10))

        ttk.Label(
            direct_box, text="KẾT NỐI TRỰC TIẾP IP:PORT", style="SidebarCardLabel.TLabel"
        ).pack(anchor="w", pady=(0, 6))

        self.direct_entry = ttk.Entry(
            direct_box,
            textvariable=self.direct_target_var,
            width=20,
            style="Dark.TEntry",
            font=("Segoe UI", 11),
        )
        self.direct_entry.pack(fill="x", pady=(0, 8))

        self.direct_connect_btn = ttk.Button(
            direct_box,
            text="+ Kết nối Peer",
            style="Secondary.TButton",
            command=self.connect_manual_endpoint,
        )
        self.direct_connect_btn.pack(fill="x")

        # Thẻ hồ sơ người dùng + Nút chuyển Online / Away phát qua UDP
        user_bar = tk.Frame(sidebar, bg=DC_USERBAR_BG, padx=10, pady=10)
        user_bar.grid(row=4, column=0, sticky="ew")
        user_bar.columnconfigure(1, weight=1)

        self._avatar_canvas = tk.Canvas(
            user_bar, width=46, height=46, bg=DC_USERBAR_BG, highlightthickness=0
        )
        self._avatar_canvas.grid(row=0, column=0, rowspan=2, padx=(0, 8))

        tk.Label(
            user_bar,
            text=self.node.username,
            bg=DC_USERBAR_BG,
            fg=DC_TEXT_BRIGHT,
            font=("Segoe UI", 11, "bold"),
            anchor="w",
        ).grid(row=0, column=1, sticky="ew")

        self.user_status_label = tk.Label(
            user_bar,
            textvariable=self.user_status_text_var,
            bg=DC_USERBAR_BG,
            fg=DC_GREEN,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        self.user_status_label.grid(row=1, column=1, sticky="ew")

        self.status_toggle_btn = ttk.Button(
            user_bar,
            text="🌙 Đặt Away",
            style="Inline.TButton",
            command=self.toggle_presence_status,
        )
        self.status_toggle_btn.grid(row=0, column=2, rowspan=2, padx=(6, 0))

        # 2C. Vùng Chat chính
        chat_area = tk.Frame(workspace, bg=DC_CHAT_BG)
        chat_area.grid(row=0, column=2, sticky="nsew")
        chat_area.columnconfigure(0, weight=1)
        chat_area.rowconfigure(2, weight=1)

        banner = tk.Frame(chat_area, bg=DC_CHAT_BG, padx=18, pady=11)
        banner.grid(row=0, column=0, columnspan=2, sticky="ew")
        banner.columnconfigure(0, weight=1)

        tk.Label(
            banner,
            textvariable=self.chat_banner_var,
            bg=DC_CHAT_BG,
            fg=DC_TEXT_BRIGHT,
            font=("Segoe UI", 13, "bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self.leave_peer_btn = ttk.Button(
            banner,
            text="Ngắt chat (/leave)",
            style="Secondary.TButton",
            command=self.leave_active_conversation,
        )
        self.leave_peer_btn.grid(row=0, column=1, sticky="e")

        tk.Frame(chat_area, bg=DC_DIVIDER, height=1).grid(
            row=0, column=0, columnspan=2, sticky="sew"
        )

        # Thanh tiến độ truyền file % (ẩn khi không có file, tự hiện khi đang gửi/nhận)
        self.progress_frame = tk.Frame(chat_area, bg=DC_USERBAR_BG, padx=18, pady=7)
        self.progress_frame.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.progress_frame.columnconfigure(0, weight=1)

        tk.Label(
            self.progress_frame,
            textvariable=self.progress_label_var,
            bg=DC_USERBAR_BG,
            fg=DC_CYAN,
            font=("Segoe UI", 10, "bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", pady=(0, 4))

        self.progressbar = ttk.Progressbar(
            self.progress_frame,
            variable=self.progress_pct_var,
            maximum=100.0,
            mode="determinate",
            style="Discord.Horizontal.TProgressbar",
        )
        self.progressbar.grid(row=1, column=0, sticky="ew")
        self.progress_frame.grid_remove()

        # Lịch sử tin nhắn
        self.chat_text = tk.Text(
            chat_area,
            width=48,
            height=14,
            wrap="word",
            state="disabled",
            font=("Segoe UI", 12),
            bg=DC_CHAT_BG,
            fg=DC_TEXT_BODY,
            insertbackground=DC_TEXT_BRIGHT,
            selectbackground=DC_BLURPLE,
            selectforeground="#FFFFFF",
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=18,
            pady=12,
            spacing1=4,
            spacing3=6,
        )
        self.chat_text.grid(row=2, column=0, sticky="nsew")

        scrollbar = ttk.Scrollbar(
            chat_area,
            orient="vertical",
            command=self.chat_text.yview,
            style="Discord.Vertical.TScrollbar",
        )
        scrollbar.grid(row=2, column=1, sticky="ns")
        self.chat_text.configure(yscrollcommand=scrollbar.set)

        self.chat_text.tag_configure("time", foreground=DC_TEXT_FAINT, font=("Consolas", 11))
        self.chat_text.tag_configure("self_sender", foreground="#79B8FF", font=("Segoe UI", 12, "bold"))
        self.chat_text.tag_configure("peer_sender", foreground="#3DD68C", font=("Segoe UI", 12, "bold"))
        self.chat_text.tag_configure("body", foreground=DC_TEXT_BODY, font=("Segoe UI", 12))
        self.chat_text.tag_configure("file_meta", foreground=DC_CYAN, font=("Segoe UI", 11, "bold"))
        self.chat_text.tag_configure("unread_alert", foreground=DC_GOLD, font=("Segoe UI", 11, "bold"))
        self.chat_text.tag_configure("system", foreground=DC_TEXT_MUTED, font=("Segoe UI", 11, "italic"))
        self.chat_text.tag_configure("error", foreground=DC_RED_TEXT, font=("Segoe UI", 11, "bold"))

        # 3. Khung soạn tin 1 dòng tự giãn kèm placeholder
        bottom_wrap = tk.Frame(chat_area, bg=DC_CHAT_BG, padx=18, pady=12)
        bottom_wrap.grid(row=3, column=0, columnspan=2, sticky="ew")
        bottom_wrap.columnconfigure(0, weight=1)

        self.composer_frame = tk.Frame(
            bottom_wrap,
            bg=DC_INPUT_BG,
            highlightbackground="#26282C",
            highlightcolor=DC_BLURPLE,
            highlightthickness=1,
            padx=10,
            pady=7,
        )
        self.composer_frame.grid(row=0, column=0, sticky="ew")
        self.composer_frame.columnconfigure(1, weight=1)

        self.attach_btn = ttk.Button(
            self.composer_frame,
            text="📎 Gửi File",
            style="Secondary.TButton",
            command=self.choose_and_send_file,
        )
        self.attach_btn.grid(row=0, column=0, sticky="s", padx=(0, 8), pady=1)

        self.input_text = tk.Text(
            self.composer_frame,
            width=36,
            height=1,
            wrap="word",
            font=("Segoe UI", 12),
            bg=DC_INPUT_BG,
            fg=DC_TEXT_BODY,
            insertbackground=DC_TEXT_BRIGHT,
            insertwidth=2,
            selectbackground=DC_BLURPLE,
            selectforeground="#FFFFFF",
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=8,
            pady=6,
            undo=True,
        )
        self.input_text.grid(row=0, column=1, sticky="ew", padx=(0, 8))

        self._input_placeholder = tk.Label(
            self.composer_frame,
            text="Chọn peer bên trái hoặc gõ /list, /chat <tên>, /help...",
            bg=DC_INPUT_BG,
            fg=DC_TEXT_FAINT,
            font=("Segoe UI", 12),
            cursor="xterm",
            anchor="w",
        )
        self._input_placeholder.bind("<Button-1>", self._focus_input_from_placeholder)

        self.send_btn = ttk.Button(
            self.composer_frame,
            text="Gửi tin",
            style="Action.TButton",
            command=self.send_current_message,
        )
        self.send_btn.grid(row=0, column=2, sticky="s", pady=1)

        info_bar = tk.Frame(bottom_wrap, bg=DC_CHAT_BG)
        info_bar.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        info_bar.columnconfigure(0, weight=1)

        ttk.Label(
            info_bar,
            text="Lệnh: /list • /chat <tên|STT|ip:port> • /send <file> • /status <online|away> • /help • /leave • /quit",
            style="Hint.TLabel",
        ).grid(row=0, column=0, sticky="w")

        self.byte_counter_label = tk.Label(
            info_bar,
            textvariable=self.byte_counter_var,
            bg=DC_CHAT_BG,
            fg=DC_TEXT_FAINT,
            font=("Consolas", 10),
        )
        self.byte_counter_label.grid(row=0, column=1, sticky="e", padx=(8, 2))

    def _apply_dpi_safe_geometry(self) -> None:
        self.root.update_idletasks()
        dpi_scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        req_w = self.root.winfo_reqwidth()
        req_h = self.root.winfo_reqheight()
        scr_w = self.root.winfo_screenwidth()
        scr_h = self.root.winfo_screenheight()

        min_w = min(req_w + int(16 * dpi_scale), int(scr_w * 0.92))
        min_h = min(max(req_h, int(520 * dpi_scale)), int(scr_h * 0.80))
        init_w = min(max(min_w, int(1120 * dpi_scale)), int(scr_w * 0.94))
        init_h = min(max(min_h, int(700 * dpi_scale)), int(scr_h * 0.88))

        self.root.minsize(min_w, min_h)
        self.root.geometry(f"{init_w}x{init_h}")

    def _bind_events(self) -> None:
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.bind("<F11>", self.toggle_fullscreen)
        self.root.bind("<Escape>", self.exit_fullscreen)
        self.input_text.bind("<Return>", self._on_enter_pressed)
        self.input_text.bind("<Shift-Return>", lambda _e: None)
        self.input_text.bind("<KeyPress>", self._on_input_keypress, add=True)
        self.input_text.bind("<KeyRelease>", lambda _e: self._update_byte_counter())
        self.input_text.bind("<FocusIn>", self._on_input_focus_in, add=True)
        self.input_text.bind("<FocusOut>", self._on_input_focus_out, add=True)
        self.input_text.bind("<Button-1>", lambda _e: sync_windows_ime_font(self.input_text), add=True)
        self.input_text.bind("<<Modified>>", self._on_text_modified)
        self.peer_listbox.bind("<<ListboxSelect>>", self._on_peer_selected)
        self.direct_entry.bind("<Return>", lambda _e: self.connect_manual_endpoint())
        self.direct_entry.bind("<FocusIn>", lambda _e: sync_windows_ime_font(self.direct_entry), add=True)

    # ------------------------------------------------------------------
    # Điều khiển cửa sổ, Ô nhập & Trạng thái hiện diện
    # ------------------------------------------------------------------

    def toggle_fullscreen(self, _event=None) -> None:
        self._is_fullscreen = not self._is_fullscreen
        self.root.attributes("-fullscreen", self._is_fullscreen)
        self.fullscreen_btn.configure(
            text="🗗 Thoát toàn màn hình" if self._is_fullscreen else "⛶ Toàn màn hình"
        )

    def exit_fullscreen(self, _event=None) -> None:
        if self._is_fullscreen:
            self.toggle_fullscreen()

    def _focus_input_from_placeholder(self, _event: tk.Event) -> None:
        self.input_text.focus_set()
        self.input_text.mark_set("insert", "end")
        sync_windows_ime_font(self.input_text)

    def _on_input_focus_in(self, _event: tk.Event) -> None:
        self.composer_frame.configure(highlightbackground=DC_BLURPLE)
        sync_windows_ime_font(self.input_text)

    def _on_input_focus_out(self, _event: tk.Event) -> None:
        self._ime_composing = False
        self.composer_frame.configure(highlightbackground="#26282C")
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
            self._input_placeholder.place(in_=self.input_text, x=12, rely=0.5, anchor="w")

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
        self.byte_counter_var.set(f"{byte_len:,} / {MAX_SIZE:,} byte")
        if byte_len > MAX_SIZE:
            self.byte_counter_label.configure(fg=DC_RED_TEXT, font=("Consolas", 10, "bold"))
        else:
            self.byte_counter_label.configure(fg=DC_TEXT_FAINT, font=("Consolas", 10))
        self._auto_resize_input()
        self._update_input_placeholder()

    def _refresh_status_controls(self) -> None:
        st = self.node.status
        if st == "online":
            self.user_status_text_var.set(f"● Online • :{self.node.tcp_port}")
            self.user_status_label.configure(fg=DC_GREEN)
            self.status_toggle_btn.configure(text="🌙 Đặt Away")
            self._draw_user_avatar(DC_GREEN)
        else:
            self.user_status_text_var.set(f"🌙 Away • :{self.node.tcp_port}")
            self.user_status_label.configure(fg=DC_GOLD)
            self.status_toggle_btn.configure(text="🟢 Đặt Online")
            self._draw_user_avatar(DC_GOLD)

    def toggle_presence_status(self) -> None:
        next_status = "away" if self.node.status == "online" else "online"
        self.set_presence_status(next_status)

    def set_presence_status(self, target_status: str) -> None:
        self.node.set_status(target_status)
        self._refresh_status_controls()
        label = "Online (Trực tuyến)" if target_status == "online" else "Away (Vắng mặt)"
        self._append_notice_current_view(
            f"Đã đổi trạng thái thành {label} và quảng bá qua UDP."
        )

    # ------------------------------------------------------------------
    # Sidebar danh sách Peer & Chuyển đổi hội thoại
    # ------------------------------------------------------------------

    def _refresh_peer_sidebar(self) -> None:
        rows = self.node.get_conversations_snapshot()
        self._peer_rows = rows
        online_total = sum(1 for r in rows if r.discovered or r.connected)
        self.peer_count_var.set(f"PEERS TRÊN LAN ({online_total})")

        active_key = self.node.active_peer_key
        self._updating_peer_listbox = True
        try:
            self.peer_listbox.delete(0, "end")
            selected_idx: Optional[int] = None
            for idx, conv in enumerate(rows):
                if conv.status == "online" and (conv.discovered or conv.connected):
                    dot = "●"
                elif conv.status == "away" and (conv.discovered or conv.connected):
                    dot = "🌙"
                else:
                    dot = "○"
                tcp_mark = "⚡" if conv.connected else "  "
                unread_badge = f"  [{conv.unread_count} mới]" if conv.unread_count > 0 else ""
                line = f" {dot}{tcp_mark} {conv.name} ({conv.ip}:{conv.tcp_port}){unread_badge}"
                self.peer_listbox.insert("end", line)
                if active_key and conv.peer_key == active_key:
                    selected_idx = idx
            if selected_idx is not None:
                self.peer_listbox.selection_clear(0, "end")
                self.peer_listbox.selection_set(selected_idx)
                self.peer_listbox.see(selected_idx)
        finally:
            self._updating_peer_listbox = False

    def _on_peer_selected(self, _event: tk.Event) -> None:
        if self._updating_peer_listbox:
            return
        sel = self.peer_listbox.curselection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self._peer_rows):
            chosen = self._peer_rows[idx]
            self.open_peer_conversation(chosen.ip, chosen.tcp_port, chosen.peer_key)

    def open_peer_conversation(
        self, ip: str, tcp_port: int, peer_key: Optional[str] = None
    ) -> None:
        if peer_key:
            self.node.set_active_peer(peer_key)
            self._refresh_peer_sidebar()
            self._render_active_view()
        self.node.connect_to_peer_async(
            ip, tcp_port, peer_key_hint=peer_key, select_on_connect=True
        )

    def connect_manual_endpoint(self) -> None:
        raw = self.direct_target_var.get().strip()
        if not raw:
            self._append_error_current_view(
                "Vui lòng nhập địa chỉ Peer theo dạng IP:Port (ví dụ: 127.0.0.1:5002)."
            )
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
            self.node.disconnect_peer(peer_key)
        self.node.set_active_peer(None)
        self._refresh_peer_sidebar()
        self._render_active_view()

    # ------------------------------------------------------------------
    # Hiển thị khung Chat & Tiến độ File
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
        if conv is None:
            self.chat_banner_var.set(
                "💬 Sảnh chờ P2P  —  Chọn một Peer bên trái hoặc dùng /list, /chat <tên>"
            )
            self.leave_peer_btn.grid_remove()
            self.attach_btn.configure(state="disabled")
            self._input_placeholder.configure(
                text="Chọn peer bên trái hoặc gõ /list, /chat <tên>, /help..."
            )
        else:
            st_icon = (
                "● Online"
                if conv.status == "online" and (conv.discovered or conv.connected)
                else ("🌙 Away" if conv.status == "away" else "○ Offline")
            )
            tcp_desc = "Đã nối TCP trực tiếp" if conv.connected else "Đang mở kết nối TCP..."
            self.chat_banner_var.set(
                f"{conv.name}  •  {conv.ip}:{conv.tcp_port}   [{st_icon} — {tcp_desc}]"
            )
            self.leave_peer_btn.grid()
            self.attach_btn.configure(state="normal" if conv.connected else "disabled")
            self._input_placeholder.configure(text=f"Nhắn tin trực tiếp tới {conv.name}...")

    def _render_active_view(self) -> None:
        conv = self._get_active_conversation()
        self._update_banner_and_composer_state(conv)

        self.chat_text.configure(state="normal")
        self.chat_text.delete("1.0", "end")
        self._widget_refs.clear()
        self.chat_text.configure(state="disabled")

        records = conv.messages if conv is not None else self._system_feed
        for rec in records:
            self._render_record_line(rec)

    def _render_record_line(self, rec: ChatRecord) -> None:
        self.chat_text.configure(state="normal")
        try:
            if rec.kind == "system":
                tag = "error" if rec.sender == "ERROR" else (
                    "unread_alert" if rec.sender == "UNREAD" else "system"
                )
                self.chat_text.insert("end", f"[{rec.timestamp}] {rec.text}\n", (tag,))
            elif rec.kind == "chat":
                sender_tag = "self_sender" if rec.outgoing else "peer_sender"
                label = f"Bạn ({rec.sender})" if rec.outgoing else rec.sender
                self.chat_text.insert("end", f"[{rec.timestamp}] ", ("time",))
                self.chat_text.insert("end", f"{label}: ", (sender_tag,))
                self.chat_text.insert("end", f"{rec.text}\n", ("body",))
            elif rec.kind == "file":
                sender_tag = "self_sender" if rec.outgoing else "peer_sender"
                label = f"Bạn ({rec.sender})" if rec.outgoing else rec.sender
                action_desc = (
                    f"đã gửi tệp trực tiếp: {rec.filename} ({format_size(rec.file_size)})"
                    if rec.outgoing
                    else (
                        f"đã gửi cho bạn: {rec.filename} ({format_size(rec.file_size)}) "
                        f"→ tự lưu tại downloads/{os.path.basename(rec.saved_path)}"
                    )
                )
                self.chat_text.insert("end", f"[{rec.timestamp}] ", ("time",))
                self.chat_text.insert("end", f"{label} ", (sender_tag,))
                self.chat_text.insert("end", f"{action_desc}  ", ("file_meta",))

                if rec.saved_path and os.path.exists(rec.saved_path):
                    open_btn = ttk.Button(
                        self.chat_text,
                        text="📂 Mở tệp",
                        style="Inline.TButton",
                        command=lambda p=rec.saved_path: self._open_file_or_folder(p),
                    )
                    self._widget_refs.append(open_btn)
                    self.chat_text.window_create("end", window=open_btn)

                self.chat_text.insert("end", "\n")

                preview = self._try_load_image_preview(rec.saved_path)
                if preview is not None:
                    self._widget_refs.append(preview)
                    self.chat_text.insert("end", "    ")
                    self.chat_text.image_create("end", image=preview, padx=4, pady=4)
                    self.chat_text.insert("end", "\n")

            self.chat_text.see("end")
        finally:
            self.chat_text.configure(state="disabled")

    def _try_load_image_preview(self, path: str) -> Optional[tk.PhotoImage]:
        if not path or not os.path.isfile(path):
            return None
        ext = os.path.splitext(path)[1].lower()
        if ext not in {".png", ".gif", ".jpg", ".jpeg", ".bmp", ".webp"}:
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
            self._render_record_line(rec)
        else:
            with self.node._lock:
                conv = self.node._conversations.get(active_key)
                if conv is not None:
                    conv.messages.append(rec)
            self._render_record_line(rec)

    def _append_error_current_view(self, text: str) -> None:
        self._append_notice_current_view(f"[Lỗi] {text}", kind_tag="ERROR")

    # ------------------------------------------------------------------
    # Gửi tin nhắn, Gửi File & Xử lý đầy đủ Bộ lệnh `/` (Mục 4 & 5.3)
    # ------------------------------------------------------------------

    def send_current_message(self) -> None:
        raw_text = self._get_input_content()
        stripped = raw_text.strip()
        if not stripped:
            return

        # Mọi đầu vào bắt đầu bằng '/' được xử lý như lệnh điều khiển (không gửi nhầm thành chat)
        if stripped.startswith("/"):
            self._clear_input()
            self.handle_slash_command(stripped)
            return

        active_key = self.node.active_peer_key
        if not active_key:
            self._append_error_current_view(
                "Bạn chưa chọn người nhận. Hãy click chọn một Peer ở cột bên trái hoặc gõ /chat <tên>."
            )
            return

        if measure_chat_bytes(raw_text, sender=self.node.username) > MAX_SIZE:
            self._append_error_current_view(
                f"Tin nhắn vượt quá giới hạn frame {MAX_SIZE:,} byte. Hãy rút gọn nội dung."
            )
            return

        try:
            rec = self.node.send_chat(active_key, raw_text)
            self._clear_input()
            self._render_record_line(rec)
        except ConnectionError:
            # Nếu phiên TCP vừa ngắt nhưng peer vẫn đang được chọn, tự động nối lại và gửi hàng chờ
            conv = self._get_active_conversation()
            if conv is not None:
                self._pending_chat_after_connect.setdefault(active_key, []).append(raw_text)
                self._clear_input()
                self._append_notice_current_view(
                    f"Đang mở lại kết nối TCP tới {conv.name} ({conv.endpoint}) để gửi tin..."
                )
                self.node.connect_to_peer_async(
                    conv.ip, conv.tcp_port, peer_key_hint=active_key, select_on_connect=True
                )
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
                    "Danh sách Peer trống — chưa phát hiện người dùng nào khác trên mạng LAN."
                )
                return
            lines = ["Danh sách Peer hiện tại (UDP Discovery & P2P):"]
            for idx, r in enumerate(rows, start=1):
                st = r.status if (r.discovered or r.connected) else "offline"
                tcp_txt = "đã nối TCP" if r.connected else "chưa nối TCP"
                unread_txt = f", chưa đọc: {r.unread_count}" if r.unread_count else ""
                lines.append(
                    f"  {idx}. {r.name}  |  {r.ip}:{r.tcp_port}  |  {st} ({tcp_txt}{unread_txt})"
                )
            self._append_notice_current_view("\n".join(lines))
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
                self._append_error_current_view(
                    "Cách dùng: /status online  hoặc  /status away"
                )
                return
            self.set_presence_status(target)
            return

        if cmd == "/send":
            active_key = self.node.active_peer_key
            if not active_key:
                self._append_error_current_view(
                    "Hãy chọn một Peer để chat trước khi dùng lệnh /send <đường_dẫn_file>."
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

        # Mục 5.3: Lệnh không hợp lệ phải báo lỗi và gợi ý trợ giúp ngắn
        self._append_error_current_view(
            f"Lệnh '{cmd}' không hợp lệ. Gõ /help để xem trợ giúp "
            "(/list, /chat, /send, /status, /leave, /quit)."
        )

    def show_help_in_chat(self) -> None:
        help_text = (
            "Trợ giúp các lệnh P2P LAN Chat & File Sharing:\n"
            "  • /list                         — Xem danh sách peer (tên, IP, TCP port, trạng thái, tin chưa đọc)\n"
            "  • /chat <tên | STT | ip:port>   — Mở kết nối TCP trực tiếp và chuyển sang hội thoại với peer\n"
            "  • /send <đường_dẫn_file>        — Gửi file trực tiếp cho peer đang chat (tự lưu vào downloads/)\n"
            "  • /status <online|away>         — Đổi trạng thái hiện diện và phát quảng bá qua UDP\n"
            "  • /leave                        — Đóng TCP với peer hiện tại, quay về sảnh chờ\n"
            "  • /quit                         — Phát tín hiệu rời mạng, đóng kết nối và thoát chương trình\n"
            "  • /help                         — Hiện lại bảng hướng dẫn này"
        )
        self._append_notice_current_view(help_text)

    def choose_and_send_file(self) -> None:
        active_key = self.node.active_peer_key
        if not active_key:
            self._append_error_current_view("Hãy chọn một Peer để gửi tệp.")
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
    # Vòng lặp nhận sự kiện từ P2PNode sang luồng Tkinter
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

        if etype == P2P_EVENT_PEER_DISCOVERED:
            self._refresh_peer_sidebar()
            msg = (
                f"[LAN] {d['name']} ({d['ip']}:{d['tcp_port']}) đã online "
                f"[trạng thái: {d['status']}]."
            )
            self._append_overview_system(msg)
            if self.node.active_peer_key == ev.peer_key:
                self._update_banner_and_composer_state(self._get_active_conversation())
            return

        if etype == P2P_EVENT_PEER_LEFT:
            self._refresh_peer_sidebar()
            why = "đã thoát" if d.get("reason") == "bye" else "mất tín hiệu quá 10 giây"
            msg = f"[LAN] {d['name']} ({d['ip']}:{d['tcp_port']}) đã offline ({why})."
            self._append_overview_system(msg)
            if self.node.active_peer_key == ev.peer_key:
                self._append_notice_current_view(msg)
                self._update_banner_and_composer_state(self._get_active_conversation())
            return

        if etype == P2P_EVENT_PEER_STATUS:
            self._refresh_peer_sidebar()
            if self.node.active_peer_key == ev.peer_key:
                self._update_banner_and_composer_state(self._get_active_conversation())
            if d.get("status_changed"):
                msg = f"[Trạng thái] {d['name']} chuyển sang '{d['status']}'."
                self._append_overview_system(msg)
                if self.node.active_peer_key == ev.peer_key:
                    self._append_notice_current_view(msg)
            return

        if etype == P2P_EVENT_CONNECTED:
            if d.get("select"):
                self.node.set_active_peer(ev.peer_key)

            queued = self._pending_chat_after_connect.pop(ev.peer_key, [])
            for text in queued:
                try:
                    self.node.send_chat(ev.peer_key, text)
                except Exception as err:
                    self._append_error_current_view(str(err))

            self._refresh_peer_sidebar()
            if self.node.active_peer_key == ev.peer_key:
                self._render_active_view()
                if not d.get("reused"):
                    self._append_notice_current_view(
                        f"Đã thiết lập kết nối TCP trực tiếp với {d['name']} ({d['ip']}:{d['tcp_port']})."
                    )
            else:
                self._append_overview_system(
                    f"[TCP] {d['name']} ({d['ip']}:{d['tcp_port']}) đã kết nối trực tiếp tới bạn."
                )
            return

        if etype == P2P_EVENT_DISCONNECTED:
            self._pending_chat_after_connect.pop(ev.peer_key, None)
            self._refresh_peer_sidebar()
            if self.node.active_peer_key == ev.peer_key:
                self._update_banner_and_composer_state(self._get_active_conversation())
                self._append_notice_current_view(str(d.get("reason") or "Đã ngắt kết nối TCP."))
            return

        if etype == P2P_EVENT_CHAT:
            self._refresh_peer_sidebar()
            if self.node.active_peer_key == ev.peer_key:
                self._render_record_line(
                    ChatRecord(
                        kind="chat",
                        sender=str(d["sender"]),
                        text=str(d["text"]),
                        timestamp=str(d["timestamp"]),
                        outgoing=False,
                    )
                )
            else:
                self._append_notice_current_view(
                    f"🔔 Tin nhắn mới từ {d['sender']} (chưa đọc: {d['unread_count']}). "
                    f"Chọn '{d['sender']}' bên trái hoặc gõ /chat {d['sender']} để xem.",
                    kind_tag="UNREAD",
                )
            return

        if etype == P2P_EVENT_FILE_PROGRESS:
            direction = d["direction"]
            pct = float(d["percent"])
            done_b = int(d["bytes_done"])
            total_b = int(d["total_bytes"])
            fname = d["filename"]
            pname = d["peer_name"]
            prefix = f"📤 Đang gửi '{fname}' tới {pname}" if direction == "send" else f"📥 Đang nhận '{fname}' từ {pname}"
            self.progress_label_var.set(
                f"{prefix}: {pct:.0f}%  ({format_size(done_b)} / {format_size(total_b)})"
            )
            self.progress_pct_var.set(pct)
            self.progress_frame.grid()
            return

        if etype == P2P_EVENT_FILE_SENT:
            fname = str(d["filename"])
            size = int(d["size"])
            pname = str(d["peer_name"])
            self.progress_label_var.set(
                f"✅ Đã gửi hoàn tất '{fname}' ({format_size(size)}) tới {pname} (100%)"
            )
            self.progress_pct_var.set(100.0)
            self.progress_frame.grid()
            if self.node.active_peer_key == ev.peer_key:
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
            fname = str(d["filename"])
            size = int(d["size"])
            saved_path = str(d["saved_path"])
            sender = str(d["sender"])
            self.progress_label_var.set(
                f"✅ Đã nhận '{fname}' ({format_size(size)}) từ {sender} → downloads/{fname} (100%)"
            )
            self.progress_pct_var.set(100.0)
            self.progress_frame.grid()
            self._refresh_peer_sidebar()

            if self.node.active_peer_key == ev.peer_key:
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
                self._append_notice_current_view(
                    f"🔔 {sender} vừa gửi tệp '{fname}' → đã tự lưu vào downloads/{fname} "
                    f"(chưa đọc: {d['unread_count']}).",
                    kind_tag="UNREAD",
                )
            return

        if etype == P2P_EVENT_ERROR:
            self._append_error_current_view(str(d.get("message", "Đã xảy ra lỗi.")))
            return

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

        # UDP shutdown and thread joins can wait; never perform them on Tk.
        # Non-daemon cleanup finishes releasing sockets/files after the window closes.
        self._shutdown_thread = threading.Thread(
            target=self.node.stop,
            name="p2p-shutdown-worker",
            daemon=False,
        )
        self._shutdown_thread.start()

        try:
            self.chat_text.configure(state="normal")
            self.chat_text.delete("1.0", "end")
        except Exception:
            pass
        self._widget_refs.clear()

        for var_attr in (
            "direct_target_var",
            "endpoint_info_var",
            "peer_count_var",
            "chat_banner_var",
            "progress_label_var",
            "progress_pct_var",
            "byte_counter_var",
            "user_status_text_var",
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
