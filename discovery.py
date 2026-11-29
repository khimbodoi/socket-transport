"""Module khám phá Peer qua UDP Broadcast và quản lý trạng thái hiện diện LAN (Mục 3.1 & 3.2).

Chức năng chính:
- Phát gói UDP Broadcast hiện diện định kỳ mỗi 3 giây (và phát tức thời khi đổi online/away hoặc thoát).
- Lắng nghe gói UDP từ các peer khác trong LAN (cả broadcast LAN thật lẫn loopback 127.255.255.255 khi test nhiều cửa sổ trên 1 máy).
- Quản lý bảng Peer an toàn đa luồng gồm: peer_id, name, ip, tcp_port, status (online/away), last_seen.
- Tự động loại bỏ peer nếu quá 10 giây không nhận được tín hiệu, đồng thời phát sự kiện thông báo online / offline / đổi trạng thái.
"""

from dataclasses import dataclass
import ipaddress
import json
import queue
import socket
import threading
import time
from typing import Dict, Iterable, List, Optional, Tuple
import uuid

from protocol import MAX_USERNAME_BYTES, VALID_PEER_STATUSES

DEFAULT_UDP_PORT = 50000
DEFAULT_BROADCAST_INTERVAL = 3.0
DEFAULT_PEER_TIMEOUT = 10.0
UDP_MAGIC = "LANCHAT_UDP_V1"

DISC_EVENT_PEER_ONLINE = "PEER_ONLINE"
DISC_EVENT_PEER_OFFLINE = "PEER_OFFLINE"
DISC_EVENT_PEER_UPDATED = "PEER_UPDATED"


def detect_local_lan_ip() -> str:
    """Tìm địa chỉ IPv4 LAN chính của máy (không gửi gói tin thật ra Internet)."""
    probe: Optional[socket.socket] = None
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("10.255.255.255", 1))
        ip = probe.getsockname()[0]
        if ip and not ip.startswith("127.") and ip != "0.0.0.0":
            return ip
    except OSError:
        pass
    finally:
        if probe is not None:
            try:
                probe.close()
            except OSError:
                pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            candidate = info[4][0]
            if candidate and not candidate.startswith("127.") and candidate != "0.0.0.0":
                return candidate
    except OSError:
        pass
    return "127.0.0.1"


def build_default_broadcast_targets(lan_ip: str) -> List[str]:
    """Tạo danh sách địa chỉ broadcast gồm cả LAN và loopback để chạy tốt cả 1 máy lẫn nhiều máy."""
    targets = ["127.255.255.255", "255.255.255.255"]
    if lan_ip and not lan_ip.startswith("127.") and lan_ip != "0.0.0.0":
        try:
            net = ipaddress.IPv4Network(f"{lan_ip}/24", strict=False)
            subnet_bcast = str(net.broadcast_address)
            if subnet_bcast not in targets:
                targets.insert(1, subnet_bcast)
        except ValueError:
            pass
    return targets


@dataclass(frozen=True)
class PeerInfo:
    """Thông tin một peer đang hoạt động trên mạng LAN."""

    peer_id: str
    name: str
    ip: str
    tcp_port: int
    status: str
    last_seen: float

    @property
    def endpoint(self) -> str:
        return f"{self.ip}:{self.tcp_port}"


@dataclass
class DiscoveryEvent:
    """Sự kiện khám phá mạng đẩy sang tầng ứng dụng / GUI."""

    type: str
    peer: PeerInfo
    reason: str = ""


class PeerDiscovery:
    """Bộ phát và lắng nghe UDP Broadcast khám phá peer P2P trên LAN."""

    def __init__(
        self,
        username: str,
        tcp_port: int,
        udp_port: int = DEFAULT_UDP_PORT,
        peer_id: Optional[str] = None,
        initial_status: str = "online",
        broadcast_interval: float = DEFAULT_BROADCAST_INTERVAL,
        peer_timeout: float = DEFAULT_PEER_TIMEOUT,
        broadcast_targets: Optional[Iterable[str]] = None,
        advertise_ip: Optional[str] = None,
        event_queue: Optional["queue.Queue[DiscoveryEvent]"] = None,
    ) -> None:
        clean_name = username.strip()
        if not clean_name:
            raise ValueError("Tên hiển thị không được để trống")
        if len(clean_name.encode("utf-8")) > MAX_USERNAME_BYTES:
            raise ValueError(f"Tên hiển thị vượt quá {MAX_USERNAME_BYTES} byte UTF-8")
        if not (1 <= int(tcp_port) <= 65535):
            raise ValueError("tcp_port phải từ 1 đến 65535")
        if not (1 <= int(udp_port) <= 65535):
            raise ValueError("udp_port phải từ 1 đến 65535")
        if initial_status not in VALID_PEER_STATUSES:
            raise ValueError("Trạng thái ban đầu phải là 'online' hoặc 'away'")

        self.peer_id = (peer_id or uuid.uuid4().hex[:16]).strip()
        self.username = clean_name
        self.tcp_port = int(tcp_port)
        self.udp_port = int(udp_port)
        self.broadcast_interval = max(0.05, float(broadcast_interval))
        self.peer_timeout = max(0.2, float(peer_timeout))
        self.local_ip = (advertise_ip or "").strip() or detect_local_lan_ip()

        if broadcast_targets is not None:
            self._targets = list(dict.fromkeys(str(t).strip() for t in broadcast_targets if str(t).strip()))
            if not advertise_ip and all(t.startswith("127.") for t in self._targets):
                self.local_ip = "127.0.0.1"
        else:
            self._targets = build_default_broadcast_targets(self.local_ip)

        self.events: "queue.Queue[DiscoveryEvent]" = (
            event_queue if event_queue is not None else queue.Queue()
        )

        self._lock = threading.Lock()
        self._status = initial_status
        self._peers: Dict[str, PeerInfo] = {}
        self._running = False
        self._stop_event = threading.Event()
        self._wakeup_event = threading.Event()

        self._recv_sock: Optional[socket.socket] = None
        self._send_sock: Optional[socket.socket] = None
        self._threads: List[threading.Thread] = []

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    def start(self) -> None:
        """Khởi động socket UDP và 3 luồng: Broadcaster (3s), Listener và Reaper (10s)."""
        with self._lock:
            if self._running:
                return
            self._stop_event.clear()
            self._wakeup_event.clear()

            recv_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            recv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            reuse_port = getattr(socket, "SO_REUSEPORT", None)
            if reuse_port is not None:
                try:
                    recv_sock.setsockopt(socket.SOL_SOCKET, reuse_port, 1)
                except OSError:
                    pass
            recv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            recv_sock.settimeout(0.3)
            recv_sock.bind(("", self.udp_port))

            send_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            send_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            bound_local = False
            if self.local_ip and not self.local_ip.startswith("127.") and self.local_ip != "0.0.0.0":
                try:
                    send_sock.bind((self.local_ip, 0))
                    bound_local = True
                except OSError:
                    pass
            if not bound_local:
                send_sock.bind(("", 0))

            self._recv_sock = recv_sock
            self._send_sock = send_sock
            self._running = True

            bcast_thread = threading.Thread(
                target=self._broadcast_loop, name="udp-presence-broadcaster", daemon=True
            )
            listen_thread = threading.Thread(
                target=self._listen_loop, name="udp-presence-listener", daemon=True
            )
            reap_thread = threading.Thread(
                target=self._reaper_loop, name="udp-peer-reaper", daemon=True
            )
            self._threads = [bcast_thread, listen_thread, reap_thread]

        for t in self._threads:
            t.start()

    def stop(self, send_goodbye: bool = True) -> None:
        """Dừng khám phá UDP, phát gói tạm biệt (tùy chọn) để các peer cập nhật offline ngay."""
        with self._lock:
            if not self._running:
                return
            self._running = False
            send_sock = self._send_sock
            recv_sock = self._recv_sock

        if send_goodbye and send_sock is not None:
            self._send_packet_once(send_sock, event_kind="bye")

        self._stop_event.set()
        self._wakeup_event.set()

        for sock in (recv_sock, send_sock):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

        for t in self._threads:
            if t.is_alive() and t is not threading.current_thread():
                t.join(timeout=1.5)

        with self._lock:
            self._recv_sock = None
            self._send_sock = None
            self._threads.clear()

    def set_status(self, new_status: str) -> None:
        """Đổi trạng thái 'online' / 'away' và phát quảng bá UDP ngay lập tức."""
        cleaned = new_status.strip().lower()
        if cleaned not in VALID_PEER_STATUSES:
            raise ValueError("Trạng thái chỉ nhận 'online' hoặc 'away'")
        with self._lock:
            self._status = cleaned
            running = self._running
        if running:
            self._wakeup_event.set()

    def broadcast_now(self) -> None:
        """Kích hoạt phát hiện diện UDP ngay lập tức."""
        self._wakeup_event.set()

    def get_peers(self) -> List[PeerInfo]:
        """Lấy danh sách các peer đang hoạt động (đã sắp xếp ổn định theo tên & endpoint)."""
        with self._lock:
            peers = list(self._peers.values())
        peers.sort(key=lambda p: (p.name.lower(), p.ip, p.tcp_port))
        return peers

    def get_peer_by_id(self, peer_id: str) -> Optional[PeerInfo]:
        with self._lock:
            return self._peers.get(peer_id)

    def find_peer(self, query: str) -> Tuple[Optional[PeerInfo], str]:
        """Tìm peer theo STT (1..N), peer_id, 'ip:port', hoặc tên hiển thị.

        Trả về `(PeerInfo, "")` nếu tìm thấy duy nhất, hoặc `(None, thông_báo_lỗi)`.
        """
        q = query.strip()
        peers = self.get_peers()
        if not peers:
            return None, "Chưa phát hiện peer nào đang online trong mạng LAN."
        if not q:
            return None, "Vui lòng chỉ rõ tên peer, STT hoặc IP:Port (ví dụ: /chat 1 hoặc /chat An)."

        if q.isdigit():
            idx = int(q) - 1
            if 0 <= idx < len(peers):
                return peers[idx], ""

        for p in peers:
            if p.peer_id == q or p.endpoint == q:
                return p, ""

        exact = [p for p in peers if p.name.lower() == q.lower()]
        if len(exact) == 1:
            return exact[0], ""
        if len(exact) > 1:
            endpoints = ", ".join(p.endpoint for p in exact)
            return (
                None,
                f"Có {len(exact)} peer trùng tên '{q}' ({endpoints}). Hãy chọn theo IP:Port hoặc STT trong /list.",
            )

        partial = [p for p in peers if q.lower() in p.name.lower()]
        if len(partial) == 1:
            return partial[0], ""
        if len(partial) > 1:
            choices = ", ".join(f"{p.name} ({p.endpoint})" for p in partial)
            return None, f"Nhiều peer khớp '{q}': {choices}. Hãy gõ rõ hơn hoặc dùng IP:Port."

        return None, f"Không tìm thấy peer '{q}'. Gõ /list để xem danh sách hiện tại."

    def format_display_names(self) -> Dict[str, str]:
        """Trả về ánh xạ peer_id -> nhãn hiển thị (tự động kèm IP:Port nếu trùng tên)."""
        peers = self.get_peers()
        counts: Dict[str, int] = {}
        for p in peers:
            key = p.name.lower()
            counts[key] = counts.get(key, 0) + 1
        result: Dict[str, str] = {}
        for p in peers:
            if counts.get(p.name.lower(), 0) > 1:
                result[p.peer_id] = f"{p.name} ({p.ip}:{p.tcp_port})"
            else:
                result[p.peer_id] = p.name
        return result

    def _encode_presence_packet(self, event_kind: str = "presence") -> bytes:
        with self._lock:
            payload = {
                "magic": UDP_MAGIC,
                "event": event_kind,
                "peer_id": self.peer_id,
                "name": self.username,
                "tcp_port": self.tcp_port,
                "status": self._status,
                "lan_ip": self.local_ip,
            }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def _send_packet_once(self, send_sock: socket.socket, event_kind: str = "presence") -> None:
        raw = self._encode_presence_packet(event_kind=event_kind)
        for target in self._targets:
            try:
                send_sock.sendto(raw, (target, self.udp_port))
            except OSError:
                continue

    def _broadcast_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                send_sock = self._send_sock
                running = self._running
            if not running or send_sock is None:
                break

            self._send_packet_once(send_sock, event_kind="presence")
            self._wakeup_event.wait(timeout=self.broadcast_interval)
            self._wakeup_event.clear()

    def _listen_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                recv_sock = self._recv_sock
                running = self._running
            if not running or recv_sock is None:
                break

            try:
                raw, addr = recv_sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                if self._stop_event.is_set():
                    break
                continue

            sender_ip = addr[0]
            self._handle_datagram(raw, sender_ip)

    def _same_subnet24(self, ip_a: str, ip_b: str) -> bool:
        try:
            net_a = ipaddress.IPv4Network(f"{ip_a}/24", strict=False)
            net_b = ipaddress.IPv4Network(f"{ip_b}/24", strict=False)
            return net_a.network_address == net_b.network_address
        except ValueError:
            return False

    def _select_stable_ip(self, existing_ip: Optional[str], candidate_ip: str) -> str:
        """Giữ ổn định IP trên máy có nhiều card mạng (Wi-Fi + VPN/WSL), ưu tiên cùng dải LAN."""
        if not existing_ip or existing_ip == candidate_ip:
            return candidate_ip
        if existing_ip.startswith("127.") and not candidate_ip.startswith("127."):
            return candidate_ip
        if candidate_ip.startswith("127.") and not existing_ip.startswith("127."):
            return existing_ip
        if (
            self.local_ip
            and not self.local_ip.startswith("127.")
            and self._same_subnet24(candidate_ip, self.local_ip)
            and not self._same_subnet24(existing_ip, self.local_ip)
        ):
            return candidate_ip
        # Giữ nguyên IP hiện tại của peer để tránh nhảy qua lại giữa 2 card mạng mỗi nhịp 3s
        return existing_ip

    def _handle_datagram(self, raw: bytes, sender_ip: str) -> None:
        parsed = self._parse_datagram(raw, sender_ip, self.local_ip)
        if parsed is None:
            return

        event_kind, peer_id, name, resolved_ip, tcp_port, status = parsed
        if peer_id == self.peer_id:
            return
        if tcp_port == self.tcp_port and resolved_ip in ("127.0.0.1", self.local_ip):
            return

        now = time.monotonic()
        emitted: Optional[DiscoveryEvent] = None

        with self._lock:
            existing = self._peers.get(peer_id)
            if event_kind == "bye":
                if existing is not None:
                    del self._peers[peer_id]
                    emitted = DiscoveryEvent(
                        DISC_EVENT_PEER_OFFLINE, existing, reason="bye"
                    )
            else:
                final_ip = self._select_stable_ip(
                    existing.ip if existing is not None else None, resolved_ip
                )

                updated = PeerInfo(
                    peer_id=peer_id,
                    name=name,
                    ip=final_ip,
                    tcp_port=tcp_port,
                    status=status,
                    last_seen=now,
                )
                self._peers[peer_id] = updated

                if existing is None:
                    emitted = DiscoveryEvent(
                        DISC_EVENT_PEER_ONLINE, updated, reason="discovered"
                    )
                elif existing.status != updated.status:
                    emitted = DiscoveryEvent(
                        DISC_EVENT_PEER_UPDATED, updated, reason="status"
                    )
                elif (
                    existing.name != updated.name
                    or existing.ip != updated.ip
                    or existing.tcp_port != updated.tcp_port
                ):
                    emitted = DiscoveryEvent(
                        DISC_EVENT_PEER_UPDATED, updated, reason="metadata"
                    )

        if emitted is not None:
            self.events.put(emitted)

    @staticmethod
    def _parse_datagram(
        raw: bytes, sender_ip: str, local_lan_ip: str = ""
    ) -> Optional[Tuple[str, str, str, str, int, str]]:
        """Giải mã gói UDP JSON chuẩn hoặc định dạng chuỗi demo 'HELLO|name|port|status'."""
        if not raw or len(raw) > 2048:
            return None
        try:
            text = raw.decode("utf-8").strip()
        except UnicodeDecodeError:
            return None

        norm_sender = "127.0.0.1" if sender_ip.startswith("127.") else sender_ip

        if text.startswith("{"):
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                return None
            if not isinstance(obj, dict) or obj.get("magic") != UDP_MAGIC:
                return None

            event_kind = str(obj.get("event", "presence")).strip().lower()
            if event_kind not in ("presence", "bye"):
                return None

            name = str(obj.get("name", "")).strip()
            if not name or len(name.encode("utf-8")) > MAX_USERNAME_BYTES:
                return None

            tport = obj.get("tcp_port")
            if isinstance(tport, bool) or not isinstance(tport, int) or not (1 <= tport <= 65535):
                return None

            status = str(obj.get("status", "online")).strip().lower()
            if status not in VALID_PEER_STATUSES:
                status = "online"

            lan_hint = str(obj.get("lan_ip", "")).strip()
            resolved_ip = norm_sender
            if lan_hint == "127.0.0.1":
                resolved_ip = "127.0.0.1"
            elif lan_hint and not lan_hint.startswith("127."):
                try:
                    ipaddress.IPv4Address(lan_hint)
                    if resolved_ip == "127.0.0.1":
                        resolved_ip = lan_hint
                    elif local_lan_ip and not local_lan_ip.startswith("127."):
                        # Nếu gói đi vòng qua card ảo (vd 172.16.x.x) nhưng lan_hint cùng dải Wi-Fi/LAN thật thì chọn lan_hint
                        net_local = ipaddress.IPv4Network(f"{local_lan_ip}/24", strict=False)
                        net_hint = ipaddress.IPv4Network(f"{lan_hint}/24", strict=False)
                        net_sender = ipaddress.IPv4Network(f"{resolved_ip}/24", strict=False)
                        if (
                            net_hint.network_address == net_local.network_address
                            and net_sender.network_address != net_local.network_address
                        ):
                            resolved_ip = lan_hint
                except ValueError:
                    pass

            peer_id = str(obj.get("peer_id", "")).strip() or f"{resolved_ip}:{tport}"
            if len(peer_id.encode("utf-8")) > 64:
                return None

            return event_kind, peer_id, name, resolved_ip, tport, status

        # Tương thích thêm với gói dạng chuỗi đơn giản: HELLO|Name|5001|online hoặc BYE|Name|5001
        parts = text.split("|")
        if len(parts) >= 3 and parts[0].upper() in ("HELLO", "BYE"):
            kind = "bye" if parts[0].upper() == "BYE" else "presence"
            name = parts[1].strip()
            if not name or len(name.encode("utf-8")) > MAX_USERNAME_BYTES:
                return None
            try:
                tport = int(parts[2].strip())
            except ValueError:
                return None
            if not (1 <= tport <= 65535):
                return None
            status = parts[3].strip().lower() if len(parts) >= 4 else "online"
            if status not in VALID_PEER_STATUSES:
                status = "online"
            peer_id = f"{norm_sender}:{tport}"
            return kind, peer_id, name, norm_sender, tport, status

        return None

    def _reaper_loop(self) -> None:
        check_interval = min(0.5, max(0.05, self.peer_timeout / 4.0))
        while not self._stop_event.wait(timeout=check_interval):
            now = time.monotonic()
            expired: List[PeerInfo] = []
            with self._lock:
                for pid, info in list(self._peers.items()):
                    if now - info.last_seen > self.peer_timeout:
                        expired.append(info)
                        del self._peers[pid]
            for info in expired:
                self.events.put(
                    DiscoveryEvent(DISC_EVENT_PEER_OFFLINE, info, reason="timeout")
                )
