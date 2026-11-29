"""R01/R02: leave closes TCP; quitting Tk must not wait for network work."""

from pathlib import Path
import socket
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from p2p_chat import P2PChatGUI
from p2p_node import P2PNode, _PeerSession


class TestP2PShutdown(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.nodes = []
        self.guis = []

    def make_node(self, name):
        node = P2PNode(name, bind_host="127.0.0.1", tcp_port=0,
                       downloads_dir=str(Path(self.temp.name) / name), enable_discovery=False)
        node.start()
        self.nodes.append(node)
        return node

    def make_gui(self, node):
        root = tk.Tk()
        root.withdraw()
        gui = P2PChatGUI(root, node, auto_start_node=False)
        self.guis.append(gui)
        return gui

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail("Timed out waiting for peer state")
            time.sleep(0.005)

    def tearDown(self):
        for gui in self.guis:
            gui.on_close()
            worker = getattr(gui, "_shutdown_thread", None)
            if worker is not None:
                worker.join(4)
                self.assertFalse(worker.is_alive())
        for node in self.nodes:
            node.stop()
        self.temp.cleanup()

    def test_leave_closes_both_ends_and_can_reconnect(self):
        a, b = self.make_node("A"), self.make_node("B")
        key = a.connect_to_peer("127.0.0.1", b.tcp_port)
        a.set_active_peer(key)
        self.wait_for(lambda: bool(b._sessions))
        gui = self.make_gui(a)
        gui.handle_slash_command("/leave")
        self.assertIsNone(a.active_peer_key)
        self.assertFalse(any(c.connected for c in a.get_conversations_snapshot()))
        self.wait_for(lambda: not any(c.connected for c in b.get_conversations_snapshot()))
        a.connect_to_peer("127.0.0.1", b.tcp_port)
        self.wait_for(lambda: bool(b._sessions))
        a.send_chat(key, "reconnected")
        self.wait_for(lambda: any(m.text == "reconnected" for m in b.get_conversations_snapshot()[0].messages))

    def test_disconnect_does_not_wait_for_file_send_lock(self):
        a, b = self.make_node("A"), self.make_node("B")
        key = a.connect_to_peer("127.0.0.1", b.tcp_port)
        session = a._sessions[key]
        session.send_lock.acquire()
        timer = threading.Timer(0.6, session.send_lock.release)
        timer.start()
        try:
            started = time.monotonic()
            self.assertTrue(a.disconnect_peer(key))
            self.assertLess(time.monotonic() - started, 0.2)
            self.assertTrue(session.closed.is_set())
        finally:
            timer.join(2)

    def test_stop_does_not_wait_for_file_send_lock(self):
        a, b = self.make_node("A"), self.make_node("B")
        key = a.connect_to_peer("127.0.0.1", b.tcp_port)
        session = a._sessions[key]
        session.send_lock.acquire()
        timer = threading.Timer(0.6, session.send_lock.release)
        timer.start()
        try:
            started = time.monotonic()
            a.stop()
            self.assertLess(time.monotonic() - started, 0.35)
            self.assertTrue(session.closed.is_set())
        finally:
            timer.join(2)

    def test_quit_destroys_window_without_waiting_for_slow_cleanup(self):
        node = self.make_node("A")
        gui = self.make_gui(node)
        done = threading.Event()

        def slow_stop():
            time.sleep(0.6)
            done.set()

        with patch.object(node, "stop", side_effect=slow_stop) as stop:
            started = time.monotonic()
            gui.handle_slash_command("/quit")
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.2)
            self.assertTrue(gui._closed)
            gui.on_close()
            self.assertTrue(done.wait(2))
            self.assertEqual(stop.call_count, 1)

    def test_disconnect_cancels_writer_while_send_is_in_progress(self):
        node = self.make_node("A")
        sock, peer = socket.socketpair()
        session = _PeerSession("blocked", "B", "127.0.0.1", 5002, "online", sock)
        with node._lock:
            node._sessions["blocked"] = session
        entered = threading.Event()

        def stalled_send(sock, frame):
            # Force an in-progress send without relying on OS buffer sizes.
            entered.set()
            session.closed.wait(0.6)

        with patch("p2p_node.send_msg", side_effect=stalled_send):
            worker = threading.Thread(target=node._send_frame_direct,
                                      args=(session, b"pending"), daemon=True)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                started = time.monotonic()
                node.disconnect_peer("blocked")
                self.assertLess(time.monotonic() - started, 0.2)
                worker.join(0.5)
                self.assertFalse(worker.is_alive())
                self.assertEqual(sock.fileno(), -1)
            finally:
                session.closed.set()
                peer.close()
                worker.join(2)


if __name__ == "__main__":
    unittest.main()
