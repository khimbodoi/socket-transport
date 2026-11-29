# Changelog

Lịch sử thay đổi theo ngày, bản mới nhất ở trên. Chưa phát hành phiên bản có tag. Mã Dxx trỏ tới cùng một vấn đề trong biên bản và kế hoạch sửa; số issue/PR của GitHub là số riêng.

## 2026-11-29 — Tích hợp vào main và hoàn thiện trang dự án

- Tích hợp P2P/UDP, UI và các sửa P1/R01/R02 qua PR; giữ nguyên lịch sử đóng góp.
- Đồng bộ bảng lỗi: D02/D04/D05/D06/D08 có ca P1 đạt, D03/D07 và R01/R02 có log/PR; D01/D09/D10/D11 và các follow-up còn mở. Không xóa kết quả audit lịch sử.
- README thêm trạng thái nghiệm thu, badge Actions và mục đóng góp; thêm CONTRIBUTING, mẫu issue/PR và bảng TRANG_THAI.
- Thêm workflow Windows/Python 3.13 chạy bộ 47 bài khi PR/push. Kết quả run thật xem ở Actions, không tự ghi CI đạt khi chưa chạy xong.
- Run CI đầu phát hiện assertion chiều rộng giả định màn hình lớn. Sửa test để kiểm tra màn hình nhỏ (cửa sổ bị giới hạn theo màn hình) và lớn (minsize chứa nội dung); không bỏ ca GUI hoặc đổi runtime.
- LAN hai máy, Wireshark, báo cáo và demo vẫn ở trạng thái chưa hoàn tất; chủ dự án sẽ làm sau.

## 2026-11-29 — Sửa P2P R01/R02: đóng chat và thoát không đợi gửi

- **R01:** `/leave` nay gọi `disconnect_peer()` cho peer đang mở, xóa tin đang chờ reconnect của hội thoại đó rồi về sảnh. TCP đóng ở cả hai đầu; `/chat` lại hoạt động. Không xóa lịch sử đã có.
- **R02:** bỏ gửi TCP `bye` đồng bộ dưới `send_lock` trong `disconnect_peer()` và `stop()`. Teardown đặt cờ đóng và đóng socket trước khi dọn file để hủy I/O đang chạy. Peer nhận EOF; UDP vẫn có thông báo tạm biệt khi dừng discovery.
- `on_close()` tạo đúng một worker cleanup không phải daemon; các bước vẽ/xóa widget vẫn trên Tk. Cửa sổ đóng ngay, cleanup mạng/đợi thread tiếp tục ở nền. Đóng lặp không tạo worker trùng.
- Thêm 5 bài `test_p2p_shutdown.py`: leave/EOF/reconnect, disconnect và stop khi khóa bận, GUI đóng khi cleanup chậm, và hủy send đang chạy (mô phỏng I/O bằng Event, không dựa kích thước buffer OS).
- Cùng 5 bài không đạt trên runtime cũ `a917711`, đạt trên bản sửa; tổng hợp **47/47 đạt cục bộ**. [Log trước](docs/kiem-thu/p2p-shutdown-before-20261129.txt), [log sau](docs/kiem-thu/p2p-shutdown-after-20261129.txt), [log tổng hợp](docs/kiem-thu/p2p-full-20261129.txt).
- Cập nhật README từ 41/5 bài thành 47 tổng, 6 P2P + 5 shutdown + 36 cũ. [Biên bản TXT](docs/KET_QUA_P2P_20261129.txt), [issue #6](https://github.com/khimbodoi/socket-transport/issues/6).
- **Kiểm thử LAN hai máy để chủ dự án làm sau, trạng thái chưa thử.** Không tuyên bố đã hoàn tất báo cáo/Wireshark hoặc mọi ca biên.

## 2026-11-29 — Bổ sung kiến trúc P2P LAN Chat & File Sharing hoàn chỉnh theo đề bài

### Đã bổ sung & hoàn thiện

- **Chương trình P2P hợp nhất (`p2p_chat.py`):** mỗi người dùng chạy cùng một chương trình với giao diện **Discord Dark Mode**, vừa mở TCP Acceptor riêng (`--port`), vừa kết nối TCP trực tiếp tới peer được chọn mà không cần server trung tâm.
- **Khám phá mạng LAN qua UDP (`discovery.py`):** sử dụng `SOCK_DGRAM` + `SO_BROADCAST` + `SO_REUSEADDR`, phát hiện diện mỗi `3 giây`, quản lý bảng `(name, IP, TCP port, status, last_seen)`, phân biệt nhiều tiến trình cùng IP theo `peer_id`/`(IP, port)`, tự loại peer sau `10 giây` không có tín hiệu (hoặc ngay khi nhận gói `bye`) và thông báo online/offline.
- **Trạng thái hiện diện `online` / `away`:** hỗ trợ đổi trạng thái qua nút góc dưới trái hoặc lệnh `/status online|away` và phát quảng bá tức thời qua UDP.
- **Đa kết nối Peer, lịch sử riêng & `unread count` (`p2p_node.py`):** quản lý đồng thời nhiều phiên TCP trực tiếp trên nền `transport.py` + `protocol.py`, lưu lịch sử riêng từng peer, đếm `unread_count` kèm huy hiệu `[N mới]` cho các cuộc trò chuyện chưa mở và xóa về `0` khi chuyển vào xem.
- **Truyền file P2P trực tiếp + Tiến độ `%` + Tự lưu `downloads/`:** chia mảnh nhị phân `48 KiB`, phát sự kiện phần trăm tiến độ (`0%..100%`) cho cả bên gửi và bên nhận, tự tạo thư mục `downloads/` với tên tệp đã làm sạch chống path traversal và tự đổi tên chống ghi đè (`tệp (1).ext`); ghi qua file tạm `.part` và **tự động xóa file `.part` dở dang** nếu mất kết nối hoặc quá hạn chờ (`D09`); vẫn chat bình thường trong lúc truyền file.
- **Hệ thống lệnh `/` chuẩn đề & kiểm tra lỗi (`p2p_chat.py`, `protocol.py`):** hỗ trợ `/list`, `/chat`, `/send`, `/status`, `/help`, `/leave`, `/quit` (thoát hẳn ứng dụng); chặn mọi lệnh `/...` không hợp lệ để báo trợ giúp ngắn thay vì gửi thành tin nhắn; bổ sung `MAX_USERNAME_BYTES = 128` (`D11`) và dọn dẹp biến Tk trên luồng chính khi đóng cửa sổ.
- **Tài liệu:** cập nhật `.gitignore` (`downloads/`, `*.part`) và `README.md` theo kiến trúc P2P kèm sơ đồ luồng, đặc tả gói tin và bộ lọc Wireshark.

### Kiểm thử

- Bổ sung bộ kiểm thử tự động `test_p2p_lan_chat.py` (5 nhóm kịch bản: UDP presence/away/bye/timeout/trùng tên, đa kết nối TCP + unread count, truyền file có `%` tiến độ + tự lưu `downloads/` + chống ghi đè + chat song song, xóa `.part` khi đứt kết nối + báo lỗi sai endpoint, và 2 cửa sổ `P2PChatGUI` chạy thật với đầy đủ bộ lệnh `/`).
- Toàn bộ **41/41 bài kiểm thử đạt cục bộ** (5 ca P2P mới + 36 ca hiện có).

```powershell
py -X utf8 -m unittest -v test_p2p_lan_chat test_client_integration test_regression test_network_lifecycle test_ui_send_queue test_p1_fixes
```

## 2026-11-29 — Sửa các lỗi P1 (D02, D04, D05, D06, D08) và nâng cấp UI phong cách Discord

### Đã sửa

- **D02 (đăng nhập đồng thời trùng tên):** gộp bước kiểm tra tên trùng và đánh dấu phiên `welcomed = True` vào cùng vùng khóa `_lock` trong `_register_username()` của `chat_server.py`.
- **D04 & D05 (tính nhất quán phòng khi kick/xóa phòng):** bỏ gọi `ensure_room()` trong `save_chat()` và `save_file()`; bổ sung `save_chat_if_allowed()` và `save_file_if_allowed()` kiểm tra tồn tại phòng, đúng phiên bản `rooms.id` (`expected_room_id`), không bị ban và còn là thành viên ngay trong cùng transaction SQLite; dọn `incoming_files` của phòng cũ khi bị kick/rời/xóa phòng.
- **D06 (thu hồi đến trước lịch sử phát lại):** GUI lưu tập `_recalled_ids` kể cả khi chưa có widget nên gói chat/file/ảnh lịch sử đến muộn chỉ hiển thị trạng thái đã thu hồi; phía server kiểm tra lại `is_message_recalled()` trong quá trình phát lại lịch sử.
- **D08 (ngân sách metadata file & phát lại lịch sử):** giới hạn `MAX_FILENAME_BYTES = 255` byte UTF-8 trong `protocol.py`, kiểm tra kích thước phản hồi mở rộng `file_start`/`file_saved` trước khi nhận/lưu, và bọc từng mục trong `_replay_room_history()` để bỏ qua bản ghi cũ lỗi thay vì ngắt cả phiên.
- **Giao diện Discord Dark Mode (`gui_client.py`):** thiết kế lại giao diện tối theo phong cách Discord (Server Rail bên trái, Sidebar kênh văn bản, thẻ trạng thái người dùng kèm avatar góc dưới trái, khung chat tối `#313338`, nút Blurple `#5865F2`, hộp thoại thành viên tối màu) và giữ nguyên toàn bộ cơ chế hàng đợi gửi nền D07.

### Kiểm thử

- Bổ sung 5 ca hồi quy P1 trong `test_p1_fixes.py` (D02 8 client đồng thời, D04 kick tranh chấp lưu file, D05 chat/file sau xóa phòng Private, D06 recall trước lịch sử chat/PNG, D08 giới hạn tên file và bỏ qua bản ghi lịch sử lỗi).
- Toàn bộ **36/36 ca đạt cục bộ** (`test_client_integration`, `test_regression`, `test_network_lifecycle`, `test_ui_send_queue`, `test_p1_fixes`).

```powershell
py -X utf8 -m unittest -v test_client_integration test_regression test_network_lifecycle test_ui_send_queue test_p1_fixes
```

### Phần còn lại

- D01 (xác thực/tài khoản thay cho tên hiển thị) giữ nguyên giới hạn thiết kế demo nhóm tin cậy chờ nhóm thống nhất.
- Các mục P2 còn mở (D09, D11 và phần theo dõi tiếp D03/D07) và kiểm thử LAN hai máy giữ nguyên trạng thái mở.

## 2026-11-28 — Sửa D07: giao diện không chờ khóa gửi/mạng

### Đã sửa

- Chat, vào/rời/xóa phòng, xem thành viên, duyệt/kick, thu hồi và `hello` đều đưa frame vào hàng đợi riêng của kết nối. Worker gửi nền giữ khóa khi ghi socket; callback Tk không đứng chờ khóa gửi.
- Hàng đợi tối đa 128 frame, báo đầy ngay. Khi đầy, giữ nội dung chat, không đặt nhầm cờ mở hộp thoại thành viên và không vô hiệu nút duyệt trước khi xếp hàng thành công.
- Phân biệt **đã nối TCP** và **server đã xác nhận phiên**. GUI chỉ cho gửi chat/lệnh/file sau khi nhận `hello` từ server, tránh file chạy trước đăng ký phiên. Nếu không xếp hàng được `hello`, đóng phiên chưa đăng ký.
- Ngắt kết nối đóng socket và bỏ các frame còn chờ, không đợi gửi `bye` hoặc đợi hàng đợi hết. Server xử lý EOF. Đây là chính sách hủy ngay; tin chưa gửi không được tự gửi lại sau reconnect.
- Kiểm tra lại phiên sau hộp thoại chọn file, vì người dùng có thể đã ngắt/kết nối lại trong lúc hộp thoại mở.
- **Đóng góp:** chủ dự án tự làm hàng đợi gửi và chuyển các lệnh GUI theo hướng dẫn; Codex hoàn thiện thứ tự `hello`, trạng thái phiên, kiểm thử và cập nhật tài liệu theo yêu cầu. Giữ tên hàm nghiệp vụ; `send_payload()` đồng bộ vẫn dành cho worker file, `send_payload_async()` nghĩa là đã xếp hàng, chưa phải server đã nhận.

### Kiểm thử

- Thêm 7 ca `test_ui_send_queue.py`: giao diện phản hồi khi khóa bận, chat đúng nội dung sau thả khóa, 7 lệnh quản lý chỉ xếp hàng, hàng đợi đầy, ngắt khi khóa bận, thứ tự hello/xác nhận, lỗi xếp hàng hello và phiên thay đổi trong hộp thoại file. Một ca có nhiều assertion.
- Ca giữ khóa gửi thất bại đúng lỗi trên GUI cũ của `db50f2a`, rồi đạt trên bản sửa. [Log trước sửa](docs/kiem-thu/d07-before-20261128.txt).
- **7/7 ca D07 đạt; toàn bộ 31/31 đạt cục bộ**, gồm bộ tích hợp, echo, GUI và D03. [Log D07](docs/kiem-thu/d07-20261128.txt), [log tổng hợp](docs/kiem-thu/d07-full-20261128.txt).

```powershell
python -X utf8 -m unittest -v test_client_integration test_regression test_network_lifecycle test_ui_send_queue
```

### Phần còn lại

- D07 đã xử lý việc callback GUI chờ khóa/socket trong phạm vi trên. Chưa bổ sung deadline tổng cho gửi/đăng ký phiên, trạng thái tin “đang gửi/đã nhận”, hoặc retry tự động. Server không trả hello thì GUI vẫn cho ngắt nhưng chưa tự hết hạn chờ phiên.
- D01, D02, D04–D06, D08–D11 vẫn mở. Theo dõi tiếp D03 về tác vụ file đang chạy/sự kiện cũ khi đổi phiên và thử LAN hai máy vẫn mở. Không chạy lại toàn bộ 14 ca audit trong đợt này.
- Theo dõi nhận việc tại [issue #3](https://github.com/khimbodoi/socket-transport/issues/3). Các kết quả D03/audit bên dưới là lịch sử ở thời điểm đó.

## 2026-11-28 — Sửa D03: kết nối lại không bị worker cũ ghi đè

### Đã sửa

- **D03, worker kết nối:** trước đây hủy kết nối A rồi kết nối B, worker A hoàn tất muộn có thể thay socket B hoặc phát lỗi cho lần B. Bây giờ mỗi lần kết nối được cấp `_connection_id`; hủy/dọn kết nối làm mã cũ hết hiệu lực. Worker thành công muộn đóng socket riêng; worker lỗi muộn không đổi trạng thái hoặc báo lỗi cho lần mới.
- Giữ việc kiểm tra mã và cập nhật trạng thái trong cùng `_state_lock`. Đăng ký luồng nhận cùng lúc với socket được chấp nhận.
- **Người thực hiện:** chủ dự án tự sửa `network_client.py`; Codex review, kiểm thử và chuẩn bị bản cập nhật. Không sửa giao thức trên dây, GUI hay quy tắc phòng trong đợt này. Chỉ dọn khoảng trắng cuối dòng khi đóng gói code.

### Kiểm thử

- Ca tái hiện gốc A → hủy → B → kết quả A đến muộn: **đạt 3/3 lần** trên bản người dùng đã lưu.
- Thêm `test_network_lifecycle.py`: 4 ca kiểm tra thành công, timeout, từ chối và lỗi socket đến muộn. Dùng TCP loopback thật, đồng bộ thứ tự bằng Event; không phải chờ mạng ngẫu nhiên.
- Bộ mới **4/4 đạt**; toàn bộ bộ hiện có và bộ mới **24/24 đạt**. Đây là chạy cục bộ, chưa có CI trên GitHub.

```powershell
python -X utf8 -m unittest -v test_network_lifecycle
python -X utf8 -m unittest -v test_client_integration test_regression test_network_lifecycle
```

Đã xác nhận ca hồi quy thất bại đúng lỗi trên code cũ tại `ac3c505`, rồi đạt trên bản sửa. [Log trước sửa](docs/kiem-thu/d03-before-20261128.txt).

Log: [D03](docs/kiem-thu/d03-20261128.txt), [toàn bộ 24 bài](docs/kiem-thu/d03-full-20261128.txt). Test tự dùng port trống, không cần mở server trước; bộ tổng hợp cần Tkinter và màn hình cho bài GUI.

### Còn mở

| Mã | Mô tả để nhóm nhận biết | Trạng thái |
| --- | --- | --- |
| D01 | Người khác dùng lại tên offline có thể nhận quyền/lịch sử gắn với tên đó | Chờ chốt phạm vi xác thực |
| D02 | Hai người đăng nhập đồng thời có thể được cấp cùng tên | Chưa sửa |
| D04 | Người bị kick vẫn có thể hoàn tất ghi file nếu kick xen giữa kiểm tra và lưu | Chưa sửa phần đồng thời |
| D05 | Chat chờ lưu có thể tạo lại phòng Private vừa xóa thành Public | Chưa sửa |
| D06 | Lịch sử đến muộn có thể làm tin đã thu hồi xuất hiện lại | Chưa sửa |
| D07 | Gửi chat đợi khóa file trên luồng Tk, giao diện đứng chờ | Chưa sửa |
| D08 | Thông tin file quá dài làm phản hồi/lịch sử vượt frame | Chưa sửa |
| D09 | Bộ đệm file thiếu kiểm tra số byte khai báo, quota và hạn chờ đầy đủ | Chưa sửa |
| D10 | ID ngoài miền SQLite gây exception ở worker của client | Chưa sửa |
| D11 | Danh sách thành viên có tên dài vượt giới hạn frame | Chưa sửa |
| D03 — theo dõi tiếp | Tác vụ gửi file đang chạy và sự kiện đã xếp hàng khi đổi phiên | Chưa xác minh đầy đủ; không thuộc phần đã đóng trong đợt này |
| LAN | Kiểm thử trên hai máy thật | Chưa thử vì chưa có máy thứ hai |

**24 bài đạt không có nghĩa các mục đang mở đã hết lỗi.** Chưa chạy lại toàn bộ 14 ca chuyên sâu sau bản sửa này; giữ nguyên bằng chứng lịch sử bên dưới. Chi tiết ưu tiên/tiêu chí: [kế hoạch sửa](docs/KE_HOACH_FIX.md). Nhận việc và theo dõi bằng checklist tại [issue #3](https://github.com/khimbodoi/socket-transport/issues/3); liên kết PR sửa sẽ được ghi tại issue.

## 2026-11-28 — Kiểm thử chuyên sâu, lập kế hoạch

- [PR #2](https://github.com/khimbodoi/socket-transport/pull/2): bổ sung biên bản, kế hoạch sửa và kiểm tra GitHub; không sửa runtime.
- Runtime được kiểm tra: `3347aa2`. Bộ hiện có đạt 20/20; bộ chuyên sâu 14 ca có 3 đạt và 11 không đạt, lặp lại qua ba lần chạy. Các mã D01–D11 được ghi nhận ở thời điểm này; D12 dọn widget đạt, không tính là bug.

## 2026-11-27 — Tích hợp ứng dụng chat với nền transport

- [PR #1](https://github.com/khimbodoi/socket-transport/pull/1): tích hợp branch `feat/giao-dien-chat`, giữ bản echo và bổ sung tài liệu/test. Chức năng gồm GUI, chat nhiều người, phòng Public/Private, quản trị, file/ảnh, SQLite và thu hồi.
- Đã sửa: chat quá dài sau khi server bổ sung metadata; tạo Private khi chưa kết nối; JSON `type` sai kiểu; gửi trước `hello` hoặc gửi lại `hello`; bổ sung kiểm tra chunk và kích thước file.
- Đã thêm kiểm tra quyền trước khi hoàn tất file sau kick. Kiểm thử sau đó cho thấy vẫn còn trường hợp đồng thời D04, vì vậy không coi vấn đề này đã xử lý hoàn toàn.
- Bộ tích hợp 20/20 đạt trong phạm vi lúc đó. Xem [biên bản](docs/KET_QUA_KIEM_THU.md) để biết giới hạn và các phát hiện sau tích hợp.

## Quy ước cập nhật tiếp

Mỗi PR ghi mã lỗi, biểu hiện trước/sau, người thực hiện, lệnh và kết quả test, phần chưa xử lý. Cập nhật changelog, checklist issue và kế hoạch cùng đợt; không tự gán việc cho thành viên khi nhóm chưa thống nhất. Chỉ đánh dấu đã sửa khi có bằng chứng kiểm thử. Giữ kết quả kiểm thử cũ để biết lỗi được phát hiện và sửa ở thời điểm nào.
