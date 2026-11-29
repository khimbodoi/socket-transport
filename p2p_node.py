"""Nhân mạng Peer-to-Peer (P2P) đa kết nối TCP, lịch sử/unread và truyền file trực tiếp (Mục 3.3, 3.4, 5.1–5.3).

Sử dụng lại `transport.py` (framing 4-byte big-endian) và `protocol.py` (JSON + mảnh nhị phân 48 KiB):
- Mỗi tiến trình mở 1 TCP Acceptor riêng để nhận kết nối trực tiếp từ bất kỳ peer nào trong LAN.
- Quản lý đồng thời nhiều phiên TCP với nhiều peer (cả chiều gọi đi lẫn chiều nhận đến).
- Lưu lịch sử hội thoại riêng theo từng peer + đếm `unread_count` cho các peer không đang mở khung chat.
- Truyền file trực tiếp tới peer đang chat kèm phần trăm tiến độ (0%..100%), tự động lưu vào `downloads/`
  chống ghi đè tên trùng, ghi qua file tạm `.part` và tự xóa file dở khi lỗi hoặc đứt kết nối.
"""

from dataclasses import dataclass, field
from datetime import datetime
import os
import queue
import re
import socket
import threading
import time
from typing import BinaryIO, Dict, Iterable, List, Optional, Tuple
import uuid

from discovery import (
    DEFAULT_BROADCAST_INTERVAL,
    DEFAULT_PEER_TIMEOUT,
    DEFAULT_UDP_PORT,
    DISC_EVENT_PEER_OFFLINE,
    DISC_EVENT_PEER_ONLINE,
    DISC_EVENT_PEER_UPDATED,
    DiscoveryEvent,
    PeerDiscovery,
    PeerInfo,
)
from protocol import (
    FILE_CHUNK_SIZE,
    MAX_FILE_SIZE,
    MAX_FILENAME_BYTES,
    MAX_USERNAME_BYTES,
    ProtocolError,
    VALID_PEER_STATUSES,
    decode_binary_chunk,
    decode_message,
    encode_binary_chunk,
    encode_message,
    is_binary_frame,
    make_message,
)
from transport import MAX_SIZE, recv_msg, send_msg

P2P_EVENT_PEER_DISCOVERED = "PEER_DISCOVERED"
P2P_EVENT_PEER_LEFT = "PEER_LEFT"
P2P_EVENT_PEER_STATUS = "PEER_STATUS"
P2P_EVENT_CONNECTED = "PEER_CONNECTED"
P2P_EVENT_DISCONNECTED = "PEER_DISCONNECTED"
P2P_EVENT_CHAT = "PEER_CHAT"
P2P_EVENT_FILE_PROGRESS = "FILE_PROGRESS"
P2P_EVENT_FILE_RECEIVED = "FILE_RECEIVED"
P2P_EVENT_FILE_SENT = "FILE_SENT"
P2P_EVENT_ERROR = "ERROR"

HANDSHAKE_TIMEOUT = 5.0
MAX_PENDING_FILES_PER_PEER = 4
INCOMING_FILE_TTL_SEC = 90.0
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def now_hhmmss() -> str:
    return datetime.now().strftime("%H:%M:%S")


def sanitize_filename(raw_name: str) -> str:
    """Làm sạch tên file nhận từ mạng để chống path traversal và ký tự cấm trên Windows/Linux."""
    normalized = raw_name.replace("\\", "/").strip()
    base = os.path.basename(normalized).strip().strip(".")
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base)
    if not base:
        base = "received_file.bin"

    stem, ext = os.path.splitext(base)
    if stem.upper() in _WINDOWS_RESERVED_NAMES:
        stem = f"_{stem}"
    clean = f"{stem}{ext}"

    # Cắt an toàn theo giới hạn byte UTF-8 nếu cần
    while len(clean.encode("utf-8")) > MAX_FILENAME_BYTES and len(stem) > 1:
        stem = stem[:-1]
        clean = f"{stem}{ext}"
    return clean or "received_file.bin"


@dataclass
class ChatRecord:
    """Một mục lịch sử hội thoại 1–1 (tin nhắn văn bản, file đính kèm hoặc thông báo hệ thống)."""

    kind: str  # "chat" | "file" | "system"
    sender: str
    text: str
    timestamp: str
    outgoing: bool = False
    filename: str = ""
    file_size: int = 0
    saved_path: str = ""


@dataclass
class PeerConversation:
    """Trạng thái và lịch sử hội thoại gắn với một peer cụ thể."""

    peer_key: str
    name: str
    ip: str
    tcp_port: int
    status: str = "online"
    connected: bool = False
    discovered: bool = False
    unread_count: int = 0
    messages: List[ChatRecord] = field(default_factory=list)

    @property
    def endpoint(self) -> str:
        return f"{self.ip}:{self.tcp_port}"


@dataclass
class P2PEvent:
    """Sự kiện đẩy từ nhân P2P sang giao diện hoặc trình điều khiển CLI."""

    type: str
    peer_key: str = ""
    data: Dict[str, object] = field(default_factory=dict)


@dataclass
class _IncomingFileTransfer:
    file_id: str
    filename: str
    expected_size: int
    total_chunks: int
    part_path: str
    final_path: str
    handle: BinaryIO
    started_at: float
    last_updated: float
    next_chunk_index: int = 0
    bytes_received: int = 0
    last_reported_pct: int = -1


class _PeerSession:
    """Một phiên kết nối TCP trực tiếp tới một peer cụ thể."""

    def __init__(
        self,
        peer_key: str,
        name: str,
        ip: str,
        tcp_port: int,
        status: str,
        sock: socket.socket,
    ) -> None:
        self.peer_key = peer_key
        self.name = name
        self.ip = ip
        self.tcp_port = tcp_port
        self.status = status
        self.sock = sock
        self.send_lock = threading.Lock()
        self.outgoing: "queue.Queue[Optional[bytes]]" = queue.Queue(maxsize=256)
        self.closed = threading.Event()
        self.incoming_files: Dict[str, _IncomingFileTransfer] = {}
        self.incoming_lock = threading.Lock()


class P2PNode:
    """Node mạng P2P hoàn chỉnh: UDP Discovery + TCP Acceptor + Multi-Peer Connections."""

    def __init__(
        self,
        username: str,
        bind_host: str = "0.0.0.0",
        tcp_port: int = 0,
        udp_port: int = DEFAULT_UDP_PORT,
        initial_status: str = "online",
        downloads_dir: str = "downloads",
        enable_discovery: bool = True,
        broadcast_interval: float = DEFAULT_BROADCAST_INTERVAL,
        peer_timeout: float = DEFAULT_PEER_TIMEOUT,
        broadcast_targets: Optional[Iterable[str]] = None,
    ) -> None:
        clean_name = username.strip()
        if not clean_name:
            raise ValueError("Tên hiển thị không được để trống")
        if len(clean_name.encode("utf-8")) > MAX_USERNAME_BYTES:
            raise ValueError(f"Tên hiển thị dài tối đa {MAX_USERNAME_BYTES} byte UTF-8")
        if initial_status not in VALID_PEER_STATUSES:
            raise ValueError("Trạng thái ban đầu phải là 'online' hoặc 'away'")
        if not (0 <= int(tcp_port) <= 65535):
            raise ValueError("tcp_port phải nằm trong khoảng 0..65535")

        self.username = clean_name
        self.bind_host = bind_host
        self.tcp_port = int(tcp_port)
        self.udp_port = int(udp_port)
        self.downloads_dir = os.path.abspath(downloads_dir)
        self.peer_id = uuid.uuid4().hex[:16]

        self._enable_discovery = enable_discovery
        self._broadcast_interval = broadcast_interval
        self._peer_timeout = peer_timeout
        self._broadcast_targets = broadcast_targets

        self.events: "queue.Queue[P2PEvent]" = queue.Queue()
        self._disc_queue: "queue.Queue[DiscoveryEvent]" = queue.Queue()
        self.discovery: Optional[PeerDiscovery] = None

        self._lock = threading.Lock()
        self._file_save_lock = threading.Lock()
        self._status = initial_status
        self._running = False
        self._stop_event = threading.Event()
        self._server_sock: Optional[socket.socket] = None
        self._accept_thread: Optional[threading.Thread] = None
        self._disc_bridge_thread: Optional[threading.Thread] = None

        self._sessions: Dict[str, _PeerSession] = {}
        self._conversations: Dict[str, PeerConversation] = {}
        self._active_peer_key: Optional[str] = None
        self._next_local_msg_id = 1

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    @property
    def local_ip(self) -> str:
        if self.discovery is not None:
            return self.discovery.local_ip
        return "127.0.0.1" if self.bind_host.startswith("127.") else self.bind_host

    @property
    def active_peer_key(self) -> Optional[str]:
        with self._lock:
            return self._active_peer_key

    def start(self) -> int:
        """Mở cổng lắng nghe TCP P2P và khởi chạy UDP Discovery (trả về cổng TCP thực tế)."""
        with self._lock:
            if self._running:
                return self.tcp_port
            self._stop_event.clear()

            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((self.bind_host, self.tcp_port))
            srv.listen(32)
            srv.settimeout(0.3)
            self.tcp_port = int(srv.getsockname()[1])
            self._server_sock = srv
            self._running = True

        accept_thread = threading.Thread(
            target=self._accept_loop, name="p2p-tcp-acceptor", daemon=True
        )
        self._accept_thread = accept_thread
        accept_thread.start()

        if self._enable_discovery:
            adv_ip = "127.0.0.1" if self.bind_host.startswith("127.") else None
            self.discovery = PeerDiscovery(
                username=self.username,
                tcp_port=self.tcp_port,
                udp_port=self.udp_port,
                peer_id=self.peer_id,
                initial_status=self._status,
                broadcast_interval=self._broadcast_interval,
                peer_timeout=self._peer_timeout,
                broadcast_targets=self._broadcast_targets,
                advertise_ip=adv_ip,
                event_queue=self._disc_queue,
            )
            self.discovery.start()
            bridge = threading.Thread(
                target=self._discovery_bridge_loop,
                name="p2p-discovery-bridge",
                daemon=True,
            )
            self._disc_bridge_thread = bridge
            bridge.start()

        return self.tcp_port

    def stop(self) -> None:
        """Đóng mọi phiên P2P, phát gói tạm biệt UDP, dọn các file `.part` dở dang và dừng luồng."""
        with self._lock:
            if not self._running:
                return
            self._running = False
            srv = self._server_sock
            self._server_sock = None
            sessions = list(self._sessions.values())
            self._sessions.clear()

        self._stop_event.set()

        if self.discovery is not None:
            self.discovery.stop(send_goodbye=True)

        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass

        bye_pkt = encode_message(make_message("bye"))
        for sess in sessions:
            try:
                with sess.send_lock:
                    send_msg(sess.sock, bye_pkt)
            except OSError:
                pass
            self._teardown_session(sess, emit_event=False)

        for t in (self._accept_thread, self._disc_bridge_thread):
            if t is not None and t.is_alive() and t is not threading.current_thread():
                t.join(timeout=1.5)

    def set_status(self, new_status: str) -> None:
        """Đổi trạng thái 'online' / 'away', quảng bá ngay qua UDP và thông báo các phiên TCP đang nối."""
        cleaned = new_status.strip().lower()
        if cleaned not in VALID_PEER_STATUSES:
            raise ValueError("Trạng thái chỉ nhận 'online' hoặc 'away'")
        with self._lock:
            self._status = cleaned
            sessions = list(self._sessions.values())

        if self.discovery is not None:
            self.discovery.set_status(cleaned)

        pkt = encode_message(
            make_message(
                "status_update",
                status=cleaned,
                username=self.username,
                peer_id=self.peer_id,
                timestamp=now_hhmmss(),
            )
        )
        for sess in sessions:
            self._enqueue_session_frame(sess, pkt)

    def set_active_peer(self, peer_key: Optional[str]) -> List[ChatRecord]:
        """Chọn cuộc trò chuyện đang hiển thị, đặt lại `unread_count = 0` và trả về bản sao lịch sử."""
        with self._lock:
            self._active_peer_key = peer_key
            if peer_key and peer_key in self._conversations:
                conv = self._conversations[peer_key]
                conv.unread_count = 0
                return list(conv.messages)
            return []

    def get_conversations_snapshot(self) -> List[PeerConversation]:
        """Lấy danh sách tất cả peer đã biết (từ UDP hoặc đã kết nối TCP) kèm unread_count."""
        with self._lock:
            result: List[PeerConversation] = []
            for conv in self._conversations.values():
                if not conv.discovered and not conv.connected and not conv.messages:
                    continue
                result.append(
                    PeerConversation(
                        peer_key=conv.peer_key,
                        name=conv.name,
                        ip=conv.ip,
                        tcp_port=conv.tcp_port,
                        status=conv.status,
                        connected=conv.connected,
                        discovered=conv.discovered,
                        unread_count=conv.unread_count,
                        messages=list(conv.messages),
                    )
                )
        result.sort(
            key=lambda c: (
                0 if (c.connected or c.discovered) else 1,
                c.name.lower(),
                c.ip,
                c.tcp_port,
            )
        )
        return result

    def resolve_peer_target(
        self, query: str
    ) -> Tuple[Optional[Tuple[str, int, Optional[str]]], str]:
        """Phân giải đối số của `/chat <mục_tiêu>` thành `(ip, tcp_port, peer_key_nếu_có)`."""
        q = query.strip()
        if not q:
            return None, "Cách dùng: /chat <tên_peer | STT | ip:port>"

        snapshots = self.get_conversations_snapshot()
        if q.isdigit() and snapshots:
            idx = int(q) - 1
            if 0 <= idx < len(snapshots):
                c = snapshots[idx]
                return (c.ip, c.tcp_port, c.peer_key), ""

        # Kiểm tra định dạng trực tiếp host:port
        if ":" in q and not q.startswith(":"):
            host_part, _, port_part = q.rpartition(":")
            host_part = host_part.strip()
            port_part = port_part.strip()
            if host_part and port_part.isdigit():
                port_num = int(port_part)
                if 1 <= port_num <= 65535:
                    for c in snapshots:
                        if c.ip == host_part and c.tcp_port == port_num:
                            return (c.ip, c.tcp_port, c.peer_key), ""
                    return (host_part, port_num, None), ""
                return None, "Port phải nằm trong khoảng 1..65535."

        exact = [c for c in snapshots if c.name.lower() == q.lower()]
        if len(exact) == 1:
            c = exact[0]
            return (c.ip, c.tcp_port, c.peer_key), ""
        if len(exact) > 1:
            eps = ", ".join(c.endpoint for c in exact)
            return (
                None,
                f"Có {len(exact)} peer trùng tên '{q}' ({eps}). Hãy gõ rõ IP:Port hoặc STT trong /list.",
            )

        partial = [c for c in snapshots if q.lower() in c.name.lower()]
        if len(partial) == 1:
            c = partial[0]
            return (c.ip, c.tcp_port, c.peer_key), ""
        if len(partial) > 1:
            eps = ", ".join(f"{c.name} ({c.endpoint})" for c in partial)
            return None, f"Có nhiều peer khớp '{q}': {eps}. Hãy chọn cụ thể hơn."

        return None, f"Không tìm thấy peer '{q}'. Gõ /list để xem danh sách hoặc nhập trực tiếp IP:Port."

    def connect_to_peer_async(
        self,
        host: str,
        tcp_port: int,
        peer_key_hint: Optional[str] = None,
        select_on_connect: bool = True,
        timeout: float = 5.0,
    ) -> None:
        """Mở kết nối TCP trực tiếp tới peer trên luồng phụ (hoặc dùng lại phiên đang mở)."""
        worker = threading.Thread(
            target=self._connect_worker,
            args=(host.strip(), int(tcp_port), peer_key_hint, select_on_connect, timeout),
            name="p2p-connect-worker",
            daemon=True,
        )
        worker.start()

    def connect_to_peer(
        self,
        host: str,
        tcp_port: int,
        peer_key_hint: Optional[str] = None,
        timeout: float = 5.0,
    ) -> str:
        """Kết nối đồng bộ tới peer và trả về `peer_key` (dùng tiện lợi cho kiểm thử / script)."""
        return self._connect_impl(host.strip(), int(tcp_port), peer_key_hint, False, timeout)

    def disconnect_peer(self, peer_key: str) -> bool:
        """Đóng kết nối TCP với một peer cụ thể."""
        with self._lock:
            sess = self._sessions.pop(peer_key, None)
            conv = self._conversations.get(peer_key)
            if conv is not None:
                conv.connected = False
        if sess is None:
            return False
        try:
            with sess.send_lock:
                send_msg(sess.sock, encode_message(make_message("bye")))
        except OSError:
            pass
        self._teardown_session(sess, emit_event=True, reason="Đã đóng kết nối với peer.")
        return True

    def send_chat(self, peer_key: str, text: str) -> ChatRecord:
        """Gửi tin nhắn văn bản trực tiếp tới `peer_key` qua hàng đợi nền."""
        if not text.strip():
            raise ValueError("Nội dung tin nhắn không được để trống")

        ts = now_hhmmss()
        pkt = encode_message(
            make_message(
                "chat",
                text=text,
                sender=self.username,
                timestamp=ts,
            )
        )

        with self._lock:
            sess = self._sessions.get(peer_key)
            if sess is None or sess.closed.is_set():
                raise ConnectionError("Chưa có kết nối TCP trực tiếp tới peer này.")
            if not self._enqueue_session_frame(sess, pkt):
                raise ValueError("Hàng đợi gửi của peer đang đầy, vui lòng thử lại.")

            conv = self._ensure_conversation_unlocked(
                peer_key, sess.name, sess.ip, sess.tcp_port, sess.status
            )
            rec = ChatRecord(
                kind="chat",
                sender=self.username,
                text=text,
                timestamp=ts,
                outgoing=True,
            )
            conv.messages.append(rec)
            return rec

    def send_file_async(self, peer_key: str, filepath: str) -> str:
        """Gửi file nhị phân trực tiếp cho peer đang chọn kèm sự kiện phần trăm tiến độ."""
        if not os.path.isfile(filepath):
            raise FileNotFoundError(f"Không tìm thấy tệp: {filepath}")

        file_size = os.path.getsize(filepath)
        if file_size > MAX_FILE_SIZE:
            raise ValueError(
                f"Kích thước tệp vượt giới hạn {MAX_FILE_SIZE // (1024 * 1024)} MB "
                f"(hiện tại: {file_size:,} byte)."
            )

        clean_name = sanitize_filename(os.path.basename(filepath))
        with self._lock:
            sess = self._sessions.get(peer_key)
            if sess is None or sess.closed.is_set():
                raise ConnectionError("Chưa có kết nối TCP trực tiếp tới peer này.")

        file_id = uuid.uuid4().hex[:12]
        worker = threading.Thread(
            target=self._file_send_worker,
            args=(sess, filepath, clean_name, file_size, file_id),
            name=f"p2p-file-send-{file_id}",
            daemon=True,
        )
        worker.start()
        return file_id

    # ------------------------------------------------------------------
    # Luồng nội bộ: Discovery Bridge, TCP Acceptor, Handshake & I/O
    # ------------------------------------------------------------------

    def _discovery_bridge_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                ev = self._disc_queue.get(timeout=0.25)
            except queue.Empty:
                self._cleanup_stale_incoming_transfers()
                continue

            peer = ev.peer
            status_changed = False
            with self._lock:
                existed = peer.peer_id in self._conversations
                conv = self._ensure_conversation_unlocked(
                    peer.peer_id, peer.name, peer.ip, peer.tcp_port, peer.status
                )
                prev_status = conv.status if existed else None
                conv.name = peer.name
                conv.ip = peer.ip
                conv.tcp_port = peer.tcp_port

                if ev.type == DISC_EVENT_PEER_ONLINE:
                    conv.discovered = True
                    conv.status = peer.status
                    p2p_type = P2P_EVENT_PEER_DISCOVERED
                elif ev.type == DISC_EVENT_PEER_OFFLINE:
                    conv.discovered = False
                    conv.status = "offline"
                    p2p_type = P2P_EVENT_PEER_LEFT
                else:
                    conv.discovered = True
                    status_changed = prev_status != peer.status
                    conv.status = peer.status
                    p2p_type = P2P_EVENT_PEER_STATUS

            self.events.put(
                P2PEvent(
                    p2p_type,
                    peer_key=peer.peer_id,
                    data={
                        "name": peer.name,
                        "ip": peer.ip,
                        "tcp_port": peer.tcp_port,
                        "status": peer.status if ev.type != DISC_EVENT_PEER_OFFLINE else "offline",
                        "reason": ev.reason,
                        "status_changed": status_changed,
                    },
                )
            )
            self._cleanup_stale_incoming_transfers()

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                srv = self._server_sock
                running = self._running
            if not running or srv is None:
                break

            try:
                client_sock, addr = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                if self._stop_event.is_set():
                    break
                continue

            threading.Thread(
                target=self._handle_inbound_socket,
                args=(client_sock, addr[0]),
                name="p2p-inbound-handshake",
                daemon=True,
            ).start()

    def _handle_inbound_socket(self, sock: socket.socket, remote_ip: str) -> None:
        norm_ip = "127.0.0.1" if remote_ip.startswith("127.") else remote_ip
        try:
            sock.settimeout(HANDSHAKE_TIMEOUT)
            raw = recv_msg(sock)
            if raw is None:
                self._close_socket_quietly(sock)
                return
            msg = decode_message(raw)
            if msg.get("type") != "hello":
                self._close_socket_quietly(sock)
                return

            remote_name = msg["username"].strip()
            remote_port = int(msg.get("tcp_port") or 0)
            remote_status = str(msg.get("status") or "online")
            remote_pid = str(msg.get("peer_id") or "").strip()
            if not remote_pid:
                remote_pid = f"{norm_ip}:{remote_port}"

            if remote_pid == self.peer_id:
                self._close_socket_quietly(sock)
                return

            reply = encode_message(
                make_message(
                    "hello",
                    username=self.username,
                    peer_id=self.peer_id,
                    tcp_port=self.tcp_port,
                    status=self.status,
                )
            )
            send_msg(sock, reply)
            sock.settimeout(None)

            self._register_session(
                peer_key=remote_pid,
                name=remote_name,
                ip=norm_ip,
                tcp_port=remote_port,
                status=remote_status,
                sock=sock,
                select_on_connect=False,
                initiated_locally=False,
            )
        except Exception:
            self._close_socket_quietly(sock)

    def _connect_worker(
        self,
        host: str,
        tcp_port: int,
        peer_key_hint: Optional[str],
        select_on_connect: bool,
        timeout: float,
    ) -> None:
        try:
            self._connect_impl(host, tcp_port, peer_key_hint, select_on_connect, timeout)
        except Exception as err:
            self.events.put(
                P2PEvent(
                    P2P_EVENT_ERROR,
                    peer_key=peer_key_hint or "",
                    data={"message": str(err)},
                )
            )

    def _connect_impl(
        self,
        host: str,
        tcp_port: int,
        peer_key_hint: Optional[str],
        select_on_connect: bool,
        timeout: float,
    ) -> str:
        if not host or not (1 <= tcp_port <= 65535):
            raise ValueError(f"Địa chỉ đích không hợp lệ: {host}:{tcp_port}")

        if tcp_port == self.tcp_port and host in ("127.0.0.1", "localhost", self.local_ip):
            raise ValueError("Không thể tự kết nối TCP tới chính tiến trình của bạn.")

        # Nếu đã có kết nối TCP đang sống tới peer này thì tái sử dụng ngay
        with self._lock:
            if peer_key_hint and peer_key_hint in self._sessions:
                existing = self._sessions[peer_key_hint]
                if not existing.closed.is_set():
                    if select_on_connect:
                        self._active_peer_key = peer_key_hint
                        self._conversations[peer_key_hint].unread_count = 0
                    self.events.put(
                        P2PEvent(
                            P2P_EVENT_CONNECTED,
                            peer_key=peer_key_hint,
                            data={
                                "name": existing.name,
                                "ip": existing.ip,
                                "tcp_port": existing.tcp_port,
                                "status": existing.status,
                                "select": select_on_connect,
                                "reused": True,
                            },
                        )
                    )
                    return peer_key_hint

            for key, sess in self._sessions.items():
                if not sess.closed.is_set() and sess.ip == host and sess.tcp_port == tcp_port:
                    if select_on_connect:
                        self._active_peer_key = key
                        self._conversations[key].unread_count = 0
                    self.events.put(
                        P2PEvent(
                            P2P_EVENT_CONNECTED,
                            peer_key=key,
                            data={
                                "name": sess.name,
                                "ip": sess.ip,
                                "tcp_port": sess.tcp_port,
                                "status": sess.status,
                                "select": select_on_connect,
                                "reused": True,
                            },
                        )
                    )
                    return key

        sock: Optional[socket.socket] = None
        try:
            sock = socket.create_connection((host, tcp_port), timeout=timeout)
            sock.settimeout(HANDSHAKE_TIMEOUT)

            hello_pkt = encode_message(
                make_message(
                    "hello",
                    username=self.username,
                    peer_id=self.peer_id,
                    tcp_port=self.tcp_port,
                    status=self.status,
                )
            )
            send_msg(sock, hello_pkt)

            raw_reply = recv_msg(sock)
            if raw_reply is None:
                raise ConnectionError(f"Peer {host}:{tcp_port} đóng kết nối khi bắt tay.")
            reply = decode_message(raw_reply)
            if reply.get("type") != "hello":
                raise ProtocolError("Phản hồi bắt tay P2P không hợp lệ.")

            remote_name = reply["username"].strip()
            remote_port = int(reply.get("tcp_port") or tcp_port)
            remote_status = str(reply.get("status") or "online")
            remote_pid = str(reply.get("peer_id") or "").strip() or f"{host}:{remote_port}"

            if remote_pid == self.peer_id:
                raise ValueError("Không thể kết nối TCP với chính mình.")

            sock.settimeout(None)
            self._register_session(
                peer_key=remote_pid,
                name=remote_name,
                ip=host,
                tcp_port=remote_port,
                status=remote_status,
                sock=sock,
                select_on_connect=select_on_connect,
                initiated_locally=True,
            )
            return remote_pid
        except TimeoutError as err:
            if sock is not None:
                self._close_socket_quietly(sock)
            raise ConnectionError(f"Hết thời gian chờ khi kết nối tới {host}:{tcp_port}.") from err
        except ConnectionRefusedError as err:
            if sock is not None:
                self._close_socket_quietly(sock)
            raise ConnectionError(
                f"Kết nối tới {host}:{tcp_port} bị từ chối. Hãy kiểm tra IP/Port của peer."
            ) from err
        except OSError as err:
            if sock is not None:
                self._close_socket_quietly(sock)
            raise ConnectionError(f"Không thể kết nối tới {host}:{tcp_port}: {err}") from err
        except Exception:
            if sock is not None:
                self._close_socket_quietly(sock)
            raise

    def _register_session(
        self,
        peer_key: str,
        name: str,
        ip: str,
        tcp_port: int,
        status: str,
        sock: socket.socket,
        select_on_connect: bool,
        initiated_locally: bool,
    ) -> None:
        replaced_session: Optional[_PeerSession] = None
        with self._lock:
            if not self._running:
                self._close_socket_quietly(sock)
                return

            old = self._sessions.get(peer_key)
            if old is not None and not old.closed.is_set():
                # Chống trùng 2 socket khi cả hai bên bấm kết nối cùng lúc: giữ phiên theo thứ tự peer_id
                keep_old = (self.peer_id < peer_key) if initiated_locally else (peer_key < self.peer_id)
                if keep_old:
                    if select_on_connect:
                        self._active_peer_key = peer_key
                        self._conversations[peer_key].unread_count = 0
                    self._close_socket_quietly(sock)
                    self.events.put(
                        P2PEvent(
                            P2P_EVENT_CONNECTED,
                            peer_key=peer_key,
                            data={
                                "name": old.name,
                                "ip": old.ip,
                                "tcp_port": old.tcp_port,
                                "status": old.status,
                                "select": select_on_connect,
                                "reused": True,
                            },
                        )
                    )
                    return
                replaced_session = old

            new_sess = _PeerSession(
                peer_key=peer_key,
                name=name,
                ip=ip,
                tcp_port=tcp_port,
                status=status,
                sock=sock,
            )
            self._sessions[peer_key] = new_sess

            conv = self._ensure_conversation_unlocked(peer_key, name, ip, tcp_port, status)
            conv.name = name
            conv.ip = ip
            if tcp_port > 0:
                conv.tcp_port = tcp_port
            conv.status = status
            conv.connected = True
            if select_on_connect:
                self._active_peer_key = peer_key
                conv.unread_count = 0

        if replaced_session is not None:
            self._teardown_session(replaced_session, emit_event=False)

        threading.Thread(
            target=self._session_send_loop,
            args=(new_sess,),
            name=f"p2p-send-{peer_key[:6]}",
            daemon=True,
        ).start()
        threading.Thread(
            target=self._session_recv_loop,
            args=(new_sess,),
            name=f"p2p-recv-{peer_key[:6]}",
            daemon=True,
        ).start()

        self.events.put(
            P2PEvent(
                P2P_EVENT_CONNECTED,
                peer_key=peer_key,
                data={
                    "name": name,
                    "ip": ip,
                    "tcp_port": tcp_port,
                    "status": status,
                    "select": select_on_connect,
                    "reused": False,
                },
            )
        )

    def _ensure_conversation_unlocked(
        self, peer_key: str, name: str, ip: str, tcp_port: int, status: str
    ) -> PeerConversation:
        conv = self._conversations.get(peer_key)
        if conv is None:
            conv = PeerConversation(
                peer_key=peer_key,
                name=name,
                ip=ip,
                tcp_port=tcp_port,
                status=status,
            )
            self._conversations[peer_key] = conv
        return conv

    @staticmethod
    def _enqueue_session_frame(sess: _PeerSession, payload: bytes) -> bool:
        if sess.closed.is_set():
            return False
        try:
            sess.outgoing.put_nowait(payload)
            return True
        except queue.Full:
            return False

    def _send_frame_direct(self, sess: _PeerSession, payload: bytes) -> bool:
        if sess.closed.is_set():
            return False
        try:
            with sess.send_lock:
                if sess.closed.is_set():
                    return False
                send_msg(sess.sock, payload)
            return True
        except OSError as err:
            self._handle_session_lost(sess, f"Lỗi khi gửi dữ liệu tới {sess.name}: {err}")
            return False

    def _session_send_loop(self, sess: _PeerSession) -> None:
        while not sess.closed.is_set() and not self._stop_event.is_set():
            try:
                frame = sess.outgoing.get(timeout=0.15)
            except queue.Empty:
                continue
            if frame is None:
                break
            if not self._send_frame_direct(sess, frame):
                break

    def _session_recv_loop(self, sess: _PeerSession) -> None:
        disconnect_reason = f"{sess.name} đã đóng kết nối TCP."
        try:
            while not sess.closed.is_set() and not self._stop_event.is_set():
                payload = recv_msg(sess.sock)
                if payload is None:
                    break
                if is_binary_frame(payload):
                    self._handle_incoming_binary_chunk(sess, payload)
                else:
                    msg = decode_message(payload)
                    if not self._handle_incoming_json(sess, msg):
                        break
        except (ConnectionError, TimeoutError, OSError) as err:
            disconnect_reason = f"Kết nối TCP với {sess.name} bị gián đoạn: {err}"
        except (ProtocolError, ValueError) as err:
            disconnect_reason = f"Dữ liệu không hợp lệ từ {sess.name} ({err}). Đã đóng phiên."
        finally:
            self._handle_session_lost(sess, disconnect_reason)

    def _handle_incoming_json(self, sess: _PeerSession, msg: dict) -> bool:
        mtype = msg["type"]
        if mtype == "bye":
            return False

        if mtype == "status_update":
            new_st = msg["status"]
            sess.status = new_st
            status_changed = False
            with self._lock:
                conv = self._conversations.get(sess.peer_key)
                if conv is not None:
                    status_changed = conv.status != new_st
                    conv.status = new_st
                else:
                    status_changed = True
            if status_changed:
                self.events.put(
                    P2PEvent(
                        P2P_EVENT_PEER_STATUS,
                        peer_key=sess.peer_key,
                        data={
                            "name": sess.name,
                            "ip": sess.ip,
                            "tcp_port": sess.tcp_port,
                            "status": new_st,
                            "status_changed": True,
                        },
                    )
                )
            return True

        if mtype == "chat":
            text = msg["text"]
            ts = msg.get("timestamp") or now_hhmmss()
            sender_name = msg.get("sender") or sess.name
            with self._lock:
                conv = self._ensure_conversation_unlocked(
                    sess.peer_key, sess.name, sess.ip, sess.tcp_port, sess.status
                )
                rec = ChatRecord(
                    kind="chat",
                    sender=sender_name,
                    text=text,
                    timestamp=ts,
                    outgoing=False,
                )
                conv.messages.append(rec)
                is_active = self._active_peer_key == sess.peer_key
                if not is_active:
                    conv.unread_count += 1
                unread = conv.unread_count

            self.events.put(
                P2PEvent(
                    P2P_EVENT_CHAT,
                    peer_key=sess.peer_key,
                    data={
                        "sender": sender_name,
                        "text": text,
                        "timestamp": ts,
                        "is_active": is_active,
                        "unread_count": unread,
                    },
                )
            )
            return True

        if mtype == "file_start":
            self._handle_file_start(sess, msg)
            return True

        if mtype == "file_end":
            self._handle_file_end(sess, msg)
            return True

        if mtype == "file_saved":
            return True

        if mtype == "error":
            self.events.put(
                P2PEvent(
                    P2P_EVENT_ERROR,
                    peer_key=sess.peer_key,
                    data={"message": f"[{sess.name}] {msg.get('message', '')}"},
                )
            )
            return True

        return True

    # ------------------------------------------------------------------
    # Truyền file P2P trực tiếp + Tiến độ % + Tự lưu `downloads/`
    # ------------------------------------------------------------------

    def _reserve_download_paths(self, raw_filename: str, file_id: str) -> Tuple[str, str, str]:
        """Tạo đường dẫn lưu chống ghi đè trong `downloads/` và file tạm `.part`."""
        clean_name = sanitize_filename(raw_filename)
        stem, ext = os.path.splitext(clean_name)

        with self._file_save_lock:
            os.makedirs(self.downloads_dir, exist_ok=True)
            candidate = clean_name
            counter = 1
            while True:
                final_path = os.path.join(self.downloads_dir, candidate)
                part_path = f"{final_path}.{file_id}.part"
                if not os.path.exists(final_path) and not os.path.exists(part_path):
                    # Tạo ngay file .part rỗng để giữ chỗ nguyên tử trên đĩa
                    with open(part_path, "wb"):
                        pass
                    return candidate, part_path, final_path
                candidate = f"{stem} ({counter}){ext}"
                counter += 1

    def _handle_file_start(self, sess: _PeerSession, msg: dict) -> None:
        file_id = msg["file_id"]
        raw_name = msg["filename"]
        expected_size = int(msg["size"])
        total_chunks = int(msg["total_chunks"])

        with sess.incoming_lock:
            if file_id in sess.incoming_files:
                raise ProtocolError(f"Trùng file_id đang nhận: {file_id}")
            if len(sess.incoming_files) >= MAX_PENDING_FILES_PER_PEER:
                raise ProtocolError("Vượt quá số lượng file nhận đồng thời tối đa trên 1 phiên")

        saved_name, part_path, final_path = self._reserve_download_paths(raw_name, file_id)
        handle = open(part_path, "wb")
        now = time.monotonic()
        transfer = _IncomingFileTransfer(
            file_id=file_id,
            filename=saved_name,
            expected_size=expected_size,
            total_chunks=total_chunks,
            part_path=part_path,
            final_path=final_path,
            handle=handle,
            started_at=now,
            last_updated=now,
        )
        with sess.incoming_lock:
            sess.incoming_files[file_id] = transfer

        pct = 100 if expected_size == 0 else 0
        transfer.last_reported_pct = pct
        self.events.put(
            P2PEvent(
                P2P_EVENT_FILE_PROGRESS,
                peer_key=sess.peer_key,
                data={
                    "file_id": file_id,
                    "filename": saved_name,
                    "direction": "recv",
                    "bytes_done": 0,
                    "total_bytes": expected_size,
                    "percent": pct,
                    "peer_name": sess.name,
                },
            )
        )

    def _handle_incoming_binary_chunk(self, sess: _PeerSession, payload: bytes) -> None:
        file_id, chunk_idx, chunk_data = decode_binary_chunk(payload)
        with sess.incoming_lock:
            transfer = sess.incoming_files.get(file_id)

        if transfer is None:
            raise ProtocolError(f"Nhận mảnh nhị phân cho file_id không tồn tại: {file_id}")

        if chunk_idx != transfer.next_chunk_index or chunk_idx >= transfer.total_chunks:
            self._abort_incoming_transfer(sess, file_id)
            raise ProtocolError(f"Thứ tự mảnh file '{transfer.filename}' không hợp lệ")

        if transfer.bytes_received + len(chunk_data) > transfer.expected_size:
            self._abort_incoming_transfer(sess, file_id)
            raise ProtocolError(f"Dữ liệu file '{transfer.filename}' vượt quá kích thước đã khai báo")

        try:
            transfer.handle.write(chunk_data)
        except OSError as err:
            self._abort_incoming_transfer(sess, file_id)
            raise ConnectionError(f"Không thể ghi vào downloads/: {err}") from err

        transfer.next_chunk_index += 1
        transfer.bytes_received += len(chunk_data)
        transfer.last_updated = time.monotonic()

        pct = (
            100
            if transfer.expected_size == 0
            else min(100, int(transfer.bytes_received * 100 // transfer.expected_size))
        )
        if pct != transfer.last_reported_pct and (
            pct == 100 or pct - transfer.last_reported_pct >= 2 or transfer.next_chunk_index == 1
        ):
            transfer.last_reported_pct = pct
            self.events.put(
                P2PEvent(
                    P2P_EVENT_FILE_PROGRESS,
                    peer_key=sess.peer_key,
                    data={
                        "file_id": file_id,
                        "filename": transfer.filename,
                        "direction": "recv",
                        "bytes_done": transfer.bytes_received,
                        "total_bytes": transfer.expected_size,
                        "percent": pct,
                        "peer_name": sess.name,
                    },
                )
            )

    def _handle_file_end(self, sess: _PeerSession, msg: dict) -> None:
        file_id = msg["file_id"]
        with sess.incoming_lock:
            transfer = sess.incoming_files.pop(file_id, None)

        if transfer is None:
            raise ProtocolError(f"Nhận file_end cho file_id không tồn tại: {file_id}")

        if (
            transfer.next_chunk_index != transfer.total_chunks
            or transfer.bytes_received != transfer.expected_size
        ):
            self._close_and_delete_part(transfer)
            raise ProtocolError(
                f"File '{transfer.filename}' thiếu dữ liệu "
                f"({transfer.bytes_received}/{transfer.expected_size} byte)."
            )

        try:
            transfer.handle.flush()
            transfer.handle.close()
            with self._file_save_lock:
                if os.path.exists(transfer.final_path):
                    stem, ext = os.path.splitext(transfer.filename)
                    idx = 1
                    while True:
                        alt_name = f"{stem} ({idx}){ext}"
                        alt_path = os.path.join(self.downloads_dir, alt_name)
                        if not os.path.exists(alt_path):
                            transfer.filename = alt_name
                            transfer.final_path = alt_path
                            break
                        idx += 1
                os.replace(transfer.part_path, transfer.final_path)
        except OSError as err:
            self._close_and_delete_part(transfer)
            raise ConnectionError(f"Lỗi hoàn tất lưu file '{transfer.filename}': {err}") from err

        if transfer.last_reported_pct < 100:
            self.events.put(
                P2PEvent(
                    P2P_EVENT_FILE_PROGRESS,
                    peer_key=sess.peer_key,
                    data={
                        "file_id": file_id,
                        "filename": transfer.filename,
                        "direction": "recv",
                        "bytes_done": transfer.expected_size,
                        "total_bytes": transfer.expected_size,
                        "percent": 100,
                        "peer_name": sess.name,
                    },
                )
            )

        ts = now_hhmmss()
        with self._lock:
            msg_id = self._next_local_msg_id
            self._next_local_msg_id += 1
            conv = self._ensure_conversation_unlocked(
                sess.peer_key, sess.name, sess.ip, sess.tcp_port, sess.status
            )
            rec = ChatRecord(
                kind="file",
                sender=sess.name,
                text=f"Đã nhận tệp: {transfer.filename}",
                timestamp=ts,
                outgoing=False,
                filename=transfer.filename,
                file_size=transfer.expected_size,
                saved_path=transfer.final_path,
            )
            conv.messages.append(rec)
            is_active = self._active_peer_key == sess.peer_key
            if not is_active:
                conv.unread_count += 1
            unread = conv.unread_count

        ack = encode_message(
            make_message(
                "file_saved",
                file_id=file_id,
                msg_id=msg_id,
                saved_name=transfer.filename,
                timestamp=ts,
            )
        )
        self._enqueue_session_frame(sess, ack)

        self.events.put(
            P2PEvent(
                P2P_EVENT_FILE_RECEIVED,
                peer_key=sess.peer_key,
                data={
                    "file_id": file_id,
                    "filename": transfer.filename,
                    "size": transfer.expected_size,
                    "saved_path": transfer.final_path,
                    "sender": sess.name,
                    "timestamp": ts,
                    "is_active": is_active,
                    "unread_count": unread,
                },
            )
        )

    def _file_send_worker(
        self,
        sess: _PeerSession,
        filepath: str,
        filename: str,
        total_size: int,
        file_id: str,
    ) -> None:
        total_chunks = (total_size + FILE_CHUNK_SIZE - 1) // FILE_CHUNK_SIZE
        try:
            start_pkt = encode_message(
                make_message(
                    "file_start",
                    file_id=file_id,
                    filename=filename,
                    size=total_size,
                    total_chunks=total_chunks,
                    sender=self.username,
                    timestamp=now_hhmmss(),
                )
            )
            if not self._send_frame_direct(sess, start_pkt):
                return

            self.events.put(
                P2PEvent(
                    P2P_EVENT_FILE_PROGRESS,
                    peer_key=sess.peer_key,
                    data={
                        "file_id": file_id,
                        "filename": filename,
                        "direction": "send",
                        "bytes_done": 0,
                        "total_bytes": total_size,
                        "percent": 100 if total_size == 0 else 0,
                        "peer_name": sess.name,
                    },
                )
            )

            bytes_sent = 0
            last_pct = 0
            with open(filepath, "rb") as f:
                for chunk_idx in range(total_chunks):
                    chunk = f.read(FILE_CHUNK_SIZE)
                    if not chunk:
                        raise ValueError("Tệp nguồn bị thay đổi kích thước trong lúc đang gửi.")
                    frame = encode_binary_chunk(file_id, chunk_idx, chunk)
                    if not self._send_frame_direct(sess, frame):
                        return
                    bytes_sent += len(chunk)
                    pct = min(100, int(bytes_sent * 100 // total_size)) if total_size > 0 else 100
                    if pct != last_pct and (pct == 100 or pct - last_pct >= 2 or chunk_idx == 0):
                        last_pct = pct
                        self.events.put(
                            P2PEvent(
                                P2P_EVENT_FILE_PROGRESS,
                                peer_key=sess.peer_key,
                                data={
                                    "file_id": file_id,
                                    "filename": filename,
                                    "direction": "send",
                                    "bytes_done": bytes_sent,
                                    "total_bytes": total_size,
                                    "percent": pct,
                                    "peer_name": sess.name,
                                },
                            )
                        )

            end_pkt = encode_message(make_message("file_end", file_id=file_id))
            if not self._send_frame_direct(sess, end_pkt):
                return

            ts = now_hhmmss()
            with self._lock:
                conv = self._ensure_conversation_unlocked(
                    sess.peer_key, sess.name, sess.ip, sess.tcp_port, sess.status
                )
                conv.messages.append(
                    ChatRecord(
                        kind="file",
                        sender=self.username,
                        text=f"Đã gửi tệp: {filename}",
                        timestamp=ts,
                        outgoing=True,
                        filename=filename,
                        file_size=total_size,
                        saved_path=filepath,
                    )
                )

            self.events.put(
                P2PEvent(
                    P2P_EVENT_FILE_SENT,
                    peer_key=sess.peer_key,
                    data={
                        "file_id": file_id,
                        "filename": filename,
                        "size": total_size,
                        "source_path": filepath,
                        "peer_name": sess.name,
                        "timestamp": ts,
                    },
                )
            )
        except Exception as err:
            self.events.put(
                P2PEvent(
                    P2P_EVENT_ERROR,
                    peer_key=sess.peer_key,
                    data={"message": f"Không thể gửi tệp '{filename}': {err}"},
                )
            )

    def _abort_incoming_transfer(self, sess: _PeerSession, file_id: str) -> None:
        with sess.incoming_lock:
            transfer = sess.incoming_files.pop(file_id, None)
        if transfer is not None:
            self._close_and_delete_part(transfer)

    def _cleanup_stale_incoming_transfers(self) -> None:
        now = time.monotonic()
        with self._lock:
            sessions = list(self._sessions.values())
        for sess in sessions:
            expired: List[_IncomingFileTransfer] = []
            with sess.incoming_lock:
                for fid, tr in list(sess.incoming_files.items()):
                    if now - tr.last_updated > INCOMING_FILE_TTL_SEC:
                        expired.append(tr)
                        del sess.incoming_files[fid]
            for tr in expired:
                self._close_and_delete_part(tr)
                self.events.put(
                    P2PEvent(
                        P2P_EVENT_ERROR,
                        peer_key=sess.peer_key,
                        data={
                            "message": (
                                f"Đã hủy tệp '{tr.filename}' nhận dở từ {sess.name} "
                                "do quá thời gian chờ và đã xóa file tạm."
                            )
                        },
                    )
                )

    @staticmethod
    def _close_and_delete_part(transfer: _IncomingFileTransfer) -> None:
        try:
            transfer.handle.close()
        except OSError:
            pass
        try:
            if os.path.exists(transfer.part_path):
                os.remove(transfer.part_path)
        except OSError:
            pass

    def _handle_session_lost(self, sess: _PeerSession, reason: str) -> None:
        if sess.closed.is_set():
            return

        is_current = False
        with self._lock:
            if self._sessions.get(sess.peer_key) is sess:
                del self._sessions[sess.peer_key]
                is_current = True
                conv = self._conversations.get(sess.peer_key)
                if conv is not None:
                    conv.connected = False

        self._teardown_session(sess, emit_event=is_current, reason=reason)

    def _teardown_session(
        self, sess: _PeerSession, emit_event: bool = True, reason: str = ""
    ) -> None:
        sess.closed.set()
        try:
            sess.outgoing.put_nowait(None)
        except queue.Full:
            pass

        with sess.incoming_lock:
            aborted = list(sess.incoming_files.values())
            sess.incoming_files.clear()

        for tr in aborted:
            self._close_and_delete_part(tr)
            if emit_event:
                self.events.put(
                    P2PEvent(
                        P2P_EVENT_ERROR,
                        peer_key=sess.peer_key,
                        data={
                            "message": (
                                f"Mất kết nối khi đang nhận '{tr.filename}' "
                                f"({tr.bytes_received:,}/{tr.expected_size:,} byte). Đã xóa file dở."
                            )
                        },
                    )
                )

        self._close_socket_quietly(sess.sock)

        if emit_event:
            self.events.put(
                P2PEvent(
                    P2P_EVENT_DISCONNECTED,
                    peer_key=sess.peer_key,
                    data={"name": sess.name, "reason": reason},
                )
            )

    @staticmethod
    def _close_socket_quietly(sock: socket.socket) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass
