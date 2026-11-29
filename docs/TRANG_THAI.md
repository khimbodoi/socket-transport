# Trạng thái dự án và lỗi — cập nhật 29/11/2026

Nguồn trạng thái hiện tại cho nhóm. README hướng dẫn chạy, changelog giữ lịch sử, biên bản/log giữ kết quả từng lần. Một mục “đã sửa” nghĩa là đã có bản sửa và ca kiểm chứng, không bảo đảm mọi tình huống đều hết lỗi.

## Bản chính và kiểm thử

- Chương trình chính theo đề: `p2p_chat.py` + `p2p_node.py` + `discovery.py`, mỗi người chạy cùng chương trình, không cần server trung tâm.
- Mô-đun mở rộng đa phòng: `chat_server.py` + `gui_client.py`; echo ban đầu vẫn được giữ riêng.
- Bản P2P sau sửa R01/R02: `83947b0`, 47/47 bài cục bộ đạt. [Log](kiem-thu/p2p-full-20261129.txt). Tích hợp vào main bằng PR, giữ nguyên lịch sử đóng góp.
- Workflow `Python tests` kiểm tra Windows/Python 3.13; trạng thái chạy hiện tại xem ở [Actions](https://github.com/khimbodoi/socket-transport/actions). Không ghi CI đạt trước khi có run hoàn tất.

## Các lỗi có bản sửa và ca kiểm chứng

| Mã | Phạm vi | Trước đây | Bản sửa/bằng chứng |
| --- | --- | --- | --- |
| D02 | Đa phòng | Hai đăng nhập đồng thời có thể cùng tên | Cấp tên và đăng ký session trong cùng khóa; ca 8 client đồng thời đạt trong `test_p1_fixes` |
| D03 | Kết nối GUI đa phòng | Kết nối cũ hoàn tất muộn ghi đè phiên mới | Mã thế hệ và bỏ kết quả cũ; [PR #4](https://github.com/khimbodoi/socket-transport/pull/4), 4 ca hồi quy |
| D04 | Phòng/file | Kick xen giữa kiểm tra và ghi file vẫn cho ghi vào phòng cũ | Kiểm quyền và lưu trong transaction, dọn transfer; ca tranh chấp trong `test_p1_fixes` đạt |
| D05 | Phòng/SQLite | Tin đến muộn tạo lại phòng Private đã xóa thành Public | Không tạo phòng trong đường lưu; kiểm room ID/quyền khi ghi; ca chat/file sau xóa đạt |
| D06 | Thu hồi/lịch sử | Lịch sử đến muộn làm hiện lại tin đã thu hồi | Giữ trạng thái thu hồi theo ID, kiểm lại replay; ca chat/PNG đạt |
| D07 | GUI đa phòng | Callback Tk đợi khóa gửi/mạng | Hàng đợi có giới hạn và worker gửi, hello xác nhận; [PR #5](https://github.com/khimbodoi/socket-transport/pull/5), 7 ca hồi quy |
| D08 | File/lịch sử | Metadata file hợp lệ đầu vào nhưng phản hồi vượt frame | Tên file tối đa 255 byte UTF-8, kiểm ngân sách phản hồi, bỏ qua mục lịch sử lỗi; ca P1 đạt |
| R01 | P2P | `/leave` chỉ bỏ chọn, không đóng TCP | Đóng session, peer nhận EOF, `/chat` lại được; [PR #7](https://github.com/khimbodoi/socket-transport/pull/7) |
| R02 | P2P | Thoát đợi khóa gửi TCP bye và cleanup trên Tk | Đóng socket hủy I/O; một worker cleanup nền, Tk đóng cửa sổ ngay; 5 ca shutdown đạt |

D02/D04/D05/D06/D08 được thêm trong commit `7848d45` của nhánh giao diện/P1. [Issue #6](https://github.com/khimbodoi/socket-transport/issues/6) đã đóng cho R01/R02. [Tracker #3](https://github.com/khimbodoi/socket-transport/issues/3) vẫn mở cho các mục dưới.

## Còn mở / giới hạn cần theo dõi

| Mục | Trạng thái và việc còn lại |
| --- | --- |
| D01 | Đa phòng dùng tên làm định danh/quyền; cần nhóm chốt phạm vi xác thực. Không suy ra P2P đã có tài khoản/TLS |
| D09 | Quota/bộ đệm/TTL của đa phòng chưa nghiệm thu đầy đủ. P2P có kiểm kích thước và file tạm riêng, không dùng kết quả P2P để tự đóng lỗi đa phòng |
| D10 | Miền ID SQLite/exception của đa phòng: chưa có ca chứng minh đã sửa |
| D11 | Kích thước danh sách thành viên/phân trang đa phòng: chưa nghiệm thu đầy đủ |
| Theo dõi D03/D07 | Tác vụ file/sự kiện cũ khi đổi phiên, deadline tổng và xác nhận gửi còn phải xem riêng |
| P2P file_saved | Đã gửi 100% chưa phải xác nhận peer lưu thành công; cần xử lý ACK nếu muốn hiển thị cam kết đó |
| Nhiều NIC/subnet | Ca chống lặp thông báo đạt; chọn endpoint trên LAN/VPN/subnet khác /24 cần thử mạng thật |

## Hồ sơ nghiệm thu theo đề

- [x] Có triển khai UDP discovery 3s/timeout 10s và online/away, test logic cục bộ.
- [x] TCP P2P nhiều peer, lịch sử/unread, framing và GUI nhận trong lúc nhập.
- [x] Truyền file có tiến độ, tự lưu downloads/, xử lý tên trùng và file dở trong các ca đã thử.
- [x] Source, README và bộ kiểm thử tự chạy.
- [ ] **LAN hai máy thật:** chủ dự án làm sau; chưa đánh dấu đạt.
- [ ] Ảnh Wireshark UDP broadcast và TCP three-way handshake kèm giải thích.
- [ ] Báo cáo 5–10 trang theo đề (kiến trúc, thread model, protocol, khó khăn/cách giải quyết).
- [ ] Demo 10 phút trên ít nhất hai máy và bằng chứng phiên bản/mạng/kết quả.

Nhiều instance trên một máy và CI không thay thế các mục thủ công còn mở. Không quy đổi 47 test đạt thành điểm học phần hoặc 100% hoàn thành.
