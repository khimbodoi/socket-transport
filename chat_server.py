"""Server Chat đa luồng: Phòng Public/Private + Duyệt/Kick thành viên + File nhị phân + SQLite + Thu hồi tin.

Các cơ chế quản trị phòng:
- Phòng có 2 chế độ: Công khai (Public) và Riêng tư (Private) do người tạo phòng (Admin) chọn.
- Phòng Private (hoặc người từng bị kick): muốn vào phải gửi yêu cầu (`join_request`) và chờ Admin duyệt (`approve_join`).
- Admin có quyền `kick_member` để mời thành viên không mong muốn ra khỏi phòng và `delete_room` để giải tán phòng.
- Mọi thành viên có thể kiểm tra danh sách thành viên & trạng thái online của phòng (`get_members` / `///`).

Chạy server:
    py chat_server.py
    py chat_server.py --host 0.0.0.0 --port 65432
"""

import argparse
from dataclasses import dataclass, field
from datetime import datetime
import socket
import threading
from typing import Dict, List, Optional, Sequence, Tuple
import uuid

from protocol import (
    FILE_CHUNK_SIZE,
    MAX_FILE_SIZE,
    ProtocolError,
    decode_binary_chunk,
    decode_message,
    encode_binary_chunk,
    encode_message,
    is_binary_frame,
    make_message,
    normalize_room_name,
)
from storage import DEFAULT_DB_PATH, LOBBY_ROOM, ChatStorage
from transport import recv_msg, send_msg

DEFAULT_ROOM = LOBBY_ROOM
HISTORY_REPLAY_LIMIT = 40


def now_hhmmss() -> str:
    return datetime.now().strftime("%H:%M:%S")


def valid_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError("Port phải là số nguyên") from err
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("Port phải nằm trong khoảng 1 đến 65535")
    return port


@dataclass
class IncomingFileState:
    file_id: str
    filename: str
    expected_size: int
    total_chunks: int
    room: str
    room_id: Optional[int] = None
    chunks: Dict[int, bytes] = field(default_factory=dict)
    received_bytes: int = 0


@dataclass
class ClientSession:
    sock: socket.socket
    addr: Tuple[str, int]
    username: str
    room: str = DEFAULT_ROOM
    room_id: Optional[int] = None
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    welcomed: bool = False
    incoming_files: Dict[str, IncomingFileState] = field(default_factory=dict)


class ChatRoomServer:
    """TCP Chat Server hỗ trợ phòng Public/Private, duyệt/kick thành viên, gửi file nhị phân, SQLite & thu hồi tin."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 65432,
        db_path: str = DEFAULT_DB_PATH,
        quiet: bool = False,
    ) -> None:
        self.host = host
        self.port = port
        self.quiet = quiet
        self.storage = ChatStorage(db_path=db_path)
        self._server_sock: Optional[socket.socket] = None
        self._clients: Dict[socket.socket, ClientSession] = {}
        self._lock = threading.Lock()
        self._running = False

    def _log(self, text: str) -> None:
        if not self.quiet:
            print(f"[{now_hhmmss()}] {text}", flush=True)

    def bind_and_listen(self) -> Tuple[str, int]:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen()
        self._server_sock = srv
        self._running = True
        actual_addr = srv.getsockname()
        self.port = actual_addr[1]
        return actual_addr

    def serve_forever(self) -> None:
        if self._server_sock is None:
            self.bind_and_listen()

        assert self._server_sock is not None
        rooms_str = ", ".join(f"#{r}" for r in self.storage.list_rooms())
        self._log(f"[READY] Chat Server lắng nghe tại {self.host}:{self.port}")
        self._log(f"[SQLITE] Đã kết nối DB ({self.storage.db_path}) | Phòng hiện có: {rooms_str}")

        while self._running:
            try:
                conn, addr = self._server_sock.accept()
            except OSError:
                break

            conn.settimeout(None)
            session = ClientSession(
                sock=conn,
                addr=addr,
                username=f"{addr[0]}:{addr[1]}",
                room=DEFAULT_ROOM,
            )
            with self._lock:
                self._clients[conn] = session

            self._log(f"[CONNECT] {addr[0]}:{addr[1]} đã mở kết nối TCP")
            worker = threading.Thread(
                target=self._handle_client,
                args=(session,),
                daemon=True,
            )
            worker.start()

    def stop(self) -> None:
        self._running = False
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass

        with self._lock:
            sessions = list(self._clients.values())
            self._clients.clear()

        for session in sessions:
            self._close_socket(session.sock)

        self.storage.close()

    def _send_raw_to(self, session: ClientSession, raw_frame: bytes) -> bool:
        try:
            with session.send_lock:
                send_msg(session.sock, raw_frame)
            return True
        except OSError:
            return False

    def _send_to(self, session: ClientSession, message: dict) -> bool:
        return self._send_raw_to(session, encode_message(message))

    def _find_session_by_username(self, username: str) -> Optional[ClientSession]:
        clean = username.strip()
        with self._lock:
            for s in self._clients.values():
                if s.welcomed and s.username == clean:
                    return s
        return None

    def _room_sessions(
        self, room: str, exclude_sock: Optional[socket.socket] = None
    ) -> List[ClientSession]:
        with self._lock:
            return [
                s
                for sock, s in self._clients.items()
                if s.welcomed and s.room == room and sock is not exclude_sock
            ]

    def _broadcast_room_json(
        self, room: str, message: dict, exclude_sock: Optional[socket.socket] = None
    ) -> int:
        payload = encode_message(message)
        targets = self._room_sessions(room, exclude_sock=exclude_sock)
        sent = 0
        for target in targets:
            if self._send_raw_to(target, payload):
                sent += 1
        return sent

    def _send_room_list_to(self, session: ClientSession) -> None:
        info = self.storage.list_rooms_for_user(session.username)
        self._send_to(
            session,
            make_message(
                "room_list",
                rooms=list(info["rooms"]),
                current_room=session.room,
                owners=dict(info["owners"]),
                private_rooms=list(info["private_rooms"]),
                joined_rooms=list(info["joined_rooms"]),
            ),
        )

    def _sync_room_list_all(self) -> None:
        with self._lock:
            welcomed_sessions = [s for s in self._clients.values() if s.welcomed]
        for target in welcomed_sessions:
            self._send_room_list_to(target)

    def _send_member_list_to(self, session: ClientSession, raw_room: str) -> None:
        norm_room = normalize_room_name(raw_room) or session.room
        info = self.storage.get_room_info_and_members(norm_room)
        if info is None:
            self._send_to(
                session,
                make_message(
                    "error", code="ROOM_NOT_FOUND", message=f"Phòng #{norm_room} không tồn tại."
                ),
            )
            return

        owner = str(info["owner"])
        is_priv = bool(info["is_private"])
        stored_members = list(info["members"])

        # Nếu là phòng Private mà người hỏi chưa phải thành viên -> từ chối tiết lộ danh sách nội bộ
        if is_priv and session.username != owner and session.username not in stored_members:
            self._send_to(
                session,
                make_message(
                    "error",
                    code="PRIVATE_ROOM",
                    message=f"Bạn cần là thành viên của phòng riêng tư #{norm_room} để xem danh sách thành viên.",
                ),
            )
            return

        online_in_room = [s.username for s in self._room_sessions(norm_room)]
        merged_members: List[str] = []
        for u in ([owner] if owner else []) + online_in_room + stored_members:
            if u and u not in merged_members:
                merged_members.append(u)
        if not merged_members:
            merged_members = [session.username]

        pending = list(info["pending_requests"]) if session.username == owner else []
        self._send_to(
            session,
            make_message(
                "member_list",
                room=norm_room,
                owner=owner,
                is_private=is_priv,
                members=merged_members,
                online_members=online_in_room,
                pending_requests=pending,
            ),
        )

    def _stream_file_to_sessions(
        self,
        targets: Sequence[ClientSession],
        filename: str,
        file_bytes: bytes,
        sender: str,
        room: str,
        timestamp: str,
        msg_id: int,
        is_history: bool = False,
    ) -> int:
        if not targets:
            return 0

        transfer_id = uuid.uuid4().hex[:12]
        chunks = [
            file_bytes[i : i + FILE_CHUNK_SIZE]
            for i in range(0, len(file_bytes), FILE_CHUNK_SIZE)
        ]
        start_raw = encode_message(
            make_message(
                "file_start",
                file_id=transfer_id,
                filename=filename,
                size=len(file_bytes),
                total_chunks=len(chunks),
                sender=sender,
                room=room,
                timestamp=timestamp,
                history=is_history,
                msg_id=msg_id,
            )
        )
        chunk_frames = [
            encode_binary_chunk(transfer_id, idx, chunk)
            for idx, chunk in enumerate(chunks)
        ]
        end_raw = encode_message(make_message("file_end", file_id=transfer_id))

        delivered = 0
        for target in targets:
            ok = self._send_raw_to(target, start_raw)
            if ok:
                for frame in chunk_frames:
                    if not self._send_raw_to(target, frame):
                        ok = False
                        break
            if ok and self._send_raw_to(target, end_raw):
                delivered += 1
        return delivered

    def _validate_file_metadata_budget(
        self,
        file_id: str,
        filename: str,
        size: int,
        total_chunks: int,
        sender: str,
        room: str,
    ) -> None:
        """Kiểm tra trước các phản hồi mở rộng file_start (gồm history=True) và file_saved nằm trong MAX_SIZE (D08)."""
        encode_message(
            make_message(
                "file_start",
                file_id="0" * 12,
                filename=filename,
                size=size,
                total_chunks=total_chunks,
                sender=sender,
                room=room,
                timestamp="23:59:59",
                history=True,
                msg_id=2**63 - 1,
            )
        )
        encode_message(
            make_message(
                "file_saved",
                file_id=file_id,
                msg_id=2**63 - 1,
                room=room,
                timestamp="23:59:59",
            )
        )

    def _set_session_room(
        self,
        session: ClientSession,
        room: str,
        room_id: Optional[int] = None,
        clear_room_transfers: Optional[str] = None,
    ) -> None:
        resolved_id = room_id if room_id is not None else self.storage.get_room_id(room)
        with self._lock:
            session.room = room
            session.room_id = resolved_id
            if clear_room_transfers is not None:
                stale = [
                    fid
                    for fid, st in session.incoming_files.items()
                    if st.room == clear_room_transfers
                ]
                for fid in stale:
                    session.incoming_files.pop(fid, None)

    def _replay_room_history(self, session: ClientSession, room: str) -> int:
        history = self.storage.get_recent_history(room, limit=HISTORY_REPLAY_LIMIT)
        replayed = 0
        for item in history:
            mid = int(item["id"])
            # Kiểm tra lại trạng thái thu hồi mới nhất trong DB để giảm cửa sổ tranh chấp D06
            is_recalled = bool(item.get("recalled")) or self.storage.is_message_recalled(mid)
            try:
                if is_recalled:
                    self._send_to(
                        session,
                        make_message(
                            "chat",
                            text="",
                            sender=str(item["sender"]),
                            room=room,
                            timestamp=str(item["timestamp"]),
                            history=True,
                            msg_id=mid,
                            recalled=True,
                        ),
                    )
                elif item["msg_type"] == "chat":
                    self._send_to(
                        session,
                        make_message(
                            "chat",
                            text=str(item["content"]),
                            sender=str(item["sender"]),
                            room=room,
                            timestamp=str(item["timestamp"]),
                            history=True,
                            msg_id=mid,
                        ),
                    )
                elif item["msg_type"] == "file" and isinstance(item["file_data"], bytes):
                    self._stream_file_to_sessions(
                        targets=[session],
                        filename=str(item["content"]),
                        file_bytes=item["file_data"],
                        sender=str(item["sender"]),
                        room=room,
                        timestamp=str(item["timestamp"]),
                        msg_id=mid,
                        is_history=True,
                    )
                replayed += 1
            except ProtocolError as err:
                # Bản ghi lịch sử cũ không hợp lệ/quá khổ không được làm đứt toàn bộ phiên phát lại (D08)
                self._log(
                    f"[HISTORY SKIP #{room} id={mid}] Bỏ qua bản ghi không hợp lệ khi phát lại: {err}"
                )
        return replayed

    def _enter_room(
        self,
        session: ClientSession,
        requested_room: str,
        is_private: bool = False,
        initial: bool = False,
    ) -> None:
        res = self.storage.try_enter_or_create_room(
            requested_room, username=session.username, is_private=is_private
        )

        # Trường hợp phòng Private (hoặc từng bị kick) -> Gửi yêu cầu tới Admin và giữ nguyên phòng hiện tại
        if res["status"] == "pending_approval":
            target_room = str(res["room"])
            owner = str(res["owner"])
            if initial:
                self._enter_room(session, DEFAULT_ROOM, is_private=False, initial=True)

            self._send_room_list_to(session)

            if res.get("is_banned"):
                notice = (
                    f"🔒 Bạn đã từng bị kick khỏi phòng #{target_room}. "
                    f"Đã gửi yêu cầu xin vào lại cho Admin ({owner}), vui lòng chờ duyệt."
                )
            else:
                notice = (
                    f"🔒 Phòng #{target_room} là phòng riêng tư (Private). "
                    f"Đã gửi yêu cầu tham gia tới Admin ({owner}), vui lòng chờ duyệt!"
                )

            self._send_to(
                session,
                make_message(
                    "chat",
                    text=notice,
                    room=session.room,
                    system=True,
                    timestamp=now_hhmmss(),
                ),
            )

            if not res.get("already_pending"):
                admin_sess = self._find_session_by_username(owner)
                if admin_sess is not None:
                    self._send_to(
                        admin_sess,
                        make_message(
                            "join_request",
                            room=target_room,
                            username=session.username,
                            timestamp=now_hhmmss(),
                        ),
                    )
                self._log(
                    f"[JOIN REQUEST] '{session.username}' gửi yêu cầu vào #{target_room} (Admin={owner})"
                )
            return

        target_room = str(res["room"])
        target_room_id = int(res["room_id"])
        is_new_room = bool(res["is_new"])
        owner = str(res["owner"])
        room_priv = bool(res["is_private"])
        old_room = session.room

        if not initial and old_room == target_room and session.room_id == target_room_id:
            self._send_room_list_to(session)
            return

        if not initial and old_room != target_room:
            self._set_session_room(
                session, target_room, target_room_id, clear_room_transfers=old_room
            )
            self._broadcast_room_json(
                old_room,
                make_message(
                    "chat",
                    text=f"{session.username} đã chuyển sang phòng #{target_room}.",
                    room=old_room,
                    system=True,
                    timestamp=now_hhmmss(),
                ),
                exclude_sock=session.sock,
            )
        else:
            self._set_session_room(session, target_room, target_room_id)

        if is_new_room:
            mode_tag = "PRIVATE 🔒" if room_priv else "PUBLIC 🌐"
            self._log(
                f"[NEW ROOM] '{session.username}' tạo phòng #{target_room} [{mode_tag}] (Admin={owner})"
            )
            self._sync_room_list_all()
        else:
            self._send_room_list_to(session)

        hist_count = self._replay_room_history(session, target_room)
        room_count = len(self._room_sessions(target_room))
        priv_label = " [Riêng tư 🔒]" if room_priv else ""
        role_note = (
            " — Bạn là 👑 Admin phòng"
            if owner and owner == session.username
            else (f" — Admin: {owner}" if owner else "")
        )
        hist_note = f" — Đã tải {hist_count} mục lịch sử từ SQLite" if hist_count else ""

        self._send_to(
            session,
            make_message(
                "chat",
                text=f"Đang ở phòng #{target_room}{priv_label} ({room_count} người trong phòng{role_note}{hist_note}).",
                room=target_room,
                system=True,
                timestamp=now_hhmmss(),
            ),
        )

        # Nếu Admin vừa đăng nhập, đẩy lại các yêu cầu xin vào phòng đang chờ duyệt (nếu có)
        if initial:
            for req in self.storage.get_pending_requests_for_admin(session.username):
                self._send_to(
                    session,
                    make_message(
                        "join_request",
                        room=req["room"],
                        username=req["username"],
                        timestamp=req["timestamp"],
                    ),
                )

        self._broadcast_room_json(
            target_room,
            make_message(
                "chat",
                text=f"{session.username} đã tham gia phòng #{target_room} ({room_count} người trong phòng).",
                room=target_room,
                system=True,
                timestamp=now_hhmmss(),
            ),
            exclude_sock=session.sock,
        )

    def _handle_approve_join(
        self, session: ClientSession, raw_room: str, target_user: str, approve: bool
    ) -> None:
        norm_room = normalize_room_name(raw_room)
        clean_target = target_user.strip()
        ok, err_msg = self.storage.resolve_join_request(
            norm_room,
            admin_user=session.username,
            target_user=clean_target,
            approve=approve,
        )
        if not ok:
            self._send_to(
                session, make_message("error", code="APPROVE_DENIED", message=err_msg)
            )
            return

        target_sess = self._find_session_by_username(clean_target)
        if approve:
            self._send_to(
                session,
                make_message(
                    "chat",
                    text=f"✅ Đã duyệt '{clean_target}' vào phòng #{norm_room}.",
                    room=session.room,
                    system=True,
                    timestamp=now_hhmmss(),
                ),
            )
            if target_sess is not None:
                self._enter_room(target_sess, norm_room, initial=False)
                self._send_to(
                    target_sess,
                    make_message(
                        "chat",
                        text=f"🎉 Admin ({session.username}) đã duyệt bạn vào phòng #{norm_room}!",
                        room=norm_room,
                        system=True,
                        timestamp=now_hhmmss(),
                    ),
                )
            self._log(
                f"[APPROVED] Admin '{session.username}' duyệt '{clean_target}' vào #{norm_room}"
            )
        else:
            self._send_to(
                session,
                make_message(
                    "chat",
                    text=f"❌ Đã từ chối yêu cầu vào phòng #{norm_room} của '{clean_target}'.",
                    room=session.room,
                    system=True,
                    timestamp=now_hhmmss(),
                ),
            )
            if target_sess is not None:
                self._send_to(
                    target_sess,
                    make_message(
                        "chat",
                        text=f"❌ Yêu cầu tham gia phòng #{norm_room} đã bị Admin ({session.username}) từ chối.",
                        room=target_sess.room,
                        system=True,
                        timestamp=now_hhmmss(),
                    ),
                )
            self._log(
                f"[REJECTED] Admin '{session.username}' từ chối '{clean_target}' vào #{norm_room}"
            )

        self._send_member_list_to(session, norm_room)

    def _handle_kick_member(
        self, session: ClientSession, raw_room: str, target_user: str
    ) -> None:
        norm_room = normalize_room_name(raw_room)
        clean_target = target_user.strip()
        ok, err_msg = self.storage.kick_member(
            norm_room, admin_user=session.username, target_user=clean_target
        )
        if not ok:
            self._send_to(
                session, make_message("error", code="KICK_DENIED", message=err_msg)
            )
            return

        target_sess = self._find_session_by_username(clean_target)
        was_in_room = target_sess is not None and target_sess.room == norm_room
        if target_sess is not None:
            if was_in_room:
                self._set_session_room(
                    target_sess, DEFAULT_ROOM, clear_room_transfers=norm_room
                )
            else:
                with self._lock:
                    for fid in [
                        k
                        for k, v in target_sess.incoming_files.items()
                        if v.room == norm_room
                    ]:
                        target_sess.incoming_files.pop(fid, None)

        # Thông báo cho các thành viên còn lại trong phòng (bao gồm cả Admin)
        self._broadcast_room_json(
            norm_room,
            make_message(
                "chat",
                text=f"🚫 '{clean_target}' đã bị Admin ({session.username}) kick khỏi phòng #{norm_room}.",
                room=norm_room,
                system=True,
                timestamp=now_hhmmss(),
            ),
            exclude_sock=None,
        )
        if session.room != norm_room:
            self._send_to(
                session,
                make_message(
                    "chat",
                    text=f"🚫 Đã kick '{clean_target}' khỏi phòng #{norm_room}.",
                    room=session.room,
                    system=True,
                    timestamp=now_hhmmss(),
                ),
            )

        # Đưa người bị kick về sảnh #chung ngay lập tức và cập nhật khóa phòng trên danh sách
        if target_sess is not None:
            self._send_room_list_to(target_sess)
            if was_in_room:
                self._replay_room_history(target_sess, DEFAULT_ROOM)
            self._send_to(
                target_sess,
                make_message(
                    "chat",
                    text=f"🚫 Bạn đã bị Admin ({session.username}) kick khỏi phòng #{norm_room}.",
                    room=target_sess.room,
                    system=True,
                    timestamp=now_hhmmss(),
                ),
            )

        self._send_member_list_to(session, norm_room)
        self._log(
            f"[KICK] Admin '{session.username}' đã kick '{clean_target}' khỏi #{norm_room}"
        )

    def _handle_leave_room(self, session: ClientSession, raw_room: str) -> None:
        norm_room = normalize_room_name(raw_room)
        ok, err_msg = self.storage.leave_room(norm_room, username=session.username)
        if not ok:
            self._send_to(
                session, make_message("error", code="LEAVE_DENIED", message=err_msg)
            )
            return

        was_in_room = session.room == norm_room
        if was_in_room:
            self._set_session_room(session, DEFAULT_ROOM, clear_room_transfers=norm_room)

        self._broadcast_room_json(
            norm_room,
            make_message(
                "chat",
                text=f"{session.username} đã rời khỏi phòng #{norm_room}.",
                room=norm_room,
                system=True,
                timestamp=now_hhmmss(),
            ),
            exclude_sock=session.sock,
        )

        self._send_room_list_to(session)
        if was_in_room:
            self._replay_room_history(session, DEFAULT_ROOM)
            self._send_to(
                session,
                make_message(
                    "chat",
                    text=f"Bạn đã rời khỏi phòng #{norm_room} và quay về sảnh #{DEFAULT_ROOM}.",
                    room=DEFAULT_ROOM,
                    system=True,
                    timestamp=now_hhmmss(),
                ),
            )
            self._broadcast_room_json(
                DEFAULT_ROOM,
                make_message(
                    "chat",
                    text=f"{session.username} đã quay về sảnh #{DEFAULT_ROOM}.",
                    room=DEFAULT_ROOM,
                    system=True,
                    timestamp=now_hhmmss(),
                ),
                exclude_sock=session.sock,
            )

        self._log(f"[LEAVE ROOM] '{session.username}' đã rời khỏi phòng #{norm_room}")

    def _handle_delete_room(self, session: ClientSession, raw_room: str) -> None:
        norm_room = normalize_room_name(raw_room)
        ok, err_msg = self.storage.delete_room(norm_room, requester=session.username)
        if not ok:
            self._send_to(
                session, make_message("error", code="DELETE_DENIED", message=err_msg)
            )
            return

        evicted = self._room_sessions(norm_room)
        evicted_socks = {s.sock for s in evicted}
        lobby_id = self.storage.get_room_id(DEFAULT_ROOM)
        for s in evicted:
            self._set_session_room(
                s, DEFAULT_ROOM, lobby_id, clear_room_transfers=norm_room
            )
            self.storage.set_user_last_room(s.username, DEFAULT_ROOM)

        self._sync_room_list_all()

        ts = now_hhmmss()
        for s in evicted:
            self._replay_room_history(s, DEFAULT_ROOM)
            self._send_to(
                s,
                make_message(
                    "chat",
                    text=f"Phòng #{norm_room} đã bị Admin ({session.username}) xóa đối với tất cả mọi người. Đã chuyển về #{DEFAULT_ROOM}.",
                    room=DEFAULT_ROOM,
                    system=True,
                    timestamp=ts,
                ),
            )

        with self._lock:
            others = [
                s
                for sock, s in self._clients.items()
                if s.welcomed and sock not in evicted_socks
            ]
        for other in others:
            self._send_to(
                other,
                make_message(
                    "chat",
                    text=f"Phòng #{norm_room} đã bị Admin ({session.username}) giải tán.",
                    room=other.room,
                    system=True,
                    timestamp=ts,
                ),
            )

        self._log(
            f"[DELETE ROOM] Admin '{session.username}' đã xóa vĩnh viễn phòng #{norm_room} (chuyển {len(evicted)} người về #{DEFAULT_ROOM})"
        )

    def _handle_binary_frame(self, session: ClientSession, raw: bytes) -> None:
        try:
            file_id, chunk_idx, chunk_data = decode_binary_chunk(raw)
        except ProtocolError as err:
            self._log(f"[BINARY ERROR] {session.username}: {err}")
            self._send_to(
                session, make_message("error", code="BAD_BINARY", message=str(err))
            )
            return

        with self._lock:
            transfer = session.incoming_files.get(file_id)
        if transfer is None:
            self._send_to(
                session,
                make_message(
                    "error",
                    code="UNKNOWN_FILE",
                    message=f"Chưa khai báo file_start cho mã {file_id}",
                ),
            )
            return

        if transfer.received_bytes + len(chunk_data) > MAX_FILE_SIZE:
            with self._lock:
                session.incoming_files.pop(file_id, None)
            self._send_to(
                session,
                make_message(
                    "error",
                    code="FILE_TOO_LARGE",
                    message="Tổng dữ liệu nhị phân vượt giới hạn cho phép",
                ),
            )
            return

        transfer.chunks[chunk_idx] = chunk_data
        transfer.received_bytes += len(chunk_data)
        self._log(
            f"[BINARY {len(chunk_data)}B] <- {session.username} (#{transfer.room}) | "
            f"file={transfer.filename} mảnh {chunk_idx + 1}/{max(1, transfer.total_chunks)}"
        )

    def _finalize_incoming_file(self, session: ClientSession, file_id: str) -> None:
        with self._lock:
            transfer = session.incoming_files.pop(file_id, None)
            current_room = session.room
            current_room_id = session.room_id
        if transfer is None:
            return

        if current_room != transfer.room or (
            transfer.room_id is not None and current_room_id != transfer.room_id
        ):
            self._send_to(
                session,
                make_message(
                    "error",
                    code="FILE_ROOM_CHANGED",
                    message="Đã hủy file vì bạn không còn ở phòng gửi ban đầu.",
                ),
            )
            return

        missing = [i for i in range(transfer.total_chunks) if i not in transfer.chunks]
        if missing:
            self._send_to(
                session,
                make_message(
                    "error",
                    code="INCOMPLETE_FILE",
                    message=f"Thiếu {len(missing)} mảnh dữ liệu khi truyền '{transfer.filename}'",
                ),
            )
            return

        assembled = b"".join(transfer.chunks[i] for i in range(transfer.total_chunks))
        if len(assembled) != transfer.expected_size:
            self._send_to(
                session,
                make_message(
                    "error",
                    code="SIZE_MISMATCH",
                    message="Kích thước file ghép lại không khớp khai báo ban đầu",
                ),
            )
            return

        # Kiểm tra phản hồi file_start mở rộng + file_saved nằm trong giới hạn frame trước khi lưu DB (D08)
        try:
            self._validate_file_metadata_budget(
                file_id=transfer.file_id,
                filename=transfer.filename,
                size=len(assembled),
                total_chunks=transfer.total_chunks,
                sender=session.username,
                room=transfer.room,
            )
        except ProtocolError:
            self._send_to(
                session,
                make_message(
                    "error",
                    code="FILE_METADATA_TOO_LARGE",
                    message="Thông tin tệp quá lớn sau khi thêm metadata người gửi/phòng.",
                ),
            )
            return

        ts = now_hhmmss()
        # Kiểm tra quyền thành viên + tồn tại phòng (đúng room_id) nguyên tử cùng thao tác ghi DB (D04/D05)
        msg_id, err_msg = self.storage.save_file_if_allowed(
            room=transfer.room,
            sender=session.username,
            filename=transfer.filename,
            file_bytes=assembled,
            timestamp=ts,
            expected_room_id=transfer.room_id,
        )
        if msg_id is None:
            self._send_to(
                session,
                make_message("error", code="FILE_ROOM_CHANGED", message=err_msg),
            )
            return

        self._send_to(
            session,
            make_message(
                "file_saved",
                file_id=transfer.file_id,
                msg_id=msg_id,
                room=transfer.room,
                timestamp=ts,
            ),
        )
        peers = self._room_sessions(transfer.room, exclude_sock=session.sock)
        sent_count = self._stream_file_to_sessions(
            targets=peers,
            filename=transfer.filename,
            file_bytes=assembled,
            sender=session.username,
            room=transfer.room,
            timestamp=ts,
            msg_id=msg_id,
            is_history=False,
        )
        self._log(
            f"[FILE SAVED #{msg_id}] '{transfer.filename}' ({len(assembled):,}B) tại #{transfer.room} "
            f"-> lưu SQLite & gửi tới {sent_count} thành viên khác"
        )

    def _handle_client(self, session: ClientSession) -> None:
        conn = session.sock
        try:
            while self._running:
                raw = recv_msg(conn)
                if raw is None:
                    self._log(f"[EOF] {session.username} đã đóng kết nối")
                    break

                if is_binary_frame(raw):
                    if not session.welcomed:
                        self._send_to(session, make_message(
                            "error", code="NEED_HELLO", message="Cần gửi hello trước"))
                        continue
                    self._handle_binary_frame(session, raw)
                    continue

                preview = raw.decode("utf-8", errors="replace")
                self._log(f"[RECV {len(raw)}B] <- {session.username} | {preview}")

                try:
                    msg = decode_message(raw)
                except ProtocolError as err:
                    self._log(f"[PROTOCOL ERROR] {session.username}: {err}")
                    self._send_to(
                        session,
                        make_message("error", code="BAD_MESSAGE", message=str(err)),
                    )
                    continue

                msg_type = msg["type"]

                if not session.welcomed and msg_type not in {"hello", "bye"}:
                    self._send_to(session, make_message(
                        "error", code="NEED_HELLO", message="Cần gửi hello trước"))
                    continue

                if msg_type == "hello":
                    assigned = self._register_username(session, msg["username"].strip())
                    if assigned is None:
                        self._send_to(
                            session,
                            make_message(
                                "error",
                                code="ALREADY_HELLO",
                                message="Không thể đổi tên trong cùng phiên. Hãy kết nối lại.",
                            ),
                        )
                        continue
                    explicit_room = normalize_room_name(msg.get("room", ""))
                    desired_room = explicit_room or self.storage.get_user_last_room(
                        assigned
                    )
                    self._send_to(session, make_message("hello", username=assigned))
                    self._enter_room(session, desired_room, is_private=False, initial=True)
                    self._log(
                        f"[HELLO] Đăng ký '{assigned}' vào phòng #{session.room}"
                    )

                elif msg_type == "join_room":
                    if not session.welcomed:
                        self._send_to(
                            session,
                            make_message(
                                "error", code="NEED_HELLO", message="Cần gửi hello trước"
                            ),
                        )
                        continue
                    self._enter_room(
                        session,
                        msg["room"],
                        is_private=bool(msg.get("is_private", False)),
                        initial=False,
                    )

                elif msg_type == "approve_join":
                    if not session.welcomed:
                        continue
                    self._handle_approve_join(
                        session,
                        raw_room=msg["room"],
                        target_user=msg["target"],
                        approve=bool(msg["approve"]),
                    )

                elif msg_type == "kick_member":
                    if not session.welcomed:
                        continue
                    self._handle_kick_member(
                        session, raw_room=msg["room"], target_user=msg["target"]
                    )

                elif msg_type == "get_members":
                    if not session.welcomed:
                        continue
                    self._send_member_list_to(session, msg["room"])

                elif msg_type == "leave_room":
                    if not session.welcomed:
                        continue
                    self._handle_leave_room(session, msg["room"])

                elif msg_type == "delete_room":
                    if not session.welcomed:
                        continue
                    self._handle_delete_room(session, msg["room"])

                elif msg_type == "chat":
                    content = msg["text"]
                    ts = now_hhmmss()
                    with self._lock:
                        room = session.room
                        room_id = session.room_id
                    outgoing = make_message(
                        "chat", text=content, sender=session.username,
                        room=room, timestamp=ts, msg_id=2**63 - 1,
                    )
                    # Phản hồi thêm sender/room/timestamp/id nên lớn hơn yêu cầu.
                    # Kiểm tra trước khi lưu để tránh lưu tin không thể phát lại.
                    try:
                        encode_message(outgoing)
                    except ProtocolError:
                        self._send_to(session, make_message(
                            "error", code="MESSAGE_TOO_LARGE",
                            message="Tin nhắn quá lớn sau khi thêm thông tin người gửi/phòng."))
                        continue
                    # Kiểm tra phòng còn tồn tại đúng phiên bản & người gửi còn quyền ghi (D04/D05)
                    msg_id, err_msg = self.storage.save_chat_if_allowed(
                        room=room,
                        sender=session.username,
                        text=content,
                        timestamp=ts,
                        expected_room_id=room_id,
                    )
                    if msg_id is None:
                        self._send_to(
                            session,
                            make_message(
                                "error", code="ROOM_ACCESS_REVOKED", message=err_msg
                            ),
                        )
                        continue
                    outgoing["msg_id"] = msg_id
                    recipients = self._broadcast_room_json(
                        room,
                        outgoing,
                        exclude_sock=None,
                    )
                    self._log(
                        f"[CHAT #{room} id={msg_id}] {session.username} -> lưu SQLite & đồng bộ {recipients} client"
                    )

                elif msg_type == "file_start":
                    fid = msg["file_id"]
                    with self._lock:
                        room = session.room
                        room_id = session.room_id
                    # Kiểm tra sớm ngân sách frame mở rộng cho file_start/history/file_saved (D08)
                    try:
                        self._validate_file_metadata_budget(
                            file_id=fid,
                            filename=msg["filename"],
                            size=msg["size"],
                            total_chunks=msg["total_chunks"],
                            sender=session.username,
                            room=room,
                        )
                    except ProtocolError:
                        self._send_to(
                            session,
                            make_message(
                                "error",
                                code="FILE_METADATA_TOO_LARGE",
                                message="Thông tin tệp vượt giới hạn frame sau khi thêm metadata.",
                            ),
                        )
                        continue
                    with self._lock:
                        session.incoming_files[fid] = IncomingFileState(
                            file_id=fid,
                            filename=msg["filename"],
                            expected_size=msg["size"],
                            total_chunks=msg["total_chunks"],
                            room=room,
                            room_id=room_id,
                        )
                    self._log(
                        f"[FILE START] {session.username} (#{room}) bắt đầu gửi "
                        f"'{msg['filename']}' ({msg['size']:,}B, {msg['total_chunks']} mảnh)"
                    )

                elif msg_type == "file_end":
                    self._finalize_incoming_file(session, msg["file_id"])

                elif msg_type == "recall":
                    target_id = msg["msg_id"]
                    ok, err_msg, info = self.storage.recall_message(
                        msg_id=target_id, requester=session.username
                    )
                    if not ok or info is None:
                        self._send_to(
                            session,
                            make_message("error", code="RECALL_DENIED", message=err_msg),
                        )
                    else:
                        target_room = str(info["room"])
                        synced = self._broadcast_room_json(
                            target_room,
                            make_message(
                                "recall",
                                msg_id=int(info["msg_id"]),
                                room=target_room,
                                sender=str(info["sender"]),
                                timestamp=str(info["timestamp"]),
                            ),
                            exclude_sock=None,
                        )
                        self._log(
                            f"[RECALL #{target_room} id={target_id}] '{session.username}' thu hồi tin -> đồng bộ {synced} client"
                        )

                elif msg_type == "bye":
                    self._send_to(session, make_message("bye"))
                    self._log(f"[BYE] {session.username} kết thúc phiên")
                    break

                elif msg_type == "error":
                    self._log(
                        f"[CLIENT ERROR] {session.username}: [{msg['code']}] {msg['message']}"
                    )

        except ValueError as err:
            self._log(f"[FRAME ERROR] {session.username}: {err}")
        except ConnectionError as err:
            self._log(f"[DISCONNECT] {session.username}: {err}")
        except OSError as err:
            if self._running:
                self._log(f"[SOCKET ERROR] {session.username}: {err}")
        finally:
            with self._lock:
                removed = self._clients.pop(conn, None)

            self._close_socket(conn)

            if removed is not None and removed.welcomed and self._running:
                remaining = len(self._room_sessions(removed.room))
                self._broadcast_room_json(
                    removed.room,
                    make_message(
                        "chat",
                        text=f"{removed.username} đã ngắt kết nối khỏi phòng #{removed.room} (còn {remaining} người trong phòng).",
                        room=removed.room,
                        system=True,
                        timestamp=now_hhmmss(),
                    ),
                    exclude_sock=conn,
                )

    def _register_username(self, session: ClientSession, desired: str) -> Optional[str]:
        """Giữ chỗ tên hiển thị và đánh dấu phiên welcomed nguyên tử trong cùng vùng khóa (D02)."""
        with self._lock:
            if session.welcomed:
                return None
            taken = {
                s.username
                for k, s in self._clients.items()
                if k is not session.sock and s.welcomed
            }
            chosen = desired
            if chosen in taken:
                idx = 2
                while f"{desired} ({idx})" in taken:
                    idx += 1
                chosen = f"{desired} ({idx})"
            session.username = chosen
            session.welcomed = True
            return chosen

    @staticmethod
    def _close_socket(sock: socket.socket) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Multi-room TCP Chat & File Server")
    parser.add_argument("--host", "--h", default="127.0.0.1", help="IP lắng nghe (0.0.0.0 cho LAN)")
    parser.add_argument("--port", "--p", type=valid_port, default=65432, help="Port (1..65535)")
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Đường dẫn file SQLite lưu lịch sử")
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = parse_args(argv)
    server = ChatRoomServer(host=args.host, port=args.port, db_path=args.db)
    try:
        server.bind_and_listen()
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nĐã dừng Chat Server.")
    except OSError as err:
        if getattr(err, "winerror", None) == 10048:
            print(f"Địa chỉ {args.host}:{args.port} đang bị chiếm (hãy tắt server cũ hoặc đổi port --p).")
        else:
            print("Lỗi khởi động server:", err)
    finally:
        server.stop()


if __name__ == "__main__":
    main()
