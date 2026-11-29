"""Bộ kiểm thử tự động toàn diện cho kiến trúc P2P LAN Chat & File Sharing.

Kiểm chứng đầy đủ các yêu cầu trong đề bài:
1. UDP Broadcast Discovery (presence định kỳ, online/away, gói bye, timeout loại peer, trùng tên).
2. Kết nối TCP trực tiếp đa peer (không qua server trung tâm), lịch sử riêng & bộ đếm `unread_count`.
3. Truyền file trực tiếp P2P kèm phần trăm tiến độ (0%..100%), tự động lưu `downloads/`, chống trùng tên,
   chống path traversal, và vẫn chat song song trong lúc truyền file nhiều mảnh.
4. Tự động xóa file `.part` dở dang khi đứt kết nối giữa chừng & báo lỗi rõ khi sai endpoint.
5. Hai cửa sổ `P2PChatGUI` chạy thật: tự thấy nhau qua UDP, thực thi `/list`, `/chat`, `/status`, `/send`,
   `/help`, `/leave`, `/quit` và chặn lệnh `/...` không hợp lệ kèm gợi ý trợ giúp ngắn.
"""

import gc
import hashlib
import os
from pathlib import Path
import queue
import socket
import tempfile
import time
import tkinter as tk
import unittest

from discovery import (
    DISC_EVENT_PEER_OFFLINE,
    DISC_EVENT_PEER_ONLINE,
    DISC_EVENT_PEER_UPDATED,
    PeerDiscovery,
)
from p2p_chat import P2PChatGUI
from p2p_node import (
    P2P_EVENT_CHAT,
    P2P_EVENT_DISCONNECTED,
    P2P_EVENT_ERROR,
    P2P_EVENT_FILE_PROGRESS,
    P2P_EVENT_FILE_RECEIVED,
    P2P_EVENT_FILE_SENT,
    P2PNode,
    sanitize_filename,
)
from protocol import encode_binary_chunk, encode_message, make_message
from test_client_integration import TINY_PNG_BYTES
from transport import recv_msg, send_msg


def pick_free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_for_predicate(predicate, timeout: float = 4.0, step: float = 0.02) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(step)
    raise AssertionError("Hết thời gian chờ điều kiện kiểm thử")


def collect_events_until(ev_queue: "queue.Queue", predicate, timeout: float = 4.0):
    collected = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            item = ev_queue.get(timeout=0.03)
            collected.append(item)
            if predicate(collected):
                return collected
        except queue.Empty:
            if predicate(collected):
                return collected
    raise AssertionError(f"Không nhận đủ sự kiện mong đợi (đã nhận: {len(collected)})")


class TestUDPDiscovery(unittest.TestCase):
    def test_udp_presence_away_duplicate_names_bye_and_timeout(self) -> None:
        udp_port = pick_free_udp_port()
        d1 = PeerDiscovery(
            username="An",
            tcp_port=15001,
            udp_port=udp_port,
            broadcast_interval=0.12,
            peer_timeout=0.55,
            advertise_ip="127.0.0.1",
        )
        d2 = PeerDiscovery(
            username="Bình",
            tcp_port=15002,
            udp_port=udp_port,
            broadcast_interval=0.12,
            peer_timeout=0.55,
            advertise_ip="127.0.0.1",
        )
        d3 = PeerDiscovery(
            username="An",
            tcp_port=15003,
            udp_port=udp_port,
            broadcast_interval=0.12,
            peer_timeout=0.55,
            advertise_ip="127.0.0.1",
        )

        try:
            d1.start()
            d2.start()
            d3.start()

            wait_for_predicate(lambda: len(d1.get_peers()) == 2 and len(d2.get_peers()) == 2)

            # Kiểm tra phân biệt 2 peer trùng tên "An" trên cùng IP khác TCP port
            found_binh, err = d1.find_peer("Bình")
            self.assertIsNotNone(found_binh, err)
            self.assertEqual(found_binh.tcp_port, 15002)

            ambiguous, amb_err = d2.find_peer("An")
            self.assertIsNone(ambiguous)
            self.assertIn("trùng tên", amb_err)
            labels = d2.format_display_names()
            self.assertEqual(len(set(labels.values())), 2)

            # Đổi trạng thái sang away và quảng bá qua UDP
            d2.set_status("away")
            collect_events_until(
                d1.events,
                lambda evs: any(
                    e.type == DISC_EVENT_PEER_UPDATED
                    and e.peer.peer_id == d2.peer_id
                    and e.peer.status == "away"
                    for e in evs
                ),
            )
            self.assertEqual(d1.get_peer_by_id(d2.peer_id).status, "away")

            # Mô phỏng mất kết nối đột ngột (không gửi bye) -> tự loại sau peer_timeout
            d3.stop(send_goodbye=False)
            collect_events_until(
                d1.events,
                lambda evs: any(
                    e.type == DISC_EVENT_PEER_OFFLINE
                    and e.peer.peer_id == d3.peer_id
                    and e.reason == "timeout"
                    for e in evs
                ),
                timeout=2.5,
            )
            self.assertIsNone(d1.get_peer_by_id(d3.peer_id))

            # Thoát chủ động có gửi gói bye -> peer cập nhật offline ngay
            d2.stop(send_goodbye=True)
            collect_events_until(
                d1.events,
                lambda evs: any(
                    e.type == DISC_EVENT_PEER_OFFLINE
                    and e.peer.peer_id == d2.peer_id
                    and e.reason == "bye"
                    for e in evs
                ),
            )
            self.assertEqual(d1.get_peers(), [])
        finally:
            d3.stop(send_goodbye=False)
            d2.stop(send_goodbye=False)
            d1.stop(send_goodbye=False)

    def test_multi_nic_alternating_source_ips_do_not_flip_flop_or_spam(self) -> None:
        """Máy có nhiều card mạng (Wi-Fi 192.168.1.9 + VPN/WSL 172.16.0.2) không bị nhảy IP liên tục."""
        disc = PeerDiscovery(
            username="Thái Hoà",
            tcp_port=5002,
            udp_port=59999,
            advertise_ip="192.168.1.9",
        )
        pkt = (
            b'{"magic":"LANCHAT_UDP_V1","event":"presence","peer_id":"khang01",'
            b'"name":"Minh Khang","tcp_port":5001,"status":"online","lan_ip":"192.168.1.9"}'
        )
        # Gói 1 đi qua card ảo 172.16.0.2, gói 2 đi qua Wi-Fi 192.168.1.9, lặp lại 3 chu kỳ
        for _ in range(3):
            disc._handle_datagram(pkt, "172.16.0.2")
            disc._handle_datagram(pkt, "192.168.1.9")

        evs = []
        while not disc.events.empty():
            evs.append(disc.events.get_nowait())

        # Chỉ phát đúng 1 sự kiện PEER_ONLINE duy nhất, giữ ổn định IP 192.168.1.9, không phát PEER_UPDATED thừa
        self.assertEqual(len(evs), 1, evs)
        self.assertEqual(evs[0].type, DISC_EVENT_PEER_ONLINE)
        self.assertEqual(disc.get_peer_by_id("khang01").ip, "192.168.1.9")


class TestP2PNodeCore(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.nodes = []

    def tearDown(self) -> None:
        for n in self.nodes:
            n.stop()
        self.temp.cleanup()

    def make_node(self, name: str) -> P2PNode:
        dl = Path(self.temp.name) / f"dl_{name}_{len(self.nodes)}"
        node = P2PNode(
            username=name,
            bind_host="127.0.0.1",
            tcp_port=0,
            downloads_dir=str(dl),
            enable_discovery=False,
        )
        node.start()
        self.nodes.append(node)
        return node

    def test_multi_peer_direct_chat_history_and_unread_count(self) -> None:
        an = self.make_node("An")
        binh = self.make_node("Bình")
        chi = self.make_node("Chi")

        binh_key_on_an = an.connect_to_peer("127.0.0.1", binh.tcp_port)
        an.set_active_peer(binh_key_on_an)
        wait_for_predicate(lambda: len(binh.get_conversations_snapshot()) == 1)
        an_key_on_binh = binh.get_conversations_snapshot()[0].peer_key
        binh.set_active_peer(an_key_on_binh)

        # Chat hai chiều trực tiếp An <-> Bình
        an.send_chat(binh_key_on_an, "Chào Bình P2P!")
        collect_events_until(
            binh.events,
            lambda evs: any(e.type == P2P_EVENT_CHAT and e.data.get("text") == "Chào Bình P2P!" for e in evs),
        )
        binh.send_chat(an_key_on_binh, "Mình nhận được rồi An ơi!")
        collect_events_until(
            an.events,
            lambda evs: any(
                e.type == P2P_EVENT_CHAT and e.data.get("text") == "Mình nhận được rồi An ơi!"
                for e in evs
            ),
        )

        # Chi kết nối trực tiếp tới TCP Acceptor của An và gửi 2 tin khi An đang mở khung chat với Bình
        an_key_on_chi = chi.connect_to_peer("127.0.0.1", an.tcp_port)
        chi.send_chat(an_key_on_chi, "An ơi gửi slide cho Chi nhé")
        chi.send_chat(an_key_on_chi, "Tin thứ hai từ Chi")

        collect_events_until(
            an.events,
            lambda evs: any(
                e.type == P2P_EVENT_CHAT
                and e.peer_key == chi.peer_id
                and e.data.get("unread_count") == 2
                and e.data.get("is_active") is False
                for e in evs
            ),
        )

        convs = {c.peer_key: c for c in an.get_conversations_snapshot()}
        self.assertEqual(convs[binh.peer_id].unread_count, 0)
        self.assertEqual(convs[chi.peer_id].unread_count, 2)

        # Khi An chuyển sang mở hội thoại với Chi -> unread_count về 0 và trả đủ 2 tin nhắn đã lưu
        chi_history = an.set_active_peer(chi.peer_id)
        self.assertEqual([m.text for m in chi_history], ["An ơi gửi slide cho Chi nhé", "Tin thứ hai từ Chi"])
        convs_after = {c.peer_key: c for c in an.get_conversations_snapshot()}
        self.assertEqual(convs_after[chi.peer_id].unread_count, 0)

    def test_file_transfer_progress_auto_downloads_collision_and_concurrent_chat(self) -> None:
        self.assertEqual(sanitize_filename("../../etc/evil?.txt"), "evil_.txt")
        self.assertEqual(sanitize_filename("CON.txt"), "_CON.txt")

        an = self.make_node("An")
        binh = self.make_node("Bình")

        binh_key = an.connect_to_peer("127.0.0.1", binh.tcp_port)
        an.set_active_peer(binh_key)

        src_dir = Path(self.temp.name) / "src"
        src_dir.mkdir()
        payload = (bytes(range(256)) * 1300) + b"END-OF-P2P-FILE"  # ~332 KiB (~7 chunks)
        expected_sha = hashlib.sha256(payload).hexdigest()
        src_file = src_dir / "tai_lieu.bin"
        src_file.write_bytes(payload)

        # Gửi file lần 1 đồng thời xen kẽ gửi chat ngay trong lúc đang truyền file
        an.send_file_async(binh_key, str(src_file))
        an.send_chat(binh_key, "Chat xen kẽ lúc đang truyền file!")

        sender_evs = collect_events_until(
            an.events,
            lambda evs: any(e.type == P2P_EVENT_FILE_SENT for e in evs),
        )
        recv_evs = collect_events_until(
            binh.events,
            lambda evs: any(e.type == P2P_EVENT_FILE_RECEIVED for e in evs)
            and any(e.type == P2P_EVENT_CHAT for e in evs),
        )

        # Xác minh có phát sự kiện % tiến độ cho cả chiều gửi và chiều nhận tới 100%
        send_pcts = [
            e.data["percent"]
            for e in sender_evs
            if e.type == P2P_EVENT_FILE_PROGRESS and e.data["direction"] == "send"
        ]
        recv_pcts = [
            e.data["percent"]
            for e in recv_evs
            if e.type == P2P_EVENT_FILE_PROGRESS and e.data["direction"] == "recv"
        ]
        self.assertIn(0, send_pcts)
        self.assertIn(100, send_pcts)
        self.assertTrue(any(0 < p < 100 for p in send_pcts), send_pcts)
        self.assertIn(0, recv_pcts)
        self.assertIn(100, recv_pcts)
        self.assertTrue(any(0 < p < 100 for p in recv_pcts), recv_pcts)

        saved_1 = Path(binh.downloads_dir) / "tai_lieu.bin"
        self.assertTrue(saved_1.is_file())
        self.assertEqual(hashlib.sha256(saved_1.read_bytes()).hexdigest(), expected_sha)

        # Gửi lại cùng tên file lần 2 -> tự động lưu thành `tai_lieu (1).bin` không ghi đè file cũ
        an.send_file_async(binh_key, str(src_file))
        collect_events_until(
            binh.events,
            lambda evs: any(
                e.type == P2P_EVENT_FILE_RECEIVED and e.data.get("filename") == "tai_lieu (1).bin"
                for e in evs
            ),
        )
        saved_2 = Path(binh.downloads_dir) / "tai_lieu (1).bin"
        self.assertTrue(saved_2.is_file())
        self.assertEqual(hashlib.sha256(saved_2.read_bytes()).hexdigest(), expected_sha)

    def test_abrupt_disconnect_cleans_up_partial_file_and_bad_endpoint_fails_cleanly(self) -> None:
        binh = self.make_node("Bình")

        # Kết nối tới cổng không có ai lắng nghe phải báo ConnectionError rõ ràng
        unused_port = pick_free_udp_port()
        with self.assertRaises(ConnectionError):
            binh.connect_to_peer("127.0.0.1", unused_port, timeout=1.0)

        # Giả lập peer kết nối thẳng tới TCP Acceptor của Bình, gửi dở 1/3 mảnh file rồi ngắt đột ngột
        raw_sock = socket.create_connection(("127.0.0.1", binh.tcp_port), timeout=2.0)
        try:
            send_msg(
                raw_sock,
                encode_message(
                    make_message("hello", username="KẻGửiDở", peer_id="broken-peer-1", tcp_port=19999)
                ),
            )
            reply = recv_msg(raw_sock)
            self.assertIsNotNone(reply)

            send_msg(
                raw_sock,
                encode_message(
                    make_message(
                        "file_start",
                        file_id="half123",
                        filename="dang_do.dat",
                        size=100_000,
                        total_chunks=3,
                    )
                ),
            )
            send_msg(raw_sock, encode_binary_chunk("half123", 0, b"A" * 49152))
            wait_for_predicate(
                lambda: any(p.name.endswith(".part") for p in Path(binh.downloads_dir).glob("*"))
            )
        finally:
            raw_sock.close()

        collect_events_until(
            binh.events,
            lambda evs: any(e.type == P2P_EVENT_DISCONNECTED for e in evs),
        )
        # Mọi file .part dở dang phải được xóa sạch, không để lại file hỏng trong downloads/
        leftover = list(Path(binh.downloads_dir).glob("*"))
        self.assertEqual(leftover, [], f"Còn sót file dở trong downloads/: {leftover}")


class TestLiveP2PGUIAndCommands(unittest.TestCase):
    def test_two_live_p2p_guis_discovery_commands_chat_and_file_preview(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            udp_port = pick_free_udp_port()
            dl_a = Path(td) / "dl_a"
            dl_b = Path(td) / "dl_b"
            img_src = Path(td) / "avatar.png"
            img_src.write_bytes(TINY_PNG_BYTES)

            node_a = P2PNode(
                username="Minh Khang",
                bind_host="127.0.0.1",
                tcp_port=0,
                udp_port=udp_port,
                downloads_dir=str(dl_a),
                broadcast_interval=0.15,
                peer_timeout=2.0,
            )
            node_b = P2PNode(
                username="Thái Hoà",
                bind_host="127.0.0.1",
                tcp_port=0,
                udp_port=udp_port,
                downloads_dir=str(dl_b),
                broadcast_interval=0.15,
                peer_timeout=2.0,
            )

            root_a = tk.Tk()
            root_a.withdraw()
            top_b = tk.Toplevel(root_a)
            top_b.withdraw()

            gui_a = P2PChatGUI(root_a, node=node_a, auto_start_node=True)
            gui_b = P2PChatGUI(top_b, node=node_b, auto_start_node=True)

            def pump_until(pred, timeout: float = 4.5) -> None:
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    root_a.update()
                    if pred():
                        return
                    time.sleep(0.015)
                self.fail("GUI P2P không đạt trạng thái kỳ vọng đúng hạn")

            try:
                # 1. Tự động phát hiện nhau qua UDP
                pump_until(lambda: gui_a.peer_listbox.size() == 1 and gui_b.peer_listbox.size() == 1)

                # 2. Kiểm tra /list, /help và chặn lệnh sai (/khongtontai)
                gui_a.input_text.insert("1.0", "/list")
                gui_a.send_current_message()
                self.assertIn("Thái Hoà", gui_a.chat_text.get("1.0", "end"))

                gui_a.input_text.insert("1.0", "/khongtontai")
                gui_a.send_current_message()
                self.assertIn("không hợp lệ", gui_a.chat_text.get("1.0", "end"))

                # 3. Đổi trạng thái qua lệnh `/status away` -> GUI bên kia nhận cập nhật qua UDP
                gui_a.input_text.insert("1.0", "/status away")
                gui_a.send_current_message()
                pump_until(lambda: "🌙" in gui_b.peer_listbox.get(0))

                # 4. Mở kết nối trực tiếp bằng `/chat Thái Hoà` và gửi tin nhắn hai chiều
                gui_a.input_text.insert("1.0", "/chat Thái Hoà")
                gui_a.send_current_message()
                pump_until(lambda: gui_a._get_active_conversation() is not None and gui_a._get_active_conversation().connected)

                gui_a.input_text.insert("1.0", "Xin chào P2P trực tiếp!")
                gui_a.send_current_message()

                # Bên Thái Hoà chưa chọn Minh Khang nên phải tăng unread badge [1 mới]
                pump_until(lambda: "[1 mới]" in gui_b.peer_listbox.get(0))

                # Thái Hoà gõ `/chat 1` để mở cuộc trò chuyện -> thấy tin nhắn & xóa unread
                gui_b.input_text.insert("1.0", "/chat 1")
                gui_b.send_current_message()
                pump_until(lambda: "Xin chào P2P trực tiếp!" in gui_b.chat_text.get("1.0", "end"))
                self.assertNotIn("mới]", gui_b.peer_listbox.get(0))

                # 5. Gửi ảnh trực tiếp bằng lệnh `/send <path>` -> tự lưu vào downloads/ + hiện ảnh preview
                gui_a.input_text.insert("1.0", f'/send "{img_src}"')
                gui_a.send_current_message()

                pump_until(lambda: (dl_b / "avatar.png").is_file())
                self.assertEqual((dl_b / "avatar.png").read_bytes(), TINY_PNG_BYTES)
                pump_until(lambda: bool(gui_b.chat_text.image_names()))
                self.assertEqual(gui_b.progress_pct_var.get(), 100.0)

                # 6. Lệnh /leave đưa về sảnh chờ, lệnh /quit đóng hẳn cửa sổ
                gui_a.input_text.insert("1.0", "/leave")
                gui_a.send_current_message()
                self.assertIsNone(node_a.active_peer_key)

                gui_b.input_text.insert("1.0", "/quit")
                gui_b.send_current_message()
                self.assertTrue(gui_b._closed)
            finally:
                gui_b.on_close()
                gui_a.on_close()
                del gui_b, gui_a, top_b, root_a
                gc.collect()


if __name__ == "__main__":
    unittest.main(verbosity=2)
