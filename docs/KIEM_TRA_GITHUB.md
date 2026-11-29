# GitHub và quy trình tích hợp — cập nhật 29/11/2026

Repository: [khimbodoi/socket-transport](https://github.com/khimbodoi/socket-transport). Nhánh chính: `main`. Entry point theo đề: `p2p_chat.py`; đa phòng và echo giữ riêng để tham khảo/test hồi quy.

## Những việc được hoàn thiện

- Tích hợp nhánh P2P/UI/P1 và các sửa R01/R02 vào main qua PR với tiêu đề/mô tả tiếng Việt rõ phạm vi và kết quả test.
- Giữ nguyên commit/tác giả từ các đóng góp, không viết lại lịch sử để đổi tiêu đề cũ.
- Bảng lỗi hiện tại: [TRANG_THAI.md](TRANG_THAI.md). D02/D04/D05/D06/D08 có ca P1 đạt; D03/D07 và R01/R02 có PR/log tương ứng. Tracker #3 tiếp tục mở, issue #6 đã đóng.
- README có trạng thái nghiệm thu và đường dẫn changelog, hướng dẫn đóng góp, mẫu báo lỗi/nhận việc và mẫu PR.
- Workflow `Python tests` chạy 47 bài trên Windows/Python 3.13 khi PR hoặc push vào main/branch tích hợp. [Xem kết quả thực tế](https://github.com/khimbodoi/socket-transport/actions). Cấu hình workflow không tự đồng nghĩa một run đã đạt.

## Cách làm việc từ đây

```powershell
git switch main
git pull --ff-only
git switch -c fix/ma-loi-mo-ta
```

Lưu thay đổi chưa commit vào branch riêng trước khi chuyển. Làm một việc có phạm vi rõ, chạy test, cập nhật changelog/tracker, push rồi mở PR vào main. Không force-push hoặc xóa branch người khác để bỏ qua phân kỳ. Xem [CONTRIBUTING.md](../CONTRIBUTING.md).

Không cần merge lại các branch cũ khi commit đã có trong main. Khi có việc mới, tạo branch từ main cập nhật; giữ các branch đã có để nhóm tham khảo, đợt này không xóa branch đóng góp.

## Chưa tuyên bố hoàn tất

- LAN hai máy, ảnh Wireshark, báo cáo 5–10 trang và demo: chủ dự án/nhóm thực hiện sau.
- Branch protection/rulesets, các cài đặt tài khoản, quyền cộng tác viên, license và release/tag không được tự đổi trong đợt này.
- Còn các mục mở trong bảng trạng thái; test xanh không phải chứng nhận không còn bug hoặc đủ điểm học phần.
