# LAN Chat & File Sharing (Peer-to-Peer UDP + TCP) — Đồ án Mạng máy tính

[![Python tests](https://github.com/khimbodoi/socket-transport/actions/workflows/tests.yml/badge.svg)](https://github.com/khimbodoi/socket-transport/actions/workflows/tests.yml)

**Trạng thái:** 47/47 bài kiểm thử cục bộ đạt. **LAN hai máy, Wireshark, báo cáo và demo cuối chưa hoàn tất.**

[Trạng thái lỗi và nghiệm thu](docs/TRANG_THAI.md) · [Changelog](CHANGELOG.md) · [Cách đóng góp](CONTRIBUTING.md) · [Báo lỗi/nhận việc](https://github.com/khimbodoi/socket-transport/issues)

Ứng dụng chat và truyền tệp trực tiếp ngang hàng (**Peer-to-Peer — P2P**) trên mạng LAN bằng Python chuẩn (`socket`, `threading`, `tkinter`), giao diện **Modern Dark (Slate / Indigo)** tối giản. Bên cạnh chương trình P2P chính theo đúng đề bài (`p2p_chat.py`), kho mã vẫn giữ đầy đủ mô-đun mở rộng phòng chat SQLite (`chat_server.py` + `gui_client.py`) và bản echo cơ sở (`server.py` + `client.py`).

## 1. Đối chiếu các chức năng P2P theo đề bài

| Hạng mục đề bài | Cài đặt trong dự án |
| --- | --- |
| **1 chương trình P2P duy nhất** | Mọi người dùng đều chạy `p2p_chat.py` (vừa có **TCP Acceptor** lắng nghe kết nối đến, vừa chủ động kết nối TCP trực tiếp tới peer được chọn) |
| **UDP Presence mỗi 3 giây** | `discovery.py` dùng `SOCK_DGRAM` + `SO_BROADCAST` + `SO_REUSEADDR`, phát hiện diện định kỳ mỗi `3.0s` trên cổng UDP `50000` |
| **Bảng Peer & Timeout 10 giây** | Lưu `(name, IP, TCP port, status, last_seen)`, phân biệt nhiều cửa sổ cùng IP theo `(IP, TCP port)` / `peer_id`; tự xóa sau `10.0s` mất tín hiệu (hoặc ngay khi nhận gói `bye`) kèm thông báo online/offline |
| **Trạng thái `online` / `away`** | Thanh chọn nhanh trên thẻ thiết bị ở cột trái (`● Online` / `🌙 Away`) hoặc lệnh `/status online\|away`, phát quảng bá ngay qua UDP |
| **Đa kết nối Peer & `unread count`** | `p2p_node.py` duy trì đồng thời nhiều phiên TCP trực tiếp; lưu lịch sử riêng từng người, tăng huy hiệu đỏ `[N mới]` trên thẻ peer khi nhận tin/file từ người không đang mở chat và xóa về `0` khi mở cuộc trò chuyện |
| **Truyền file P2P + `%` tiến độ + `downloads/`** | Chia mảnh nhị phân `48 KiB` trực tiếp qua TCP P2P, thanh tiến độ phần trăm (`0%..100%`) kèm tốc độ & thời gian ước tính cả gửi lẫn nhận, **tự động lưu vào `downloads/`** chống trùng tên (`tệp (1).ext`), ghi qua file tạm `.part` và **tự xóa file dở khi lỗi/mất mạng** |
| **Vừa truyền file vừa chat** | Luồng gửi file tách riêng, giữ khóa gửi theo từng frame `48 KiB` nên tin nhắn văn bản xen kẽ mượt mà, không đơ giao diện |
| **Bộ lệnh `/` & bắt lỗi lệnh sai** | Hỗ trợ `/list`, `/chat`, `/send`, `/status`, `/help`, `/leave`, `/quit` cùng thao tác GUI tương đương; mọi lệnh `/...` lạ bị chặn và báo trợ giúp ngắn thay vì gửi thành nội dung chat |

---

## 2. Yêu cầu môi trường

- Python 3 có sẵn `tkinter` và `sqlite3` (không bắt buộc cài thư viện ngoài). Kiểm tra nhanh:

```powershell
py -X utf8 -c "import socket, tkinter, sqlite3; print('Environment OK')"
```

- *Tùy chọn*: cài `py -m pip install Pillow` nếu muốn xem trước trực tiếp thêm định dạng ảnh JPEG/WebP (ảnh PNG/GIF hoạt động sẵn bằng Tkinter thuần).

---

## 3. Hướng dẫn chạy chương trình P2P (`p2p_chat.py`)

### 3.1. Chạy thử nhiều người dùng ngay trên 1 máy

Mở **2 hoặc 3 cửa sổ Terminal** tại thư mục dự án (không cần chạy server nào trước):

Terminal 1 — Người dùng 1 (cổng TCP `5001`):

```powershell
py -X utf8 p2p_chat.py --name "Minh Khang" --port 5001
```

Terminal 2 — Người dùng 2 (cổng TCP `5002`):

```powershell
py -X utf8 p2p_chat.py --name "Thái Hoà" --port 5002
```

Terminal 3 — Người dùng 3 (nếu bỏ trống `--port`, chương trình tự chọn cổng trống tiếp theo `5003`...):

```powershell
py -X utf8 p2p_chat.py --name "Khiêm"
```

Sau tối đa `3 giây`, các cửa sổ tự động thấy nhau trong danh sách **PEERS TRÊN LAN** bên trái. Bấm vào tên bạn chat (hoặc gõ `/chat 1`) để mở kết nối TCP trực tiếp, nhắn tin hai chiều và gửi file vào `downloads/`.

### 3.2. Chạy trên 2 máy tính thật cùng mạng LAN / Wi-Fi

1. Kết nối cả 2 máy vào cùng mạng LAN / Wi-Fi (đặt mạng ở chế độ *Private network* trên Windows và cho phép Python qua Windows Firewall khi được hỏi, không cần tắt Firewall).
2. Trên **Máy A**:
   ```powershell
   py -X utf8 p2p_chat.py --name "May A" --port 5001
   ```
3. Trên **Máy B**:
   ```powershell
   py -X utf8 p2p_chat.py --name "May B" --port 5001
   ```
4. Hai máy tự động khám phá nhau qua UDP cổng `50000` (hoặc nhập tay `<IP_của_peer>:<port>` ở mục **KẾT NỐI THỦ CÔNG** góc dưới cột trái).

### 3.3. Hướng dẫn sử dụng giao diện Modern Dark (`p2p_chat.py`)

Giao diện được chia thành các khu vực trực quan, hỗ trợ đặt **2 cửa sổ cạnh nhau** khi test hoặc quay video demo:

- **Cột trái (Sidebar):**
  - **Thẻ thiết bị của bạn:** Hiển thị Tên, **ĐỊA CHỈ CỦA BẠN (`IP:Port`)** bằng font Monospace kèm nút **`⧉ Copy`** để sao chép nhanh sang máy kia, và thanh chọn nhanh **`● Online`** / **`🌙 Away`** (đổi trạng thái và phát UDP ngay lập tức).
  - **PEERS TRÊN LAN:** Danh sách thẻ các peer tự tìm được qua UDP hoặc đang nối TCP. Mỗi thẻ hiện avatar chữ cái đầu, chấm trạng thái (xanh = `Online`, vàng = `Away`, xám = `Offline`), nhãn `⚡ TCP` khi đã thiết lập socket trực tiếp và huy hiệu đỏ **`N mới`** khi có tin chưa đọc. Bấm vào thẻ để mở/chuyển cuộc trò chuyện.
  - **KẾT NỐI THỦ CÔNG:** Nhập trực tiếp `IP:Port` (ví dụ `192.168.1.2:5002`) rồi bấm **`Kết nối`** khi muốn nối thẳng không cần chờ UDP; bấm **`Ngắt`** để đóng phiên TCP hiện tại.
  - **Chân sidebar:** Nút **`📂 downloads/`** mở nhanh thư mục chứa tệp đã nhận và nút **`❓ Trợ giúp`** in bảng lệnh ngay trong khung chat.
- **Vùng chính (Header, Khung Chat & Thanh soạn tin):**
  - **Thanh tiêu đề (Header):** Hiển thị peer đang chat, `IP:Port`, **Badge trạng thái kết nối** (`CONNECTED` xanh lá · `LISTENING` / `CONNECTING…` vàng · `DISCONNECTED` đỏ), nút **`Ngắt`**, nút **`▤ Log`** bật/tắt Network Log và nút **`⛶`** toàn màn hình.
  - **Thanh thông báo (Banner) & Thẻ tiến độ File:** Thông báo lỗi, tin nhắn mới từ peer khác (kèm nút **`Xem`** mở nhanh) và thanh tiến độ `%` + tốc độ truyền file hiển thị gọn phía trên khung chat, không bật popup chặn thao tác.
  - **Khung Chat bong bóng:** Tin gửi đi nằm **bên phải** màu Indigo (`#6366F1`), tin nhận về nằm **bên trái** màu Slate (`#273449`) kèm giờ gửi; bấm **chuột phải** vào bong bóng để sao chép nội dung; tệp ảnh tự xem trước ngay trong khung chat và bong bóng file có nút **`Mở tệp ↗`**.
  - **Thanh nhập liệu ở đáy:** Tự động khóa nút gửi/đính kèm khi chưa có peer hoặc nội dung rỗng (gõ lệnh bắt đầu bằng `/` luôn dùng được kể cả khi ở sảnh chờ). Phím tắt: **`Enter`** gửi, **`Shift+Enter`** xuống dòng, **`Ctrl+L`** ẩn/hiện Network Log, **`F11`** / **`Esc`** bật/tắt toàn màn hình.
- **Khung Network Log ở đáy (ẩn/hiện được):**
  - Ghi lại các sự kiện kỹ thuật theo thời gian thực bằng font Monospace có phân màu theo nhóm (`UDP`, `TCP`, `FILE`, `ERR`) kèm kích thước gói tin & số mảnh `48 KiB`, thuận tiện trình diễn khi demo.

### 3.4. Tham số dòng lệnh của `p2p_chat.py`

| Tham số | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `--name` / `--n` | `Minh Khang` | Tên hiển thị quảng bá trên mạng LAN |
| `--port` / `--p` | Tự chọn `5001..5029` | Cổng TCP lắng nghe kết nối trực tiếp của tiến trình này |
| `--bind` / `--b` | `0.0.0.0` | Địa chỉ IPv4 bind cho TCP Acceptor |
| `--udp-port` / `--u` | `50000` | Cổng UDP Broadcast khám phá hiện diện |
| `--downloads` / `--d` | `downloads` | Thư mục tự động lưu các tệp nhận được |
| `--status` | `online` | Trạng thái khởi đầu (`online` hoặc `away`) |

### 3.5. Danh sách lệnh trong ô chat P2P

| Lệnh | Chức năng |
| --- | --- |
| `/list` | In danh sách peer đang biết (`STT`, `Tên`, `IP:Port`, `online/away`, số tin chưa đọc) |
| `/chat <tên \| STT \| ip:port>` | Chọn peer và mở/chuyển sang hội thoại TCP trực tiếp |
| `/send <đường_dẫn_file>` | Gửi file trực tiếp tới peer đang chat (bỏ trống đường dẫn sẽ mở hộp thoại chọn file) |
| `/status <online\|away>` | Đổi trạng thái hiện diện và phát quảng bá qua UDP ngay lập tức |
| `/leave` | Đóng kết nối TCP với peer hiện tại và quay về sảnh; có thể `/chat` lại |
| `/quit` | Đóng cửa sổ ngay; worker nền đóng TCP/dọn file dở và phát tạm biệt UDP |
| `/help` | Hiện bảng tóm tắt các lệnh hỗ trợ |

### 3.6. Xử lý các lỗi thường gặp (Troubleshooting)

| Tình huống / Lỗi | Nguyên nhân phổ biến | Cách xử lý nhanh |
| --- | --- | --- |
| **Không tự thấy Máy B** (hoặc Máy B thấy Máy A nhưng Máy A không thấy Máy B) | **1. Chưa mở Windows Firewall cho mạng Private:** Wi-Fi đang đặt `Private`, nhưng rule `python.exe` chỉ mới cho phép ở cột `Public` nên chiều nhận UDP `50000` / TCP bị chặn.<br>**2. Bật VPN / Cloudflare WARP:** Card mạng ảo chiếm tuyến broadcast `255.255.255.255`.<br>**3. Wi-Fi công cộng bật AP Isolation:** Router chặn các máy thấy nhau. | - **Chữa cháy tức thì (5 giây):** Xem mục **ĐỊA CHỈ CỦA BẠN** trên Máy B (vd `192.168.1.2:5002`), nhập vào ô **KẾT NỐI THỦ CÔNG** trên Máy A rồi bấm **Kết nối** (hoặc gõ `/chat 192.168.1.2:5002`).<br>- **Mở đúng Firewall trên Windows (khuyến nghị, không cần tắt toàn bộ tường lửa):**<br>  1) Vào **Settings → Network & internet → Wi-Fi** → chọn **Private network** trên cả 2 máy.<br>  2) Mở **Allow an app through Windows Firewall** → bấm **Change settings** → tìm `python.exe` và tích cả cột **Private** → **OK**.<br>  *(Hoặc chạy trong PowerShell Administrator)*:<br>  `Get-NetFirewallApplicationFilter \| Where-Object { $_.Program -like "*python.exe" } \| Get-NetFirewallRule \| Set-NetFirewallRule -Profile Private,Public`<br>  *(Sau khi test xong muốn khóa lại cột Private)*:<br>  `Get-NetFirewallApplicationFilter \| Where-Object { $_.Program -like "*python.exe" } \| Get-NetFirewallRule \| Set-NetFirewallRule -Profile Public`<br>- **Tắt tạm VPN / Cloudflare WARP** trên cả 2 máy khi test LAN.<br>- Nếu Wi-Fi trường/quán chặn giao tiếp giữa 2 máy: dùng điện thoại phát **Hotspot cá nhân** cho cả 2 laptop bắt chung. |
| **Bị lỗi `Address already in use` / `WinError 10048`** | Mở 2 cửa sổ trên **cùng 1 máy** nhưng truyền trùng số `--port` (ví dụ cùng `--port 5001`). | Truyền `--port` khác nhau (`--port 5001`, `--port 5002`) hoặc bỏ tham số `--port` để app tự tìm cổng trống. |
| **Báo không nhận lệnh `py` trên Máy B** | Máy B cài Python không kèm launcher `py.exe` hoặc chưa thêm vào `PATH`. | Đổi `py` thành `python`: `python -X utf8 p2p_chat.py --name "May B" --port 5002`. Nếu vẫn lỗi, cài lại Python và tích **Add python.exe to PATH** (giữ nguyên mục **tcl/tk**). |
| **Kết nối bị từ chối (`ConnectionRefusedError`) hoặc hết thời gian chờ** | Nhập sai `IP:Port`, máy kia chưa bật `p2p_chat.py`, hoặc khác lớp mạng Wi-Fi. | Bấm nút **`⧉ Copy`** trên máy đích để lấy đúng `IP:Port`, đảm bảo 2 máy chung 1 Wi-Fi và đã mở Firewall cho Python. |
| **Gõ tiếng Việt hiện ô trắng nhỏ trong khung nhập** | Đặc trưng của bộ gõ `VIE` tích hợp Windows 11 khi ghép từ trên Tkinter (`Tcl/Tk 8.6`). | Bấm **`Win + Space`** chuyển sang `ENG` rồi dùng **UniKey / EVKey** để gõ tiếng Việt nội tuyến mượt mà (nếu giữ `VIE` thì bấm `Space` sau mỗi từ). |
| **Không gửi được file hoặc file dở biến mất** | Tệp vượt giới hạn `5 MiB` (`MAX_FILE_SIZE`), đường dẫn sai, hoặc đứt kết nối giữa chừng. | Chọn tệp `<= 5 MiB`; khi mất mạng giữa chừng ứng dụng tự động xóa file tạm `.part` trong `downloads/` để tránh file hỏng — kết nối lại và gửi lại tệp. |

---

## 4. Kiến trúc luồng & Giao thức (Tóm tắt phục vụ Báo cáo / Wireshark)

### 4.1. Mô hình đa luồng trên mỗi Peer (`p2p_chat.py`)
- **Luồng giao diện chính (Tkinter Main Thread):** Vẽ giao diện Modern Dark (Slate/Indigo) với bong bóng tin nhắn và khung Network Log, đọc sự kiện từ `node.events` mỗi `40ms`, không bao giờ gọi I/O mạng chặn luồng.
- **3 luồng UDP Discovery (`discovery.py`):**
  1. `udp-presence-broadcaster`: Phát JSON `LANCHAT_UDP_V1` mỗi `3.0s` (hoặc ngay khi đổi `online`/`away` bằng `Event`).
  2. `udp-presence-listener`: `recvfrom()` cập nhật bảng `_peers` dưới khóa `threading.Lock`.
  3. `udp-peer-reaper`: Quét mỗi `0.5s`, loại peer có `now - last_seen > 10.0s`.
- **Các luồng TCP P2P (`p2p_node.py`):**
  1. `p2p-tcp-acceptor`: Lắng nghe kết nối TCP đến trên `(--bind, --port)`.
  2. Mỗi kết nối peer có cặp `p2p-send-<id>` (đọc hàng đợi gửi 256 frame) và `p2p-recv-<id>` (đọc frame liên tục bằng `transport.recv_msg()`).
  3. Mỗi lượt gửi file tạo worker `p2p-file-send-<file_id>` chia mảnh `48 KiB`, phối hợp với `send_lock` theo từng frame để không chặn tin nhắn chat.

### 4.2. Đặc tả gói tin trên dây
- **Khám phá UDP (`SOCK_DGRAM`, cổng `50000`):**
  ```json
  {"magic":"LANCHAT_UDP_V1","event":"presence","peer_id":"...","name":"Minh Khang","tcp_port":5001,"status":"online","lan_ip":"192.168.1.10"}
  ```
  *(Tương thích đọc cả định dạng chuỗi demo `HELLO|<name>|<tcp_port>|<status>`).*
- **Framing TCP (`transport.py`):**
  `[4 byte độ dài payload unsigned big-endian][payload tối đa 65536 byte]`, đọc đủ byte bằng `recv_exact()` xử lý phân mảnh/gộp gói TCP.
- **Điều khiển & truyền file trên TCP (`protocol.py`):**
  - Bắt tay 2 chiều: JSON `hello` (`username`, `peer_id`, `tcp_port`, `status`).
  - Tin nhắn & trạng thái: JSON `chat`, `status_update`, `bye`, `error`.
  - Truyền file nhị phân: `file_start` (`file_id`, `filename`, `size`, `total_chunks`) → chuỗi frame nhị phân `\x89BIN[1B len][file_id][4B chunk_index][dữ liệu <= 48 KiB]` → `file_end` → phản hồi `file_saved`.

### 4.3. Gợi ý bộ lọc Wireshark khi chụp minh chứng
- Bắt gói **UDP Presence Broadcast**: `udp.port == 50000`
- Bắt gói **TCP Three-Way Handshake (`SYN`, `SYN-ACK`, `ACK`) & truyền Chat/File**: `tcp.port == 5001` (thay `5001` bằng cổng `--port` của peer nhận).

---

## 5. Cấu trúc mã nguồn

```text
p2p_chat.py                 Chương trình P2P chính (Giao diện Modern Dark + Network Log + lệnh /list, /chat, /send, /status, /help, /leave, /quit)
discovery.py                UDP Broadcast presence (3s), bảng peer, online/away & hết hạn 10s
p2p_node.py                 TCP Acceptor, đa kết nối peer, lịch sử/unread, truyền file % & tự lưu downloads/
transport.py                Framing TCP dùng chung (header 4 byte big-endian, recv_exact, MAX_SIZE = 64 KiB)
protocol.py                 Kiểm tra schema JSON UTF-8 và đóng gói mảnh file nhị phân 48 KiB
test_p2p_lan_chat.py        Bộ kiểm thử tự động toàn diện cho UDP Discovery, P2P Node và 2 GUI P2P thật
chat_server.py + storage.py Mô-đun mở rộng: Server đa phòng Public/Private, Admin, SQLite & thu hồi tin
gui_client.py + network_client.py Giao diện Client cho mô-đun mở rộng đa phòng
server.py + client.py       Bản TCP echo dòng lệnh ban đầu
```

*(Để chạy lại mô-đun mở rộng đa phòng Client–Server cũ: bật `py -X utf8 chat_server.py --p 65433` rồi mở `py -X utf8 gui_client.py --p 65433 --name "An"`).*

---

## 6. Kiểm thử tự động

Chạy toàn bộ **47 bài kiểm thử** (6 bài P2P/UDP, 5 bài hồi quy leave/shutdown và 36 bài trước đó):

```powershell
py -X utf8 -m unittest -v test_p2p_lan_chat test_client_integration test_regression test_network_lifecycle test_ui_send_queue test_p1_fixes test_p2p_shutdown
```

Chỉ chạy riêng bộ kiểm thử P2P chuẩn đề:

```powershell
py -X utf8 -m unittest -v test_p2p_lan_chat
```


## 7. Trạng thái nghiệm thu ngày 29/11/2026

- R01 (`/leave` còn giữ TCP) và R02 (thoát GUI đợi khóa gửi) đã sửa; xem bảng trạng thái để đối chiếu bản tích hợp hiện tại. Theo dõi [issue #6](https://github.com/khimbodoi/socket-transport/issues/6).
- `/leave` đóng đúng session hiện tại; peer bên kia nhận EOF và có thể kết nối lại. `/quit` không chờ gửi TCP `bye`: đóng socket để hủy I/O, dọn mạng/đợi thread ở worker nền không đụng widget Tk.
- Cửa sổ đóng trước khi cleanup mạng hoàn tất; worker không phải daemon để tiến trình có thời gian dọn tài nguyên. Tin/file đang gửi có thể bị hủy khi người dùng ngắt, không tự gửi lại.
- Kết quả cục bộ: 47/47 đạt. [Biên bản TXT](docs/KET_QUA_P2P_20261129.txt), [log](docs/kiem-thu/p2p-full-20261129.txt).
- **LAN hai máy thật: chưa thử, chủ dự án thực hiện sau.** Báo cáo 5–10 trang và ảnh Wireshark UDP/TCP handshake chưa được coi là đã hoàn tất. Kết quả localhost không thay cho demo hai máy.


## 8. Đóng góp và theo dõi thay đổi

Lịch sử commit giữ nguyên tác giả. [ndmk-us](https://github.com/ndmk-us) đóng góp giao diện, bản sửa P1 và kiến trúc P2P/discovery; [khimbodoi](https://github.com/khimbodoi) thực hiện nền transport, tích hợp và các đợt sửa/kiểm thử cùng Codex. Chi tiết phần làm của chủ dự án và hỗ trợ AI được ghi trong PR/changelog, không thay thế review của nhóm.

Dùng mẫu issue để báo lỗi/nhận việc và mẫu PR để ghi hành vi trước/sau, lệnh test, log và mục chưa thử. Workflow `Python tests` chạy trên Windows/Python 3.13 cho PR và các branch tích hợp; xem badge/Actions để biết trạng thái thực tế. Badge CI không đại diện cho thử LAN hai máy.
