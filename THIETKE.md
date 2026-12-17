# Thiết kế máy chủ bằng JSON

Mời bot vào máy chủ Discord bạn quản lý với scope `bot` và `applications.commands`. Cập nhật mã nguồn gồm cả thư mục cogs trên VPS rồi khởi động lại tiến trình bot như thường lệ. Bot đồng bộ slash command khi khởi động. Không gửi token qua Discord hoặc đưa token vào JSON.

1. Cấp cho bot Manage Channels, Manage Roles, View Channels và Send Messages. Đặt vai trò bot phía trên các vai trò cần quản lý. Discord có thể yêu cầu thêm quyền tương ứng khi đặt hạn chế cho luồng. Tài khoản chạy lệnh cần Administrator.
2. Chạy `/mausv` lấy [mẫu JSON](cogs/mau-server.json). Sửa bằng trình soạn thảo UTF-8. Tối đa 128 KiB.
3. Tại máy chủ đích, gọi `/thietke` và chọn tệp trong ô `tep`. Xem cây kênh và mở xem-truoc.txt để kiểm tra từng mục, đặc biệt ID của role được dùng lại. Trong 3 phút, chính người gửi có thể chọn **Áp dụng** hoặc **Hủy**.
4. Kiểm tra bằng chức năng xem máy chủ với từng vai trò. Gán role cho thành viên riêng. Quyền Administrator luôn có thể xem kênh riêng. Lệnh không tự gán role hay chỉnh cấu hình ticket, welcome, giveaway.

## Hợp đồng JSON phiên bản 1

| Trường | Ý nghĩa |
|---|---|
| version | Số nguyên 1 |
| roles | Tối đa 50 vai trò, có thể bỏ qua. Mỗi mục có name, tùy chọn color dạng #RRGGBB và hoist để hiện nhóm riêng. Vai trò mới không được cấp quyền quản trị. |
| categories | 1–50 danh mục. Mỗi mục có name, channels và tùy chọn access. |
| access | Mảng tên role chính xác đã khai báo. Ẩn danh mục và kênh mới với @everyone, cho phép role trong danh sách và bot xem. Bỏ trường này để dùng quyền chung của máy chủ. |
| channels | 1–50 kênh mỗi danh mục. Mỗi kênh có name và type là text hoặc voice. Tên text viết thường, không khoảng trắng. |
| text | Tùy chọn topic tối đa 1024 ký tự, slowmode 0–21600 giây và readonly true/false. Chỉ đọc chặn gửi tin và tạo luồng với @everyone, ngoại trừ bot và quản trị viên. |
| voice | Tùy chọn limit 0–99 người. 0 là không đặt giới hạn. |

Tên dài 1–100 ký tự. Dùng Unicode trực tiếp như “𝗖𝗛𝗔𝗧 • Trò chuyện”. Giữ nguyên dấu tiếng Việt để dễ tìm kiếm. Discord tự chọn font hiển thị theo thiết bị và có thể chuẩn hóa tên. Tệp không hỗ trợ nhúng font, mã thực thi, URL tải tài nguyên hay lệnh xóa.

## Khi áp dụng nhiều lần

- Khớp theo tên, bỏ qua hoa thường, riêng kênh chỉ dò trong danh mục tương ứng. Mục khớp giữ nguyên cả quyền, màu, topic và thứ tự. Tên mới sẽ tạo mục mới. Bot không di chuyển, sửa hay xóa mục cũ. **Quyền mới trong JSON không thay đổi quyền kênh đã có.**
- Nếu role đã có, người giữ role đó được xem kênh mới dùng access tương ứng. Kiểm tra thành viên trước khi xác nhận. Không thêm kênh vào danh mục có thiết lập quyền khác mẫu. Nếu trùng tên mơ hồ, đổi tên và xem trước lại.
- Discord thực hiện từng yêu cầu riêng. Nếu lỗi giữa chừng, kiểm tra nhật ký kiểm toán và chạy lại cùng JSON để bổ sung mục thiếu. Nên chạy một tiến trình bot, tránh chỉnh tay trong lúc tạo. Khi Discord giới hạn tốc độ, tác vụ lớn có thể kéo dài quá thời hạn phản hồi tương tác.
- Kiểm thử cục bộ bằng `python -m unittest discover -s tests -v` sau khi cài requirements.txt. Thử trên máy chủ trống trước khi áp dụng cho cộng đồng thực.
