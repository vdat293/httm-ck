# Hộp IR và hỗ trợ căn camera

Chạy `sh chay_test_server.bat` trên macOS hoặc mở `chay_test_server.bat` trên Windows. Đăng nhập [tại trạm](https://127.0.0.1:8099/mobile/) bằng tài khoản chủ quản, mở **Vận hành tay gắp** và chọn **Camera 1**. Hướng dẫn chứng chỉ và tài khoản nằm trong [tài liệu điện thoại](../mobile/README.md).

## Vận hành

**Hộp IR · Auto liên tục** sử dụng mẫu nâng hộp trên máy, độc lập với bộ mẫu trụ tím. Kiểm tra vùng chuyển động, tư thế HOME và các khay trước khi chạy. Khi cảm biến IR bị chắn, băng dừng để định vị kiện. Mỗi mã cần được xác nhận trên hai ảnh riêng. Có ba lựa chọn xử lý QR.

- **Nâng đọc lại** là mặc định. Nếu vẫn không xác nhận được mã, tay đưa kiện vào ERR để xử lý lại.
- **Đưa thẳng vào ERR** bỏ qua bước nâng đọc lại khi mã trên băng không rõ.
- **Đối chiếu** yêu cầu có mã trên băng và đưa hộp lên camera để kiểm tra lại. Chế độ này không bật khay ERR.

Khi gắp hụt, Auto liên tục có thể thử lại. Khi hộp nằm ngoài vùng dạy, hệ thống có thể nội suy mở rộng. Nếu IR bị chắn và camera thấy băng nhưng không định vị rõ hộp, sau 3,5 giây hệ thống có thể dùng vị trí IR mặc định. Luôn giữ tay và vật cản ngoài vùng làm việc đến khi đã dừng máy. Số chu trình hoàn tất ghi nhận thao tác mở kẹp và về HOME. Camera trên không xác nhận kiện nằm trong khay.

## Chẩn đoán

Mở **Căn camera và hỗ trợ DeepSeek** trên máy điều khiển. Khi băng và tay đã dừng, chọn **Căn mốc trên ảnh** để xem mốc chuẩn màu xanh và vị trí hiện tại màu vàng. Việc vẽ mốc chỉ dùng xử lý tại máy. **Phân tích độ lệch** dùng số đo tại máy và gọi DeepSeek nếu đã có khóa.

Bật **Hỗ trợ Hộp IR khi gắp** trước khi khởi động nếu muốn phân tích nền. Trạng thái góc khó vẫn hiển thị khi tắt tùy chọn này. **Tự phân tích khi Auto bị chặn** gửi một yêu cầu cho mỗi đợt chưa sẵn sàng trong tab hiện tại. DeepSeek chỉ đưa ra chẩn đoán. Góc servo do bộ điều khiển tại máy tính từ dữ liệu hiệu chuẩn.

## Khóa và dữ liệu

Máy chủ ưu tiên biến môi trường `DEEPSEEK_API_KEY`, sau đó đọc `~/.config/httm-ck/deepseek.key`. Giữ khóa ngoài kho mã, đặt quyền 600 trên macOS. Mỗi lần gọi có thể phát sinh phí. Server gửi số đo hình học, trạng thái cảm biến và mẫu góc đã dạy. Ảnh và nội dung QR ở lại trạm. Mất mạng hoặc thiếu khóa thì dùng kết quả tại máy.

Mẫu hiệu chuẩn trong `test_server/teach.sqlite3` chỉ thuộc trạm đã dạy. Công cụ đo `backend/.venv/bin/python -m test_server.ir_box` cần trạm HTTPS đang chạy, tài khoản chủ quản và ảnh đối chiếu đã lưu trong `output/ir-box`. Công cụ không gửi lệnh chuyển động.
