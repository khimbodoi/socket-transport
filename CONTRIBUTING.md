# Cách làm việc trong nhóm

## Bắt đầu từ main mới nhất

```powershell
git switch main
git pull --ff-only
git switch -c fix/ma-loi-mo-ta-ngan
```

Nếu có thay đổi chưa commit, lưu vào branch riêng trước khi chuyển/pull. Không force-push, reset hoặc xóa branch của người khác để xử lý phân kỳ.

## Một việc, một PR rõ ràng

1. Xem [bảng trạng thái](docs/TRANG_THAI.md) và issue trước khi sửa để tránh làm trùng. Nhóm thống nhất người nhận việc, không tự nhận hộ người khác.
2. Giữ mã Dxx/Rxx khi trao đổi. Ghi ca tái hiện hoặc tiêu chí quan sát được trước khi sửa.
3. Sửa phần cần thiết, chạy bài liên quan và bộ tổng hợp trước tích hợp. GUI/P2P dùng cùng giao thức trên các instance.
4. Push branch và mở PR vào `main`. Mô tả hiện tượng trước/sau, test thực chạy, phần còn thiếu; cập nhật changelog và tracker.
5. Review diff và Actions. Merge khi các kiểm tra liên quan đạt; mọi người cập nhật main sau merge. Giữ commit/tác giả gốc khi tích hợp đóng góp; không viết lại lịch sử chỉ để đổi tiêu đề cũ.

Ví dụ tiêu đề: `Sửa R01: /leave đóng TCP và cho phép kết nối lại`. Commit có thể dùng tiếng Việt hoặc dạng `fix(p2p): ...`, nhưng cần mô tả đúng hành vi.

## Kiểm thử

```powershell
python -X utf8 -m unittest -v test_p2p_lan_chat test_client_integration test_regression test_network_lifecycle test_ui_send_queue test_p1_fixes test_p2p_shutdown
```

Hiện có 47 bài, cần Tkinter/màn hình cho các bài GUI. Không chạy `unittest discover` tùy tiện: `test_oversize.py` là script mạng độc lập có thao tác khi import. Không commit `downloads/`, DB, file `.part`, cache Python hoặc dữ liệu cá nhân.

Workflow Windows chạy bộ test trên khi push vào main/branch tích hợp hoặc mở PR. Actions xanh chỉ xác minh môi trường runner và test đã định nghĩa; không thay thế LAN hai máy, Wireshark hoặc báo cáo nộp.

## Đóng lỗi và nghiệm thu

Chỉ đánh dấu lỗi đã sửa sau khi ca liên quan đạt trên commit mới. Nếu mới sửa một phần, ghi phần còn lại riêng. Dxx chủ yếu thuộc mô-đun đa phòng; R01/R02 thuộc P2P. Không coi một bộ test cũ đạt là mọi yêu cầu đề đã hoàn tất.

LAN hai máy, Wireshark, báo cáo và demo vẫn là công việc mở cho tới khi có bằng chứng thực tế. Xem [trạng thái dự án](docs/TRANG_THAI.md). Các gợi ý mã/tài liệu từ AI cần người thực hiện đọc hiểu và review; ghi rõ đóng góp trong PR/changelog.
