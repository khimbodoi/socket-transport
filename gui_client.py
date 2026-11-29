"""Giao diện người dùng (GUI Client) phong cách Discord cho Đồ án Socket TCP — Phần của Minh Khang.

Đầy đủ các tính năng nâng cao:
1. Giao diện tối phong cách Discord (Server Rail, Thanh kênh bên trái, Khung chat tối, Thẻ người dùng góc dưới trái).
2. Phòng Public / Private & Phân quyền Admin (duyệt yêu cầu trực tiếp, xem thành viên `///`, Kick, Rời/Xóa phòng).
3. Gửi File / Hình ảnh nhị phân (bytes): Truyền mảnh nhị phân qua socket, xem trước ảnh trực tiếp & nút tải về.
4. Lịch sử SQLite, Hàng đợi gửi nền (D07) & Thu hồi tin nhắn chống ghi đè lịch sử đến muộn (D06).

Chạy chương trình:
    py gui_client.py --name "Minh Khang"
    py gui_client.py --name "Thái Hoà"
"""

import argparse
import ctypes
from dataclasses import dataclass, field
from datetime import datetime
import gc
import io
import json
import os
import queue
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk
from typing import Dict, List, Optional, Set, Tuple

from network_client import (
    EVENT_CONNECTED,
    EVENT_DISCONNECTED,
    EVENT_ERROR,
    EVENT_FILE_SENT,
    EVENT_MESSAGE,
    SocketClient,
)
from protocol import (
    MAX_FILE_SIZE,
    ProtocolError,
    decode_binary_chunk,
    decode_message,
    encode_message,
    is_binary_frame,
    make_message,
    normalize_room_name,
)
from storage import DEFAULT_ROOMS, LOBBY_ROOM
from transport import MAX_SIZE

try:
    from PIL import Image, ImageTk

    HAS_PIL = True
except Exception:
    HAS_PIL = False

POLL_INTERVAL_MS = 40
MAX_PREVIEW_DIM = 320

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
DC_PURPLE = "#C084FC"
DC_CYAN = "#00A8FC"


def now_hhmmss() -> str:
    return datetime.now().strftime("%H:%M:%S")


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def valid_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError("Port phải là số nguyên") from err
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("Port phải nằm trong khoảng 1 đến 65535")
    return port


def measure_chat_bytes(text: str) -> int:
    raw = json.dumps(
        make_message("chat", text=text), ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return len(raw)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TCP Socket Chat & File GUI Client")
    parser.add_argument("--host", "--h", default="127.0.0.1", help="Địa chỉ IPv4 của server")
    parser.add_argument(
        "--port", "--p", type=valid_port, default=65432, help="Port của server (1..65535)"
    )
    parser.add_argument(
        "--name", "--n", default="Minh Khang", help="Tên người dùng hiển thị"
    )
    parser.add_argument(
        "--room",
        "--r",
        default=None,
        help="Phòng muốn vào thẳng (bỏ trống để tự khôi phục phòng gần nhất từ SQLite)",
    )
    return parser.parse_args(argv)


def enable_windows_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def enable_windows_dark_titlebar(window: tk.Misc) -> None:
    """Bật thanh tiêu đề tối chuẩn Windows 10/11 cho đồng bộ Dark Mode kiểu Discord."""
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            hwnd = window.winfo_id()
        value = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 / Win10)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
            )
    except Exception:
        pass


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


def sync_windows_ime_font(widget: tk.Widget) -> None:
    """Đồng bộ font & kích thước cho cửa sổ bộ gõ IME Windows (VIE/CJK) khớp với ô nhập."""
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
        lf.lfCharSet = 1  # DEFAULT_CHARSET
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


@dataclass
class PendingFileDownload:
    file_id: str
    filename: str
    expected_size: int
    total_chunks: int
    sender: str
    room: str
    timestamp: str
    msg_id: Optional[int] = None
    is_history: bool = False
    chunks: Dict[int, bytes] = field(default_factory=dict)


class ChatClientGUI:
    """Cửa sổ giao diện Chat phong cách Discord — Đa phòng, File nhị phân, SQLite & Thu hồi."""

    def __init__(
        self,
        root: tk.Tk,
        initial_host: str = "127.0.0.1",
        initial_port: int = 65432,
        initial_name: str = "Minh Khang",
        initial_room: Optional[str] = None,
    ) -> None:
        self.root = root
        self.root.title("TCP Socket Chat — Đồ án Mạng máy tính")
        self.root.configure(bg=DC_RAIL_BG)
        self.root.resizable(True, True)
        self._is_fullscreen = False
        self._ime_composing = False

        self.client = SocketClient()
        self._session_ready = False
        self.active_username = initial_name

        norm_init = normalize_room_name(initial_room) if initial_room else ""
        self._explicit_connect_room: Optional[str] = norm_init or None
        self.current_room = norm_init or LOBBY_ROOM

        self.rooms: List[str] = list(DEFAULT_ROOMS)
        if self.current_room not in self.rooms:
            self.rooms.append(self.current_room)
        self.room_owners: Dict[str, str] = {}
        self.private_rooms: Set[str] = set()
        self.joined_rooms: Set[str] = set(DEFAULT_ROOMS)

        self._updating_room_listbox = False
        self._incoming_files: Dict[str, PendingFileDownload] = {}
        self._outgoing_files: Dict[str, Tuple[str, bytes]] = {}
        self._rendered_meta: Dict[int, Dict[str, object]] = {}
        # Lưu các msg_id đã nhận sự kiện thu hồi kể cả khi lịch sử đến muộn (D06)
        self._recalled_ids: Set[int] = set()
        self._widget_refs: List[object] = []
        self._msg_widget_refs: Dict[int, List[object]] = {}
        self._poll_after_id: Optional[str] = None

        self._members_dialog: Optional[tk.Toplevel] = None
        self._members_body_frame: Optional[tk.Frame] = None
        self._open_dialog_on_next_members = False

        self.host_var = tk.StringVar(value=initial_host)
        self.port_var = tk.StringVar(value=str(initial_port))
        self.name_var = tk.StringVar(value=initial_name)
        self.new_room_var = tk.StringVar()
        self.new_room_private_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="● Chưa kết nối")
        self.user_badge_name_var = tk.StringVar(value=initial_name)
        self.room_banner_var = tk.StringVar()
        self.byte_counter_var = tk.StringVar()

        self._setup_styles()
        self._build_layout()
        self._populate_room_listbox()
        self._bind_events()
        self._refresh_ui_state()
        self._update_byte_counter()
        self._apply_dpi_safe_geometry()
        enable_windows_dark_titlebar(self.root)

        self.append_system_log(
            "Sẵn sàng. Bấm 'Kết nối' để đồng bộ kênh. Gõ '///' hoặc bấm '👥 Thành viên' để kiểm tra thành viên nhóm."
        )
        self._poll_after_id = self.root.after(POLL_INTERVAL_MS, self._poll_network_events)

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        # Dùng theme 'clam' để hỗ trợ tùy biến màu tối (Dark Mode) đầy đủ trên Windows
        if "clam" in style.theme_names():
            style.theme_use("clam")

        style.configure("Field.TLabel", background=DC_USERBAR_BG, foreground=DC_TEXT_MUTED, font=("Segoe UI", 10, "bold"))
        style.configure("SidebarLabel.TLabel", background=DC_SIDEBAR_BG, foreground=DC_TEXT_MUTED, font=("Segoe UI", 10, "bold"))
        style.configure("SidebarCardLabel.TLabel", background=DC_USERBAR_BG, foreground=DC_TEXT_MUTED, font=("Segoe UI", 9, "bold"))
        style.configure("Hint.TLabel", background=DC_CHAT_BG, foreground=DC_TEXT_FAINT, font=("Segoe UI", 10))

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
            "SidebarCheck.TCheckbutton",
            background=DC_USERBAR_BG,
            foreground=DC_TEXT_BODY,
            indicatorcolor=DC_RAIL_BG,
            font=("Segoe UI", 10),
        )
        style.map(
            "SidebarCheck.TCheckbutton",
            background=[("active", DC_USERBAR_BG)],
            foreground=[("active", DC_TEXT_BRIGHT)],
            indicatorcolor=[("selected", DC_BLURPLE)],
        )

        # Nút chính màu Blurple thương hiệu Discord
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

        # Nút phụ màu xám tối Discord
        style.configure(
            "Secondary.TButton",
            background="#4E5058",
            foreground=DC_TEXT_BRIGHT,
            bordercolor="#4E5058",
            lightcolor="#4E5058",
            darkcolor="#4E5058",
            focusthickness=0,
            font=("Segoe UI", 10, "bold"),
            padding=(12, 6),
        )
        style.map(
            "Secondary.TButton",
            background=[("disabled", "#404249"), ("pressed", "#3F4147"), ("active", "#6D6F78")],
            foreground=[("disabled", "#80848E")],
            bordercolor=[("disabled", "#4E5058"), ("active", "#6D6F78")],
        )

        # Nút nguy hiểm màu đỏ Discord (Ngắt kết nối / Xóa phòng)
        style.configure(
            "Danger.TButton",
            background=DC_RED_BTN,
            foreground="#FFFFFF",
            bordercolor=DC_RED_BTN,
            lightcolor=DC_RED_BTN,
            darkcolor=DC_RED_BTN,
            focusthickness=0,
            font=("Segoe UI", 10, "bold"),
            padding=(12, 6),
        )
        style.map(
            "Danger.TButton",
            background=[("disabled", "#5C2A2D"), ("pressed", "#8E2225"), ("active", DC_RED_HOVER)],
            foreground=[("disabled", "#949BA4")],
            bordercolor=[("disabled", "#5C2A2D"), ("active", DC_RED_HOVER)],
        )

        # Nút nội tuyến (Duyệt / Từ chối / Lưu / Thu hồi)
        style.configure(
            "Approve.TButton",
            background=DC_GREEN_BTN,
            foreground="#FFFFFF",
            bordercolor=DC_GREEN_BTN,
            focusthickness=0,
            font=("Segoe UI", 10, "bold"),
            padding=(9, 3),
        )
        style.map(
            "Approve.TButton",
            background=[("disabled", "#2B4635"), ("active", DC_GREEN_HOVER)],
            foreground=[("disabled", "#80848E")],
        )

        style.configure(
            "Reject.TButton",
            background=DC_RED_BTN,
            foreground="#FFFFFF",
            bordercolor=DC_RED_BTN,
            focusthickness=0,
            font=("Segoe UI", 10, "bold"),
            padding=(9, 3),
        )
        style.map(
            "Reject.TButton",
            background=[("disabled", "#5C2A2D"), ("active", DC_RED_HOVER)],
            foreground=[("disabled", "#80848E")],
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
            background=[("disabled", "#313338"), ("active", "#5865F2")],
            foreground=[("active", "#FFFFFF")],
        )

        style.configure(
            "Discord.Vertical.TScrollbar",
            troughcolor=DC_SIDEBAR_BG,
            background="#1A1B1E",
            bordercolor=DC_SIDEBAR_BG,
            arrowcolor=DC_TEXT_MUTED,
            gripcount=0,
        )
        style.map(
            "Discord.Vertical.TScrollbar",
            background=[("active", "#4E5058")],
        )

    def _draw_server_rail_icon(self) -> None:
        c = self._rail_canvas
        c.delete("all")
        # Thanh trắng bên trái biểu thị server đang active (đặc trưng Discord)
        c.create_rectangle(0, 14, 5, 50, fill="#FFFFFF", outline="")
        # Biểu tượng server bo góc lớn, cân đối giữa thanh rail 76px
        c.create_oval(14, 8, 62, 56, fill=DC_BLURPLE, outline="")
        c.create_rectangle(24, 8, 52, 56, fill=DC_BLURPLE, outline="")
        c.create_rectangle(14, 18, 62, 46, fill=DC_BLURPLE, outline="")
        c.create_text(38, 32, text="ST", fill="#FFFFFF", font=("Segoe UI", 14, "bold"))

    def _draw_user_avatar(self, dot_color: str) -> None:
        c = self._avatar_canvas
        c.delete("all")
        letter = (self.active_username.strip()[:1] or "U").upper()
        c.create_oval(2, 2, 44, 44, fill=DC_BLURPLE, outline="")
        c.create_text(23, 23, text=letter, fill="#FFFFFF", font=("Segoe UI", 14, "bold"))
        # Chấm trạng thái online/connecting/offline góc dưới phải avatar
        c.create_oval(30, 30, 46, 46, fill=DC_USERBAR_BG, outline="")
        c.create_oval(33, 33, 43, 43, fill=dot_color, outline="")

    def _build_layout(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        # 1. Thanh kết nối trên cùng (Discord Dark Header Bar)
        top_bar = tk.Frame(self.root, bg=DC_USERBAR_BG, padx=14, pady=10)
        top_bar.grid(row=0, column=0, sticky="ew")
        top_bar.columnconfigure(5, weight=1)

        ttk.Label(top_bar, text="IP:", style="Field.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 6)
        )
        self.host_entry = ttk.Entry(
            top_bar, textvariable=self.host_var, width=13, style="Dark.TEntry", font=("Segoe UI", 11)
        )
        self.host_entry.grid(row=0, column=1, sticky="w", padx=(0, 12))

        ttk.Label(top_bar, text="PORT:", style="Field.TLabel").grid(
            row=0, column=2, sticky="w", padx=(0, 6)
        )
        self.port_entry = ttk.Entry(
            top_bar, textvariable=self.port_var, width=7, style="Dark.TEntry", font=("Segoe UI", 11)
        )
        self.port_entry.grid(row=0, column=3, sticky="w", padx=(0, 12))

        ttk.Label(top_bar, text="TÊN:", style="Field.TLabel").grid(
            row=0, column=4, sticky="w", padx=(0, 6)
        )
        self.name_entry = ttk.Entry(
            top_bar, textvariable=self.name_var, width=15, style="Dark.TEntry", font=("Segoe UI", 11)
        )
        self.name_entry.grid(row=0, column=5, sticky="ew", padx=(0, 12))

        self.connect_btn = ttk.Button(
            top_bar,
            text="Kết nối",
            style="Action.TButton",
            command=self.toggle_connection,
        )
        self.connect_btn.grid(row=0, column=6, sticky="e", padx=(0, 8))

        self.clear_btn = ttk.Button(
            top_bar,
            text="Xóa màn hình",
            style="Secondary.TButton",
            command=self.clear_chat_history,
        )
        self.clear_btn.grid(row=0, column=7, sticky="e", padx=(0, 8))

        self.fullscreen_btn = ttk.Button(
            top_bar,
            text="⛶ Toàn màn hình",
            style="Secondary.TButton",
            command=self.toggle_fullscreen,
        )
        self.fullscreen_btn.grid(row=0, column=8, sticky="e")

        # Đường ngăn mảnh phía dưới thanh trên
        tk.Frame(self.root, bg=DC_DIVIDER, height=1).grid(row=0, column=0, sticky="sew")

        # 2. Thân chính kiểu Discord 3 cột: Rail Server | Sidebar Kênh | Khung Chat
        workspace = tk.Frame(self.root, bg=DC_RAIL_BG)
        workspace.grid(row=1, column=0, sticky="nsew")
        workspace.columnconfigure(2, weight=1)
        workspace.rowconfigure(0, weight=1)

        # 2A. Cột 0: Server Rail ngoài cùng bên trái (#1E1F22)
        rail = tk.Frame(workspace, bg=DC_RAIL_BG, width=76)
        rail.grid(row=0, column=0, sticky="ns")
        rail.grid_propagate(False)

        self._rail_canvas = tk.Canvas(
            rail, width=74, height=64, bg=DC_RAIL_BG, highlightthickness=0
        )
        self._rail_canvas.pack(pady=(12, 6))
        self._draw_server_rail_icon()

        tk.Frame(rail, bg="#35363C", height=2, width=40).pack(pady=8)

        tk.Label(
            rail,
            text="TCP\nLAN",
            bg=DC_RAIL_BG,
            fg=DC_TEXT_FAINT,
            font=("Consolas", 10, "bold"),
            justify="center",
        ).pack(pady=4)

        # 2B. Cột 1: Sidebar Kênh & Thẻ Người dùng góc dưới (#2B2D31)
        sidebar = tk.Frame(workspace, bg=DC_SIDEBAR_BG)
        sidebar.grid(row=0, column=1, sticky="ns")
        sidebar.rowconfigure(2, weight=1)

        srv_hdr = tk.Frame(sidebar, bg=DC_SIDEBAR_BG, padx=14, pady=12)
        srv_hdr.grid(row=0, column=0, sticky="ew")
        tk.Label(
            srv_hdr,
            text="Socket Chat Server",
            bg=DC_SIDEBAR_BG,
            fg=DC_TEXT_BRIGHT,
            font=("Segoe UI", 12, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Frame(sidebar, bg=DC_DIVIDER, height=1).grid(row=0, column=0, sticky="sew")

        ttk.Label(sidebar, text="KÊNH VĂN BẢN", style="SidebarLabel.TLabel").grid(
            row=1, column=0, sticky="w", padx=14, pady=(12, 6)
        )

        self.room_listbox = tk.Listbox(
            sidebar,
            width=22,
            exportselection=False,
            activestyle="none",
            bg=DC_SIDEBAR_BG,
            fg=DC_TEXT_MUTED,
            selectbackground=DC_HOVER_BG,
            selectforeground=DC_TEXT_BRIGHT,
            font=("Segoe UI", 12),
            relief="flat",
            bd=0,
            highlightthickness=0,
        )
        self.room_listbox.grid(row=2, column=0, sticky="nsew", padx=10, pady=(0, 10))

        # Hộp tạo / tham gia phòng mới
        create_box = tk.Frame(sidebar, bg=DC_USERBAR_BG, padx=12, pady=10)
        create_box.grid(row=3, column=0, sticky="ew", padx=10, pady=(0, 10))

        ttk.Label(create_box, text="TẠO / THAM GIA KÊNH", style="SidebarCardLabel.TLabel").pack(
            anchor="w", pady=(0, 6)
        )
        self.new_room_entry = ttk.Entry(
            create_box,
            textvariable=self.new_room_var,
            width=20,
            style="Dark.TEntry",
            font=("Segoe UI", 11),
        )
        self.new_room_entry.pack(fill="x", pady=(0, 7))

        self.private_check = ttk.Checkbutton(
            create_box,
            text="🔒 Phòng riêng tư (Private)",
            variable=self.new_room_private_var,
            style="SidebarCheck.TCheckbutton",
        )
        self.private_check.pack(anchor="w", pady=(0, 8))

        self.join_room_btn = ttk.Button(
            create_box,
            text="+ Tạo / Tham gia",
            style="Secondary.TButton",
            command=self.create_or_join_room,
        )
        self.join_room_btn.pack(fill="x")

        # Thanh User Profile góc dưới bên trái (đặc trưng Discord)
        user_bar = tk.Frame(sidebar, bg=DC_USERBAR_BG, padx=12, pady=10)
        user_bar.grid(row=4, column=0, sticky="ew")
        user_bar.columnconfigure(1, weight=1)

        self._avatar_canvas = tk.Canvas(
            user_bar, width=48, height=48, bg=DC_USERBAR_BG, highlightthickness=0
        )
        self._avatar_canvas.grid(row=0, column=0, rowspan=2, padx=(0, 10))
        self._draw_user_avatar(DC_TEXT_FAINT)

        tk.Label(
            user_bar,
            textvariable=self.user_badge_name_var,
            bg=DC_USERBAR_BG,
            fg=DC_TEXT_BRIGHT,
            font=("Segoe UI", 11, "bold"),
            anchor="w",
        ).grid(row=0, column=1, sticky="ew")

        self.status_label = tk.Label(
            user_bar,
            textvariable=self.status_var,
            bg=DC_USERBAR_BG,
            fg=DC_TEXT_MUTED,
            font=("Segoe UI", 10),
            anchor="w",
        )
        self.status_label.grid(row=1, column=1, sticky="ew")

        # 2C. Cột 2: Khu vực Chat chính (#313338)
        chat_area = tk.Frame(workspace, bg=DC_CHAT_BG)
        chat_area.grid(row=0, column=2, sticky="nsew")
        chat_area.columnconfigure(0, weight=1)
        chat_area.rowconfigure(1, weight=1)

        # Thanh tiêu đề kênh trên khung chat
        self.banner = tk.Frame(chat_area, bg=DC_CHAT_BG, padx=18, pady=10)
        self.banner.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.banner.columnconfigure(0, weight=1)

        self.banner_label = tk.Label(
            self.banner,
            textvariable=self.room_banner_var,
            bg=DC_CHAT_BG,
            fg=DC_TEXT_BRIGHT,
            font=("Segoe UI", 12, "bold"),
            anchor="w",
        )
        self.banner_label.grid(row=0, column=0, sticky="ew")

        self.members_btn = ttk.Button(
            self.banner,
            text="👥 Thành viên",
            style="Secondary.TButton",
            command=self.open_members_dialog,
        )
        self.members_btn.grid(row=0, column=1, sticky="e", padx=(10, 0))

        self.room_action_btn = ttk.Button(
            self.banner,
            text="🚪 Rời phòng",
            style="Secondary.TButton",
            command=self.leave_current_room,
        )
        self.room_action_btn.grid(row=0, column=2, sticky="e", padx=(8, 0))

        tk.Frame(chat_area, bg=DC_DIVIDER, height=1).grid(
            row=0, column=0, columnspan=2, sticky="sew"
        )

        # Nội dung tin nhắn (chữ to rõ, tự co giãn theo chiều rộng cửa sổ kể cả toàn màn hình)
        self.chat_text = tk.Text(
            chat_area,
            width=48,
            wrap="word",
            state="disabled",
            bg=DC_CHAT_BG,
            fg=DC_TEXT_BODY,
            insertbackground=DC_TEXT_BRIGHT,
            selectbackground=DC_BLURPLE,
            selectforeground="#FFFFFF",
            font=("Segoe UI", 12),
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=20,
            pady=14,
            spacing1=5,
            spacing3=10,
            cursor="arrow",
        )
        self.chat_text.grid(row=1, column=0, sticky="nsew")

        scrollbar = ttk.Scrollbar(
            chat_area,
            orient="vertical",
            command=self.chat_text.yview,
            style="Discord.Vertical.TScrollbar",
        )
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.chat_text.configure(yscrollcommand=scrollbar.set)

        self.chat_text.tag_configure("time", foreground=DC_TEXT_FAINT, font=("Consolas", 11))
        self.chat_text.tag_configure("history_badge", foreground=DC_PURPLE, font=("Consolas", 11, "bold"))
        self.chat_text.tag_configure("self_sender", foreground="#79B8FF", font=("Segoe UI", 12, "bold"))
        self.chat_text.tag_configure("peer_sender", foreground="#3DD68C", font=("Segoe UI", 12, "bold"))
        self.chat_text.tag_configure("body", foreground=DC_TEXT_BODY, font=("Segoe UI", 12))
        self.chat_text.tag_configure("recalled", foreground=DC_TEXT_FAINT, font=("Segoe UI", 12, "italic"))
        self.chat_text.tag_configure("file_meta", foreground=DC_CYAN, font=("Segoe UI", 11, "bold"))
        self.chat_text.tag_configure("request_notice", foreground=DC_GOLD, font=("Segoe UI", 11, "bold"))
        self.chat_text.tag_configure("system", foreground=DC_TEXT_MUTED, font=("Segoe UI", 11, "italic"))
        self.chat_text.tag_configure("error", foreground=DC_RED_TEXT, font=("Segoe UI", 11, "bold"))

        # 3. Khung soạn tin nhắn kiểu Discord Pill phía dưới vùng chat (1 dòng, tự giãn khi gõ nhiều dòng)
        bottom_wrap = tk.Frame(chat_area, bg=DC_CHAT_BG, padx=18, pady=12)
        bottom_wrap.grid(row=2, column=0, columnspan=2, sticky="ew")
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
            text="📎 File / Ảnh",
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
            text=f"Nhắn tin tới #{self.current_room}...",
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
            text="Enter: Gửi  •  Shift+Enter: Xuống dòng  •  /// xem thành viên  •  F11: Toàn màn hình  •  /quit: Thoát",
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

    def toggle_fullscreen(self, _event=None) -> None:
        """Bật / tắt chế độ toàn màn hình (F11 hoặc nút ⛶ Toàn màn hình)."""
        self._is_fullscreen = not self._is_fullscreen
        self.root.attributes("-fullscreen", self._is_fullscreen)
        if self._is_fullscreen:
            self.fullscreen_btn.configure(text="🗗 Thoát toàn màn hình")
        else:
            self.fullscreen_btn.configure(text="⛶ Toàn màn hình")

    def exit_fullscreen(self, _event=None) -> None:
        if self._is_fullscreen:
            self.toggle_fullscreen()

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
        self.room_listbox.bind("<<ListboxSelect>>", self._on_room_selected)
        self.new_room_entry.bind("<Return>", lambda _e: self.create_or_join_room())
        self.new_room_entry.bind("<FocusIn>", lambda _e: sync_windows_ime_font(self.new_room_entry), add=True)
        self.host_entry.bind("<Return>", lambda _e: self.toggle_connection())
        self.port_entry.bind("<Return>", lambda _e: self.toggle_connection())
        self.name_entry.bind("<Return>", lambda _e: self.toggle_connection())
        self.name_entry.bind("<FocusIn>", lambda _e: sync_windows_ime_font(self.name_entry), add=True)

    def _update_room_banner_and_action_btn(self) -> None:
        room = self.current_room
        owner = self.room_owners.get(room, "")
        is_priv = room in self.private_rooms
        priv_badge = "🔒 Riêng tư" if is_priv else "🌐 Công khai"
        ready = self.client.is_connected and self._session_ready

        if hasattr(self, "_input_placeholder"):
            self._input_placeholder.configure(text=f"Nhắn tin tới #{room}...")

        self.members_btn.configure(state="normal" if ready else "disabled")

        if room == LOBBY_ROOM:
            self.room_banner_var.set("# chung  —  Sảnh chung mặc định")
            self.room_action_btn.grid_remove()
            return

        if owner and owner == self.active_username:
            self.room_banner_var.set(f"👑 # {room}  [{priv_badge}]  •  Admin phòng")
            self.room_action_btn.configure(
                text="🗑️ Xóa phòng",
                style="Danger.TButton",
                command=self.delete_current_room,
                state="normal" if ready else "disabled",
            )
            self.room_action_btn.grid()
        else:
            owner_desc = f"Admin: {owner}" if owner else "Kênh hệ thống"
            self.room_banner_var.set(f"# {room}  [{priv_badge}]  •  {owner_desc}")
            self.room_action_btn.configure(
                text="🚪 Rời phòng",
                style="Secondary.TButton",
                command=self.leave_current_room,
                state="normal" if ready else "disabled",
            )
            self.room_action_btn.grid()

    def _populate_room_listbox(self) -> None:
        self._updating_room_listbox = True
        try:
            self.room_listbox.delete(0, "end")
            selected_idx = 0
            for idx, r in enumerate(self.rooms):
                owner = self.room_owners.get(r, "")
                is_priv = r in self.private_rooms
                is_joined = r in self.joined_rooms or owner == self.active_username

                prefix_parts = []
                if owner and owner == self.active_username:
                    prefix_parts.append("👑")
                if is_priv:
                    prefix_parts.append("🔓" if is_joined else "🔒")

                prefix = (" ".join(prefix_parts) + " ") if prefix_parts else ""
                self.room_listbox.insert("end", f"  {prefix}# {r}")
                if r == self.current_room:
                    selected_idx = idx
            if self.rooms:
                self.room_listbox.selection_clear(0, "end")
                self.room_listbox.selection_set(selected_idx)
                self.room_listbox.see(selected_idx)
            self._update_room_banner_and_action_btn()
        finally:
            self._updating_room_listbox = False

    def _on_room_selected(self, _event: tk.Event) -> None:
        if self._updating_room_listbox:
            return
        sel = self.room_listbox.curselection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.rooms):
            chosen = self.rooms[idx]
            if chosen != self.current_room:
                self._request_switch_room(chosen, is_private=False)

    def create_or_join_room(self) -> None:
        raw_room = self.new_room_var.get()
        norm = normalize_room_name(raw_room)
        if not norm:
            self.append_error_log("Vui lòng nhập tên phòng hợp lệ (ví dụ: nhom-5, hop-kin).")
            self.new_room_entry.focus_set()
            return
        want_private = bool(self.new_room_private_var.get())
        self.new_room_var.set("")
        self.new_room_private_var.set(False)
        self._request_switch_room(norm, is_private=want_private)

    def _request_switch_room(self, target_room: str, is_private: bool = False) -> None:
        if not self.client.is_connected:
            if is_private:
                self.append_error_log("Hãy kết nối tới server trước khi tạo phòng Private.")
                return
            if target_room not in self.rooms:
                self.rooms.append(target_room)
            self.current_room = target_room
            self._explicit_connect_room = target_room
            self._populate_room_listbox()
            self.append_system_log(
                f"Đã chọn trước phòng #{target_room}. Bấm 'Kết nối' để vào/tạo phòng."
            )
            return

        if not self._session_ready:
            self.append_error_log("Đang chờ server xác nhận phiên.")
            return

        self._populate_room_listbox()
        try:
            pkt = encode_message(
                make_message("join_room", room=target_room, is_private=is_private)
            )
            self.client.send_payload_async(pkt)
        except Exception as err:
            self.append_error_log(f"Không thể gửi yêu cầu vào phòng #{target_room}: {err}")

    def request_members_check(self, open_dialog: bool = False) -> None:
        if not self.client.is_connected or not self._session_ready:
            self.append_error_log("Phiên chưa sẵn sàng. Hãy chờ server xác nhận.")
            return
        try:
            pkt = encode_message(make_message("get_members", room=self.current_room))
            self.client.send_payload_async(pkt)
            self._open_dialog_on_next_members = open_dialog
        except Exception as err:
            self.append_error_log(f"Không thể lấy danh sách thành viên: {err}")

    def open_members_dialog(self) -> None:
        self.request_members_check(open_dialog=True)

    def send_approve_decision(
        self,
        room: str,
        target_user: str,
        approve: bool,
        btn_pair: Optional[Tuple[ttk.Button, ttk.Button]] = None,
    ) -> None:
        if not self.client.is_connected or not self._session_ready:
            self.append_error_log("Phiên chưa sẵn sàng. Hãy chờ server xác nhận.")
            return

        try:
            pkt = encode_message(
                make_message(
                    "approve_join",
                    room=room,
                    target=target_user,
                    approve=approve,
                )
            )
            self.client.send_payload_async(pkt)

            if btn_pair is not None:
                for b in btn_pair:
                    try:
                        b.configure(state="disabled")
                    except Exception:
                        pass

        except Exception as err:
            self.append_error_log(f"Không thể gửi phản hồi duyệt: {err}")

    def send_kick_member(self, room: str, target_user: str) -> None:
        if not self.client.is_connected or not self._session_ready:
            self.append_error_log("Phiên chưa sẵn sàng. Hãy chờ server xác nhận.")
            return
        try:
            pkt = encode_message(
                make_message("kick_member", room=room, target=target_user)
            )
            self.client.send_payload_async(pkt)
        except Exception as err:
            self.append_error_log(f"Không thể kick thành viên: {err}")

    def leave_current_room(self) -> None:
        if not self.client.is_connected or not self._session_ready:
            self.append_error_log("Phiên chưa sẵn sàng. Hãy chờ server xác nhận.")
            return
        if self.current_room == LOBBY_ROOM:
            return
        try:
            pkt = encode_message(make_message("leave_room", room=self.current_room))
            self.client.send_payload_async(pkt)
        except Exception as err:
            self.append_error_log(f"Không thể rời phòng: {err}")

    def delete_current_room(self, confirm: bool = True) -> None:
        if not self.client.is_connected or not self._session_ready:
            self.append_error_log("Phiên chưa sẵn sàng. Hãy chờ server xác nhận.")
            return
        room = self.current_room
        if room == LOBBY_ROOM:
            return
        if confirm:
            ok = messagebox.askyesno(
                "Xác nhận xóa phòng",
                f"Bạn là Admin của phòng #{room}.\n\n"
                f"Xóa phòng sẽ xóa vĩnh viễn toàn bộ lịch sử tin nhắn/ảnh của #{room} "
                f"và đưa tất cả thành viên về sảnh #chung.\n\n"
                f"Bạn có chắc chắn muốn xóa phòng #{room}?",
                parent=self.root,
            )
            if not ok:
                return
        try:
            pkt = encode_message(make_message("delete_room", room=room))
            self.client.send_payload_async(pkt)
        except Exception as err:
            self.append_error_log(f"Không thể xóa phòng: {err}")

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
        if state & 0x4:  # Giữ Ctrl (Ctrl+A / Ctrl+C / Ctrl+V...)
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
        byte_len = measure_chat_bytes(content)
        self.byte_counter_var.set(f"{byte_len:,} / {MAX_SIZE:,} byte")
        if byte_len > MAX_SIZE:
            self.byte_counter_label.configure(fg=DC_RED_TEXT, font=("Consolas", 10, "bold"))
        else:
            self.byte_counter_label.configure(fg=DC_TEXT_FAINT, font=("Consolas", 10))
        self._auto_resize_input()
        self._update_input_placeholder()

    def _refresh_ui_state(self, endpoint: str = "") -> None:
        self.user_badge_name_var.set(self.active_username)

        if self.client.is_connecting:
            self.connect_btn.configure(text="Đang nối...", style="Secondary.TButton", state="disabled")
            self.send_btn.configure(state="disabled")
            self.attach_btn.configure(state="disabled")
            self.host_entry.configure(state="disabled")
            self.port_entry.configure(state="disabled")
            self.name_entry.configure(state="disabled")
            self.status_var.set("● Đang kết nối...")
            self.status_label.configure(fg=DC_GOLD)
            self._draw_user_avatar(DC_GOLD)
        elif self.client.is_connected:
            self.connect_btn.configure(text="Ngắt kết nối", style="Danger.TButton", state="normal")
            action_state = "normal" if self._session_ready else "disabled"
            self.send_btn.configure(state=action_state)
            self.attach_btn.configure(state=action_state)
            self.host_entry.configure(state="disabled")
            self.port_entry.configure(state="disabled")
            self.name_entry.configure(state="disabled")
            if self._session_ready:
                target = f" ({endpoint})" if endpoint else ""
                self.status_var.set(f"Trực tuyến{target} • #{self.current_room}")
                self.status_label.configure(fg=DC_GREEN)
                self._draw_user_avatar(DC_GREEN)
            else:
                self.status_var.set("Đang xác nhận phiên…")
                self.status_label.configure(fg=DC_GOLD)
                self._draw_user_avatar(DC_GOLD)
        else:
            self.connect_btn.configure(text="Kết nối", style="Action.TButton", state="normal")
            self.send_btn.configure(state="disabled")
            self.attach_btn.configure(state="disabled")
            self.host_entry.configure(state="normal")
            self.port_entry.configure(state="normal")
            self.name_entry.configure(state="normal")
            self.status_var.set("Ngoại tuyến")
            self.status_label.configure(fg=DC_TEXT_FAINT)
            self._draw_user_avatar(DC_TEXT_FAINT)

        self._update_room_banner_and_action_btn()

    def _graceful_disconnect(self) -> None:
        self._session_ready = False
        self._incoming_files.clear()
        self._outgoing_files.clear()
        self._recalled_ids.clear()
        self._explicit_connect_room = None

        self.client.disconnect()
        self._refresh_ui_state()

    def toggle_connection(self) -> None:
        if self.client.is_connected or self.client.is_connecting:
            self._graceful_disconnect()
            return

        host = self.host_var.get().strip()
        port_raw = self.port_var.get().strip()
        username = self.name_var.get().strip()

        if not host:
            self.append_error_log("Vui lòng nhập địa chỉ IP của server.")
            self.host_entry.focus_set()
            return

        try:
            port = valid_port(port_raw)
        except argparse.ArgumentTypeError as err:
            self.append_error_log(str(err))
            self.port_entry.focus_set()
            return

        if not username:
            self.append_error_log("Tên hiển thị không được để trống.")
            self.name_entry.focus_set()
            return

        self.active_username = username
        self._recalled_ids.clear()
        self.clear_chat_history()
        self._session_ready = False
        if self.client.connect_async(host, port, timeout=5.0):
            self.append_system_log(f"Đang kết nối tới {host}:{port}...")
            self._refresh_ui_state()

    def choose_and_send_file(self) -> None:
        if not self.client.is_connected or not self._session_ready:
            self.append_error_log("Phiên chưa sẵn sàng. Hãy chờ server xác nhận.")
            return

        connection_id = self.client._connection_id
        filepath = filedialog.askopenfilename(
            parent=self.root,
            title="Chọn hình ảnh hoặc tệp cần gửi qua Socket",
            filetypes=[
                ("Tất cả tệp & hình ảnh", "*.*"),
                ("Hình ảnh (PNG, GIF, JPG)", "*.png *.gif *.jpg *.jpeg *.bmp *.webp"),
                ("Tài liệu & Mã nguồn", "*.pdf *.txt *.md *.py *.zip *.docx"),
            ],
        )
        if not filepath:
            return

        try:
            file_size = os.path.getsize(filepath)
            if file_size > MAX_FILE_SIZE:
                self.append_error_log(
                    f"Tệp quá lớn ({format_size(file_size)}). Giới hạn tối đa là {format_size(MAX_FILE_SIZE)}."
                )
                return
            with open(filepath, "rb") as f:
                raw_bytes = f.read()
        except OSError as err:
            self.append_error_log(f"Không thể đọc tệp: {err}")
            return

        if (
            not self.client.is_connected
            or not self._session_ready
            or connection_id != self.client._connection_id
        ):
            self.append_error_log("Phiên đã thay đổi trong lúc chọn file. Hãy chọn gửi lại.")
            return

        filename = os.path.basename(filepath)
        try:
            file_id = self.client.send_file_async(filename, raw_bytes)
            self._outgoing_files[file_id] = (filename, raw_bytes)
            self.append_system_log(
                f"Đang truyền nhị phân '{filename}' ({format_size(len(raw_bytes))}) vào phòng #{self.current_room}..."
            )
        except Exception as err:
            self.append_error_log(str(err))

    def request_recall(self, msg_id: int) -> None:
        if not self.client.is_connected or not self._session_ready:
            self.append_error_log("Phiên chưa sẵn sàng. Hãy chờ server xác nhận.")
            return
        try:
            pkt = encode_message(make_message("recall", msg_id=msg_id))
            self.client.send_payload_async(pkt)
        except Exception as err:
            self.append_error_log(f"Không thể gửi yêu cầu thu hồi: {err}")

    def send_current_message(self) -> None:
        content = self._get_input_content()
        stripped = content.strip()

        if stripped == "/quit":
            self._clear_input()
            if self.client.is_connected or self.client.is_connecting:
                self._graceful_disconnect()
            else:
                self.append_system_log("Hiện chưa có kết nối nào đang mở.")
            return

        if self.client.is_connected and not self._session_ready:
            self.append_error_log("Đang chờ server xác nhận phiên.")
            return

        if stripped in {"///", "/members"}:
            self._clear_input()
            self.request_members_check(open_dialog=False)
            return

        if stripped.startswith("/kick "):
            target_user = stripped[6:].strip()
            self._clear_input()
            if target_user:
                self.send_kick_member(self.current_room, target_user)
            return

        if stripped == "/leave":
            self._clear_input()
            self.leave_current_room()
            return

        if stripped == "/delete":
            self._clear_input()
            self.delete_current_room(confirm=True)
            return

        if stripped.startswith("/join "):
            target = normalize_room_name(stripped[6:])
            self._clear_input()
            if target:
                self._request_switch_room(target, is_private=False)
            return

        if not self.client.is_connected:
            self.append_error_log("Chưa kết nối tới server. Hãy bấm 'Kết nối' trước.")
            return

        if not stripped:
            return

        try:
            payload = encode_message(make_message("chat", text=content))
        except ProtocolError as err:
            self.append_error_log(str(err))
            return

        try:
            queued_ok = self.client.send_payload_async(payload)
        except (ValueError, ConnectionError) as err:
            self.append_error_log(str(err))
            self._refresh_ui_state()
            return

        if queued_ok:
            self._clear_input()
            self.input_text.focus_set()

    def _poll_network_events(self) -> None:
        try:
            while True:
                event = self.client.events.get_nowait()
                self._handle_network_event(event.type, event.data)
        except queue.Empty:
            pass
        finally:
            if self.root.winfo_exists():
                self._poll_after_id = self.root.after(
                    POLL_INTERVAL_MS, self._poll_network_events
                )

    def _handle_network_event(self, event_type: str, data: object) -> None:
        if event_type == EVENT_CONNECTED:
            self._session_ready = False
            self._recalled_ids.clear()
            endpoint = str(data or "")
            self._refresh_ui_state(endpoint=endpoint)
            try:
                if self._explicit_connect_room:
                    hello_pkt = make_message(
                        "hello",
                        username=self.active_username,
                        room=self._explicit_connect_room,
                    )
                    self._explicit_connect_room = None
                else:
                    hello_pkt = make_message("hello", username=self.active_username)
                self.client.send_payload_async(encode_message(hello_pkt))
            except Exception as err:
                self.append_error_log(f"Không thể gửi gói hello: {err}")
                self._graceful_disconnect()
            self.input_text.focus_set()

        elif event_type == EVENT_FILE_SENT:
            return

        elif event_type == EVENT_MESSAGE:
            raw_bytes = bytes(data) if isinstance(data, (bytes, bytearray)) else b""
            if is_binary_frame(raw_bytes):
                self._handle_incoming_binary_chunk(raw_bytes)
                return

            try:
                msg = decode_message(raw_bytes)
            except ProtocolError as err:
                self.append_error_log(f"Gói tin nhận về sai chuẩn protocol.py: {err}")
                return

            self._handle_decoded_json_message(msg)

        elif event_type == EVENT_DISCONNECTED:
            self._session_ready = False
            self._incoming_files.clear()
            self._outgoing_files.clear()
            self._recalled_ids.clear()
            self.root.title("TCP Socket Chat — Đồ án Mạng máy tính")
            self._refresh_ui_state()
            self.append_system_log(str(data or "Đã ngắt kết nối."))

        elif event_type == EVENT_ERROR:
            if not self.client.is_connected:
                self._session_ready = False
                self._recalled_ids.clear()
            self._incoming_files.clear()
            self._outgoing_files.clear()
            self.root.title("TCP Socket Chat — Đồ án Mạng máy tính")
            self._refresh_ui_state()
            self.append_error_log(str(data or "Lỗi kết nối."))

    def _handle_incoming_binary_chunk(self, raw_bytes: bytes) -> None:
        try:
            file_id, chunk_idx, chunk_data = decode_binary_chunk(raw_bytes)
        except ProtocolError as err:
            self.append_error_log(f"Lỗi giải mã mảnh nhị phân: {err}")
            return

        pending = self._incoming_files.get(file_id)
        if pending is not None:
            pending.chunks[chunk_idx] = chunk_data

    def _handle_decoded_json_message(self, msg: dict) -> None:
        mtype = msg["type"]

        if mtype == "hello":
            self._session_ready = True
            self.active_username = msg["username"]
            self.root.title(f"TCP Socket Chat — {self.active_username}")
            self._populate_room_listbox()
            self._refresh_ui_state()

        elif mtype == "room_list":
            old_room = self.current_room
            self.rooms = list(msg["rooms"])
            self.room_owners = dict(msg.get("owners") or {})
            self.private_rooms = set(msg.get("private_rooms") or [])
            self.joined_rooms = set(msg.get("joined_rooms") or [LOBBY_ROOM])
            self.current_room = msg["current_room"]
            if self.current_room != old_room:
                self.clear_chat_history()
            self._populate_room_listbox()
            self._refresh_ui_state()

        elif mtype == "join_request":
            self.append_join_request_prompt(
                room=msg["room"],
                requester=msg["username"],
                timestamp=msg.get("timestamp") or now_hhmmss(),
            )

        elif mtype == "member_list":
            self._handle_member_list_response(msg)

        elif mtype == "chat":
            msg_room = msg.get("room")
            if msg_room and msg_room != self.current_room:
                return

            ts = msg.get("timestamp") or now_hhmmss()
            if msg.get("system"):
                self.append_system_log(msg["text"], timestamp=ts)
                return

            sender = msg.get("sender") or "Server"
            is_hist = bool(msg.get("history", False))
            is_self = sender == self.active_username
            display_sender = f"Bạn ({sender})" if is_self else sender
            mid = msg.get("msg_id")

            # Chặn khôi phục nội dung nếu đã có sự kiện thu hồi đến trước (D06)
            already_recalled = bool(msg.get("recalled")) or (
                mid is not None and mid in self._recalled_ids
            )
            if already_recalled:
                if mid is not None:
                    self._recalled_ids.add(mid)
                self.append_recalled_placeholder(
                    sender=display_sender,
                    raw_sender=sender,
                    timestamp=ts,
                    is_self=is_self,
                    is_history=is_hist,
                    msg_id=mid,
                )
            else:
                self.append_chat_message(
                    sender=display_sender,
                    raw_sender=sender,
                    content=msg["text"],
                    timestamp=ts,
                    is_self=is_self,
                    is_history=is_hist,
                    msg_id=mid,
                )

        elif mtype == "file_saved":
            fid = msg["file_id"]
            cached = self._outgoing_files.pop(fid, None)
            if cached is None:
                return
            if msg.get("room") and msg["room"] != self.current_room:
                return
            fname, fbytes = cached
            mid = msg["msg_id"]
            ts = msg.get("timestamp") or now_hhmmss()
            if mid in self._recalled_ids:
                self.append_recalled_placeholder(
                    sender=f"Bạn ({self.active_username})",
                    raw_sender=self.active_username,
                    timestamp=ts,
                    is_self=True,
                    is_history=False,
                    msg_id=mid,
                )
                return
            self.append_file_message(
                sender=f"Bạn ({self.active_username})",
                raw_sender=self.active_username,
                filename=fname,
                file_bytes=fbytes,
                timestamp=ts,
                is_self=True,
                is_history=False,
                msg_id=mid,
            )

        elif mtype == "file_start":
            fid = msg["file_id"]
            self._incoming_files[fid] = PendingFileDownload(
                file_id=fid,
                filename=msg["filename"],
                expected_size=msg["size"],
                total_chunks=msg["total_chunks"],
                sender=msg.get("sender") or "Server",
                room=msg.get("room") or self.current_room,
                timestamp=msg.get("timestamp") or now_hhmmss(),
                msg_id=msg.get("msg_id"),
                is_history=bool(msg.get("history", False)),
            )

        elif mtype == "file_end":
            pending = self._incoming_files.pop(msg["file_id"], None)
            if pending is None or pending.room != self.current_room:
                return
            is_self = pending.sender == self.active_username
            display_sender = (
                f"Bạn ({pending.sender})" if is_self else pending.sender
            )
            # Nếu tệp/ảnh này đã bị thu hồi trước khi nhận xong mảnh lịch sử (D06)
            if pending.msg_id is not None and pending.msg_id in self._recalled_ids:
                self.append_recalled_placeholder(
                    sender=display_sender,
                    raw_sender=pending.sender,
                    timestamp=pending.timestamp,
                    is_self=is_self,
                    is_history=pending.is_history,
                    msg_id=pending.msg_id,
                )
                return
            if any(i not in pending.chunks for i in range(pending.total_chunks)):
                self.append_error_log(f"Nhận thiếu mảnh dữ liệu của tệp '{pending.filename}'.")
                return
            assembled = b"".join(pending.chunks[i] for i in range(pending.total_chunks))
            if len(assembled) != pending.expected_size:
                self.append_error_log(f"Kích thước tệp '{pending.filename}' không khớp khai báo.")
                return
            self.append_file_message(
                sender=display_sender,
                raw_sender=pending.sender,
                filename=pending.filename,
                file_bytes=assembled,
                timestamp=pending.timestamp,
                is_self=is_self,
                is_history=pending.is_history,
                msg_id=pending.msg_id,
            )

        elif mtype == "recall":
            if msg.get("room") and msg["room"] != self.current_room:
                # Vẫn ghi nhớ msg_id đã thu hồi để phòng lịch sử đến muộn (D06)
                self._recalled_ids.add(msg["msg_id"])
                return
            self.apply_message_recall(
                msg_id=msg["msg_id"],
                sender=msg.get("sender") or "",
                timestamp=msg.get("timestamp") or "",
            )

        elif mtype == "bye":
            self.append_system_log("Đã xác nhận kết thúc phiên (bye).")

        elif mtype == "error":
            self.append_error_log(f"[{msg['code']}] {msg['message']}")

    def _handle_member_list_response(self, msg: dict) -> None:
        room = msg["room"]
        owner = msg.get("owner") or ""
        is_priv = bool(msg.get("is_private", False))
        members: List[str] = list(msg["members"])
        online_set = set(msg.get("online_members") or [])
        pending: List[str] = list(msg.get("pending_requests") or [])

        formatted = []
        for m in members:
            crown = "👑 " if (owner and m == owner) else ""
            dot = "🟢" if m in online_set else "⚪"
            formatted.append(f"{dot} {crown}{m}")
        mode_str = "Riêng tư 🔒" if is_priv else "Công khai 🌐"
        summary = f"👥 Thành viên #{room} [{mode_str}] ({len(members)} người): " + ", ".join(
            formatted
        )
        if pending:
            summary += f" | Đang chờ duyệt ({len(pending)}): " + ", ".join(pending)
        self.append_system_log(summary)

        dialog_alive = (
            self._members_dialog is not None and self._members_dialog.winfo_exists()
        )
        if self._open_dialog_on_next_members or dialog_alive:
            self._open_dialog_on_next_members = False
            self._render_members_dialog(
                room=room,
                owner=owner,
                is_private=is_priv,
                members=members,
                online_set=online_set,
                pending=pending,
            )

    def _render_members_dialog(
        self,
        room: str,
        owner: str,
        is_private: bool,
        members: List[str],
        online_set: Set[str],
        pending: List[str],
    ) -> None:
        if self._members_dialog is None or not self._members_dialog.winfo_exists():
            dlg = tk.Toplevel(self.root)
            dlg.configure(bg=DC_SIDEBAR_BG)
            dlg.transient(self.root)
            dpi_scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
            dlg.geometry(f"{int(540 * dpi_scale)}x{int(480 * dpi_scale)}")
            enable_windows_dark_titlebar(dlg)
            self._members_dialog = dlg
            self._members_body_frame = tk.Frame(dlg, bg=DC_SIDEBAR_BG, padx=16, pady=14)
            self._members_body_frame.pack(fill="both", expand=True)

        assert self._members_dialog is not None and self._members_body_frame is not None
        mode_text = "Riêng tư 🔒" if is_private else "Công khai 🌐"
        self._members_dialog.title(f"Thành viên #{room} ({mode_text})")

        for child in self._members_body_frame.winfo_children():
            child.destroy()

        is_admin = bool(owner and owner == self.active_username)

        tk.Label(
            self._members_body_frame,
            text=f"DANH SÁCH THÀNH VIÊN #{room.upper()} ({len(members)})",
            bg=DC_SIDEBAR_BG,
            fg=DC_TEXT_BRIGHT,
            font=("Segoe UI", 12, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 10))

        list_card = tk.Frame(
            self._members_body_frame,
            bg=DC_CHAT_BG,
            highlightbackground=DC_DIVIDER,
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        list_card.pack(fill="both", expand=True)

        for member in members:
            row = tk.Frame(list_card, bg=DC_CHAT_BG, pady=5)
            row.pack(fill="x")
            status_icon = "🟢 Đang ở phòng" if member in online_set else "⚪ Đã tham gia"
            role_icon = "👑 Admin" if (owner and member == owner) else "Thành viên"
            tk.Label(
                row,
                text=f"{member}  —  {role_icon} ({status_icon})",
                bg=DC_CHAT_BG,
                fg=DC_TEXT_BRIGHT if member in online_set else DC_TEXT_MUTED,
                font=("Segoe UI", 11, "bold" if member == owner else "normal"),
                anchor="w",
            ).pack(side="left", fill="x", expand=True)

            if is_admin and member != self.active_username:
                ttk.Button(
                    row,
                    text="🚫 Kick",
                    style="Reject.TButton",
                    command=lambda u=member, r=room: self.send_kick_member(r, u),
                ).pack(side="right")

        if is_admin and pending:
            tk.Label(
                self._members_body_frame,
                text=f"YÊU CẦU XIN VÀO PHÒNG ({len(pending)})",
                bg=DC_SIDEBAR_BG,
                fg=DC_GOLD,
                font=("Segoe UI", 11, "bold"),
                anchor="w",
            ).pack(fill="x", pady=(12, 6))

            req_card = tk.Frame(
                self._members_body_frame,
                bg=DC_USERBAR_BG,
                highlightbackground=DC_GOLD,
                highlightthickness=1,
                padx=12,
                pady=8,
            )
            req_card.pack(fill="x")

            for req_user in pending:
                rrow = tk.Frame(req_card, bg=DC_USERBAR_BG, pady=4)
                rrow.pack(fill="x")
                tk.Label(
                    rrow,
                    text=f"🔔 {req_user} xin vào #{room}",
                    bg=DC_USERBAR_BG,
                    fg=DC_GOLD,
                    font=("Segoe UI", 11, "bold"),
                ).pack(side="left", fill="x", expand=True)

                ttk.Button(
                    rrow,
                    text="❌ Từ chối",
                    style="Reject.TButton",
                    command=lambda u=req_user, r=room: self.send_approve_decision(
                        r, u, False
                    ),
                ).pack(side="right", padx=(4, 0))
                ttk.Button(
                    rrow,
                    text="✅ Duyệt",
                    style="Approve.TButton",
                    command=lambda u=req_user, r=room: self.send_approve_decision(
                        r, u, True
                    ),
                ).pack(side="right")

    def append_join_request_prompt(
        self, room: str, requester: str, timestamp: str
    ) -> None:
        self.chat_text.configure(state="normal")
        self.chat_text.insert("end", f"[{timestamp}] ", "time")
        self.chat_text.insert(
            "end",
            f"🔔 '{requester}' xin tham gia phòng riêng tư #{room}  ",
            "request_notice",
        )

        approve_btn = ttk.Button(
            self.chat_text, text="✅ Duyệt", style="Approve.TButton"
        )
        reject_btn = ttk.Button(
            self.chat_text, text="❌ Từ chối", style="Reject.TButton"
        )
        pair = (approve_btn, reject_btn)
        approve_btn.configure(
            command=lambda r=room, u=requester, p=pair: self.send_approve_decision(
                r, u, True, p
            )
        )
        reject_btn.configure(
            command=lambda r=room, u=requester, p=pair: self.send_approve_decision(
                r, u, False, p
            )
        )
        self._widget_refs.extend([approve_btn, reject_btn])

        self.chat_text.window_create("end", window=approve_btn)
        self.chat_text.insert("end", " ")
        self.chat_text.window_create("end", window=reject_btn)
        self.chat_text.insert("end", "\n")
        self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def _try_build_image_preview(self, filename: str, file_bytes: bytes):
        if not file_bytes:
            return None

        if HAS_PIL:
            try:
                img = Image.open(io.BytesIO(file_bytes))
                img.thumbnail((MAX_PREVIEW_DIM, MAX_PREVIEW_DIM))
                return ImageTk.PhotoImage(img, master=self.root)
            except Exception:
                pass

        ext = os.path.splitext(filename.lower())[1]
        is_tk_native = (
            ext in {".png", ".gif", ".ppm", ".pgm"}
            or file_bytes.startswith(b"\x89PNG\r\n\x1a\n")
            or file_bytes.startswith(b"GIF8")
        )
        if is_tk_native:
            try:
                photo = tk.PhotoImage(master=self.root, data=file_bytes)
                w, h = photo.width(), photo.height()
                if w > MAX_PREVIEW_DIM or h > MAX_PREVIEW_DIM:
                    factor = max(
                        (w + MAX_PREVIEW_DIM - 1) // MAX_PREVIEW_DIM,
                        (h + MAX_PREVIEW_DIM - 1) // MAX_PREVIEW_DIM,
                    )
                    photo = photo.subsample(factor, factor)
                return photo
            except Exception:
                return None
        return None

    def _save_received_file(self, filename: str, file_bytes: bytes) -> None:
        ext = os.path.splitext(filename)[1]
        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title="Lưu tệp nhận qua Socket",
            initialfile=filename,
            defaultextension=ext,
        )
        if not save_path:
            return
        try:
            with open(save_path, "wb") as f:
                f.write(file_bytes)
            self.append_system_log(f"Đã lưu '{os.path.basename(save_path)}' thành công.")
        except OSError as err:
            messagebox.showerror("Lỗi lưu tệp", f"Không thể ghi tệp:\n{err}", parent=self.root)

    def _create_recall_button(self, msg_id: int) -> ttk.Button:
        btn = ttk.Button(
            self.chat_text,
            text="↩ Thu hồi",
            style="Inline.TButton",
            command=lambda mid=msg_id: self.request_recall(mid),
        )
        self._widget_refs.append(btn)
        return btn

    def append_chat_message(
        self,
        sender: str,
        content: str,
        timestamp: str,
        is_self: bool = False,
        is_history: bool = False,
        raw_sender: str = "",
        msg_id: Optional[int] = None,
    ) -> None:
        self.chat_text.configure(state="normal")
        start_idx = self.chat_text.index("end-1c")

        if is_history:
            self.chat_text.insert("end", f"[Lịch sử {timestamp}] ", "history_badge")
        else:
            self.chat_text.insert("end", f"[{timestamp}] ", "time")

        tag = "self_sender" if is_self else "peer_sender"
        self.chat_text.insert("end", f"{sender}: ", tag)
        self.chat_text.insert("end", content, "body")

        if is_self and msg_id is not None:
            self.chat_text.insert("end", "  ")
            self.chat_text.window_create("end", window=self._create_recall_button(msg_id))

        end_idx = self.chat_text.index("end-1c")
        if msg_id is not None:
            self.chat_text.tag_add(f"msg_{msg_id}", start_idx, end_idx)
            self._rendered_meta[msg_id] = {
                "is_history": is_history,
                "timestamp": timestamp,
                "sender": raw_sender or sender,
            }

        self.chat_text.insert("end", "\n")
        self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def append_file_message(
        self,
        sender: str,
        filename: str,
        file_bytes: bytes,
        timestamp: str,
        is_self: bool = False,
        is_history: bool = False,
        raw_sender: str = "",
        msg_id: Optional[int] = None,
    ) -> None:
        self.chat_text.configure(state="normal")
        start_idx = self.chat_text.index("end-1c")

        if is_history:
            self.chat_text.insert("end", f"[Lịch sử {timestamp}] ", "history_badge")
        else:
            self.chat_text.insert("end", f"[{timestamp}] ", "time")

        tag = "self_sender" if is_self else "peer_sender"
        self.chat_text.insert("end", f"{sender} ", tag)
        self.chat_text.insert(
            "end",
            f"đã gửi tệp đính kèm: {filename} ({format_size(len(file_bytes))})  ",
            "file_meta",
        )

        msg_refs: List[object] = []
        save_btn = ttk.Button(
            self.chat_text,
            text="💾 Lưu về máy",
            style="Inline.TButton",
            command=lambda fn=filename, fb=file_bytes: self._save_received_file(fn, fb),
        )
        msg_refs.append(save_btn)
        self.chat_text.window_create("end", window=save_btn)

        if is_self and msg_id is not None:
            self.chat_text.insert("end", " ")
            recall_btn = self._create_recall_button(msg_id)
            msg_refs.append(recall_btn)
            self.chat_text.window_create("end", window=recall_btn)

        preview = self._try_build_image_preview(filename, file_bytes)
        if preview is not None:
            msg_refs.append(preview)
            self.chat_text.insert("end", "\n    ")
            self.chat_text.image_create("end", image=preview, padx=4, pady=4)

        if msg_id is not None:
            self._msg_widget_refs.setdefault(msg_id, []).extend(msg_refs)
        else:
            self._widget_refs.extend(msg_refs)

        end_idx = self.chat_text.index("end-1c")
        if msg_id is not None:
            self.chat_text.tag_add(f"msg_{msg_id}", start_idx, end_idx)
            self._rendered_meta[msg_id] = {
                "is_history": is_history,
                "timestamp": timestamp,
                "sender": raw_sender or sender,
            }

        self.chat_text.insert("end", "\n")
        self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def append_recalled_placeholder(
        self,
        sender: str,
        timestamp: str,
        is_self: bool = False,
        is_history: bool = False,
        raw_sender: str = "",
        msg_id: Optional[int] = None,
    ) -> None:
        self.chat_text.configure(state="normal")
        if is_history:
            self.chat_text.insert("end", f"[Lịch sử {timestamp}] ", "history_badge")
        else:
            self.chat_text.insert("end", f"[{timestamp}] ", "time")

        tag = "self_sender" if is_self else "peer_sender"
        self.chat_text.insert("end", f"{sender}: ", tag)
        self.chat_text.insert("end", "🚫 Tin nhắn đã được thu hồi\n", "recalled")
        self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def apply_message_recall(self, msg_id: int, sender: str, timestamp: str) -> None:
        # Luôn lưu trạng thái thu hồi theo ID kể cả khi chưa dựng widget (D06)
        self._recalled_ids.add(msg_id)

        tag_name = f"msg_{msg_id}"
        ranges = self.chat_text.tag_ranges(tag_name)
        if not ranges:
            return

        meta = self._rendered_meta.pop(msg_id, {})
        is_hist = bool(meta.get("is_history", False))
        ts = str(meta.get("timestamp") or timestamp or now_hhmmss())
        orig_sender = sender or str(meta.get("sender") or "Người dùng")
        is_self = orig_sender == self.active_username
        display_sender = f"Bạn ({orig_sender})" if is_self else orig_sender

        start_pos = self.chat_text.index(ranges[0])
        end_pos = self.chat_text.index(ranges[-1])

        prefix = f"[Lịch sử {ts}] " if is_hist else f"[{ts}] "
        prefix_tag = "history_badge" if is_hist else "time"
        sender_tag = "self_sender" if is_self else "peer_sender"

        self.chat_text.configure(state="normal")
        self.chat_text.delete(start_pos, end_pos)
        self.chat_text.tag_delete(tag_name)
        self._msg_widget_refs.pop(msg_id, None)
        self.chat_text.insert(
            start_pos,
            prefix,
            prefix_tag,
            f"{display_sender}: ",
            sender_tag,
            "🚫 Tin nhắn đã được thu hồi",
            "recalled",
        )
        self.chat_text.configure(state="disabled")

    def append_system_log(self, message: str, timestamp: Optional[str] = None) -> None:
        ts = timestamp or now_hhmmss()
        self.chat_text.configure(state="normal")
        self.chat_text.insert("end", f"[{ts}] [Hệ thống] {message}\n", "system")
        self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def append_error_log(self, message: str) -> None:
        self.chat_text.configure(state="normal")
        self.chat_text.insert("end", f"[{now_hhmmss()}] [Lỗi] {message}\n", "error")
        self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def clear_chat_history(self) -> None:
        self.chat_text.configure(state="normal")
        self.chat_text.delete("1.0", "end")
        self.chat_text.configure(state="disabled")
        self._rendered_meta.clear()
        self._msg_widget_refs.clear()
        self._widget_refs.clear()

    def on_close(self) -> None:
        try:
            if self._poll_after_id is not None:
                self.root.after_cancel(self._poll_after_id)
                self._poll_after_id = None
        except Exception:
            pass
        try:
            self._graceful_disconnect()
        except Exception:
            pass
        self._rendered_meta.clear()
        self._msg_widget_refs.clear()
        self._widget_refs.clear()
        self.root.destroy()
        gc.collect()


def main(argv=None) -> None:
    args = parse_args(argv)
    enable_windows_dpi_awareness()
    root = tk.Tk()
    try:
        ChatClientGUI(
            root,
            initial_host=args.host,
            initial_port=args.port,
            initial_name=args.name,
            initial_room=args.room,
        )
        root.mainloop()
    except KeyboardInterrupt:
        try:
            root.destroy()
        except Exception:
            pass


if __name__ == "__main__":
    main()
