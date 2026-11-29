"""Bộ kiểm thử hồi quy cho các lỗi ưu tiên P1: D02, D04, D05, D06, D08.

Chạy độc lập:
    py -m unittest -v test_p1_fixes
"""

from pathlib import Path
import socket
import tempfile
import threading
import time
import tkinter as tk
import unittest

from chat_server import ChatRoomServer
from gui_client import ChatClientGUI
from network_client import EVENT_MESSAGE
from protocol import (
    MAX_FILENAME_BYTES,
    ProtocolError,
    encode_binary_chunk,
    encode_message,
    make_message,
)
from test_client_integration import TINY_PNG_BYTES
from test_regression import Peer
from transport import send_msg


class TestP1Fixes(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.peers = []
        self.db_path = str(Path(self.temp.name) / "p1.db")
        self.server = ChatRoomServer(port=0, db_path=self.db_path, quiet=True)
        _, self.port = self.server.bind_and_listen()
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()

    def tearDown(self):
        for p in self.peers:
            p.close()
        self.server.stop()
        self.worker.join(3)
        self.temp.cleanup()

    def _peer(self, name=None, room=None):
        p = Peer(self.port)
        self.peers.append(p)
        if name is not None:
            fields = {"username": name}
            if room:
                fields["room"] = room
            p.send("hello", **fields)
            p.wait("hello")
            p.wait("room_list")
            p.wait("chat", system=True)
        return p

    def test_d02_concurrent_login_same_name_gets_distinct_identities(self):
        """D02: 8 client cùng gửi hello trùng tên đồng thời đều nhận tên phân biệt."""
        count = 8
        barrier = threading.Barrier(count)
        assigned = []
        lock = threading.Lock()
        errors = []

        def login_worker():
            p = Peer(self.port)
            with lock:
                self.peers.append(p)
            try:
                barrier.wait(timeout=3)
                p.send("hello", username="TrungTen")
                resp = p.wait("hello")
                p.wait("room_list")
                p.wait("chat", system=True)
                with lock:
                    assigned.append(resp["username"])
            except Exception as exc:
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=login_worker) for _ in range(count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)

        self.assertEqual(errors, [])
        self.assertEqual(len(assigned), count)
        self.assertEqual(len(set(assigned)), count, f"Tên bị trùng khi đăng nhập đồng thời: {assigned}")

    def test_d04_atomic_file_save_blocked_when_kick_races_with_save(self):
        """D04: Khi bị kick đúng lúc sắp lưu file, save_file_if_allowed từ chối nguyên tử."""
        admin = self._peer("Admin")
        member = self._peer("Member")
        admin.join("phong-d04", private=True)
        member.send("join_room", room="phong-d04")
        admin.wait("join_request", username="Member")
        admin.send("approve_join", room="phong-d04", target="Member", approve=True)
        member.wait("room_list", current_room="phong-d04")
        member.wait("chat", system=True, room="phong-d04")

        room_id = self.server.storage.get_room_id("phong-d04")
        self.assertIsNotNone(room_id)

        # Admin kick Member ngay trước thao tác ghi file đang chờ vào DB
        admin.send("kick_member", room="phong-d04", target="Member")
        member.wait("room_list", current_room="chung")

        msg_id, err = self.server.storage.save_file_if_allowed(
            room="phong-d04",
            sender="Member",
            filename="leak.bin",
            file_bytes=b"secret",
            expected_room_id=room_id,
        )
        self.assertIsNone(msg_id)
        self.assertTrue(err)
        self.assertEqual(self.server.storage.get_recent_history("phong-d04"), [])

    def test_d05_deleted_private_room_cannot_be_recreated_by_late_chat_or_file(self):
        """D05: Chat/file đến muộn sau khi Admin xóa phòng Private KHÔNG tạo lại phòng thành Public."""
        admin = self._peer("Admin")
        admin.join("kin-d05", private=True)
        old_room_id = self.server.storage.get_room_id("kin-d05")
        self.assertIsNotNone(old_room_id)

        admin.send("delete_room", room="kin-d05")
        admin.wait("room_list", current_room="chung")
        self.assertNotIn("kin-d05", self.server.storage.list_rooms())

        # Mô phỏng thao tác lưu chat và file còn chờ của phòng vừa bị xóa
        chat_id, _ = self.server.storage.save_chat_if_allowed(
            room="kin-d05", sender="Admin", text="zombie", expected_room_id=old_room_id
        )
        file_id, _ = self.server.storage.save_file_if_allowed(
            room="kin-d05",
            sender="Admin",
            filename="zombie.bin",
            file_bytes=b"z",
            expected_room_id=old_room_id,
        )
        self.assertIsNone(chat_id)
        self.assertIsNone(file_id)
        # Phòng bị xóa tuyệt đối không được sống lại thành Public
        self.assertNotIn("kin-d05", self.server.storage.list_rooms())

    def test_d06_recall_arriving_before_late_history_never_restores_chat_or_image(self):
        """D06: Sự kiện recall đến trước gói chat/file lịch sử; GUI vẫn giữ trạng thái đã thu hồi."""
        root = tk.Tk()
        root.withdraw()
        try:
            gui = ChatClientGUI(root, initial_name="An")
            # 1. Sự kiện recall đến TRƯỚC cho msg_id=101 (chat) và msg_id=102 (ảnh PNG)
            gui._handle_network_event(
                EVENT_MESSAGE,
                encode_message(
                    make_message("recall", msg_id=101, room="chung", sender="Bình", timestamp="12:00:01")
                ),
            )
            gui._handle_network_event(
                EVENT_MESSAGE,
                encode_message(
                    make_message("recall", msg_id=102, room="chung", sender="Bình", timestamp="12:00:02")
                ),
            )

            # 2. Replay lịch sử đến MUỘN mang theo nội dung cũ và ảnh PNG của 101 & 102
            gui._handle_network_event(
                EVENT_MESSAGE,
                encode_message(
                    make_message(
                        "chat",
                        text="Bí mật không được hiện lại!",
                        sender="Bình",
                        room="chung",
                        timestamp="12:00:01",
                        history=True,
                        msg_id=101,
                    )
                ),
            )
            gui._handle_network_event(
                EVENT_MESSAGE,
                encode_message(
                    make_message(
                        "file_start",
                        file_id="hist-img",
                        filename="bi_mat.png",
                        size=len(TINY_PNG_BYTES),
                        total_chunks=1,
                        sender="Bình",
                        room="chung",
                        timestamp="12:00:02",
                        history=True,
                        msg_id=102,
                    )
                ),
            )
            gui._handle_network_event(
                EVENT_MESSAGE, encode_binary_chunk("hist-img", 0, TINY_PNG_BYTES)
            )
            gui._handle_network_event(
                EVENT_MESSAGE, encode_message(make_message("file_end", file_id="hist-img"))
            )

            text = gui.chat_text.get("1.0", "end")
            self.assertNotIn("Bí mật không được hiện lại!", text)
            self.assertNotIn("bi_mat.png", text)
            self.assertFalse(gui.chat_text.image_names())
            self.assertEqual(text.count("🚫 Tin nhắn đã được thu hồi"), 2)
        finally:
            for cb in root.tk.call("after", "info"):
                root.tk.call("after", "cancel", cb)
            root.destroy()

    def test_d08_filename_byte_limit_and_resilient_history_replay(self):
        """D08: Từ chối filename vượt giới hạn byte UTF-8 và bỏ qua bản ghi cũ quá khổ khi phát lại lịch sử."""
        # 1. Protocol từ chối filename > 255 byte UTF-8
        too_long_name = "a" * (MAX_FILENAME_BYTES + 1)
        with self.assertRaises(ProtocolError):
            encode_message(
                make_message(
                    "file_start",
                    file_id="f1",
                    filename=too_long_name,
                    size=1,
                    total_chunks=1,
                )
            )

        # 2. Chèn trực tiếp 1 bản ghi lịch sử lỗi cũ (tên file 300 byte) + 1 tin nhắn hợp lệ vào DB
        admin = self._peer("An")
        admin.send("chat", text="Tin hợp lệ sau bản ghi lỗi")
        admin.wait("chat", text="Tin hợp lệ sau bản ghi lỗi")

        with self.server.storage._lock:
            self.server.storage._conn.execute(
                """
                INSERT INTO messages(room, sender, msg_type, content, file_data, recalled, created_at)
                VALUES ('chung', 'LegacyUser', 'file', ?, ?, 0, '08:00:00');
                """,
                ("x" * 400 + ".bin", b"legacy"),
            )
            self.server.storage._conn.commit()

        # Người mới vào phòng #chung vẫn nhận đủ tin hợp lệ và không bị ngắt kết nối vì 1 dòng cũ lỗi
        late = Peer(self.port)
        self.peers.append(late)
        late.send("hello", username="Chi")
        late.wait("hello", username="Chi")
        late.wait("room_list", current_room="chung")
        late.wait("chat", history=True, text="Tin hợp lệ sau bản ghi lỗi")
        late.wait("chat", system=True, room="chung")
        # Kết nối vẫn hoạt động bình thường
        late.send("chat", text="Phiên vẫn sống tốt")
        late.wait("chat", text="Phiên vẫn sống tốt")


if __name__ == "__main__":
    unittest.main(verbosity=2)
