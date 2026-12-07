# Firmware (ESP32-S3)

Thư mục này chứa firmware chính thức và file tham chiếu phần cứng cho vi điều khiển **ESP32-S3**.

## Cấu trúc
- `smart_logistics_esp32/smart_logistics_esp32.ino`: **Firmware chính thức** cho hệ thống phân loại bưu kiện thông minh (đồng bộ 100% giao thức UART với `backend/app/hardware/esp32_serial.py`).
- `reference/robot_teaching_web.ino`: File `.ino` mẫu gốc giữ nguyên để đối chiếu sơ đồ chân dây và cấu hình thiết bị.

## Tóm tắt kết nối phần cứng
- **PCA9685 (I2C `0x40`):** `SDA = GPIO 10`, `SCL = GPIO 11` → 5 servo cánh tay (`0..4`):
  - `0: Base`, `1: Shoulder (TD-8135MG 35kg, giới hạn xung 1000..2000 µs)`, `2: Elbow`, `3: Wrist`, `4: Tool Rotate`.
- **Servo kẹp (ID `5: Gripper`):** xuất PWM trực tiếp trên **`GPIO 7`** của ESP32-S3 (LEDC 50 Hz, 14-bit, `470..2400 µs`).
- **BTS7960 (Động cơ băng tải JGB37-545):** `RPWM = GPIO 2`, `LPWM = GPIO 4` (`R_EN/L_EN = 5V`, PWM 5 kHz 8-bit).
- **Hall Encoder (330 PPR):** `ENC_A = GPIO 5`, `ENC_B = GPIO 6` (PCNT 4x quadrature + PID).
- **Cảm biến tiệm cận LM393:** tín hiệu số `DO` vào `GPIO 19` khi dùng cổng USB-to-UART, hoặc `GPIO 18` khi bật USB CDC native (Active-LOW, debounce 80 ms). Dùng chung GND và bảo đảm chân DO tương thích mức 3,3 V.

## Hướng dẫn nạp code (Arduino IDE)
1. Cài Board package: **esp32 by Espressif Systems (phiên bản 3.x)**.
2. Chọn board **ESP32S3 Dev Module**. Với cổng USB-to-UART, đặt **USB CDC On Boot: Disabled**. Với cổng USB native, dùng **Enabled** và đấu DO vào GPIO18 nếu chân này còn trống.
3. Cài thư viện qua Library Manager: **Adafruit PWM Servo Driver Library**.
4. Mở file `smart_logistics_esp32/smart_logistics_esp32.ino`, chọn đúng cổng Serial và nhấn **Upload**.
5. Mở Serial Monitor ở **115200 baud** (Newline), gõ `PING` → mạch trả về `PONG` là sẵn sàng kết nối với Backend.

## Dùng chung UART cho backend và test server

Chỉ để một tiến trình giữ cổng COM. Đóng Serial Monitor và ngắt kết nối `test_server` trước khi chạy backend với thiết bị thật. Đặt `SERIAL_PORT=COMx` theo cổng trên Windows và `ESP32_MOCK_MODE=false` trong cấu hình của backend. Tốc độ vẫn là 115200.

Backend hỏi `PROTO?` để nhận `PROTO:2`, đồng bộ lại trạng thái tay và băng chuyền, rồi mới cho phép điều khiển. Với lệnh phân loại `RUNID:<id>:<bước>`, ESP32 trả `ACK:<id>` khi nhận lệnh và `DONE:<id>` khi chạy hết chuỗi. Backend lưu `PENDING_SORT` trong lúc chờ. Lỗi, mất liên lạc hoặc khởi động lại đưa bản ghi đang chờ sang `MANUAL_REVIEW`. Sau khi kết nối lại, backend đọc trạng thái mới và chờ lệnh mới.

Firmware hỗ trợ `LINK:PING` để phát hiện mất liên lạc. Khi bộ đếm đã được bật và quá 4,5 giây thiếu heartbeat, ESP32 dừng băng chuyền và ngừng phát các bước chuyển động tiếp theo. Khi thử trên thiết bị, kiểm tra lần lượt `STOP` trong lúc về HOME, `STOP` trong lúc nhích servo, và rút cáp trong lúc băng chuyền chạy ở tốc độ thấp. Quan sát trạng thái sau khi cắm lại.

## Chỉnh tay theo XYZ và mở đóng kẹp

Dừng băng chuyền và mở **Thử tay và kẹp bằng tay** trên web. Dùng các nút `−`/`+` cạnh từng khớp để chỉnh góc theo bước 2°, 5° hoặc 10°. Các nút này dùng lệnh `GETPOS` và `SERVO`, nên dùng được với firmware cũ hỗ trợ hai lệnh đó. Để dạy kẹp, mở **Dạy độ mở và đóng**, dùng nút `−3°`/`+3°` để căn độ mở, rồi bấm **Lưu góc mở**. Căn độ đóng theo mẫu vật và bấm **Lưu góc đóng**. Sau đó hai nút **Mở kẹp** và **Đóng kẹp** dùng lại hai góc đã lưu qua servo 5.

Để dùng XYZ, nạp firmware hỗ trợ lệnh `ARM:MOVE` và nhập số đo tay thật trong **Hiệu chuẩn tay một lần để dùng XYZ**. Đo theo tâm trục mỗi khớp. Từ một tư thế đã đo, lấy góc servo làm mốc rồi nhập các góc vật lý, chiều và giới hạn từng khớp. Gốc X/Y ở tâm đế, Z đo từ mặt bàn. Góc vai dương khi nâng đoạn vai–khuỷu lên, còn góc khuỷu và cổ tay dương khi quay đoạn phía sau lên trong mặt phẳng của cánh tay.

Dùng **Đọc vị trí** rồi thử từng bước nhỏ. Bảng XYZ giữ hướng nghiêng của kẹp tại đầu mỗi lệnh và giữ nguyên servo xoay kẹp, servo đóng mở. Các số mm được tính từ góc lệnh và kích thước đã hiệu chuẩn. Đo và kiểm tra hướng của từng trục trước khi đưa kẹp tới gần vật, băng chuyền hoặc khay.

Khi góc lệnh đổi trên web nhưng tay đứng yên, gửi `ARM:DIAG` trong ô lệnh UART. Firmware đọc PCA9685 ở địa chỉ `0x40`, kiểm tra thanh ghi chế độ, bộ chia tần số và số kênh đang lưu giá trị PWM đúng với góc lệnh. Nếu các thanh ghi khớp mà tay vẫn đứng yên, kiểm tra điện áp V+/GND ở giắc servo khi có tải, mức chân OE và xung ngay trên chân tín hiệu servo. Thanh ghi PWM xác nhận cấu hình trong chip. Điện áp nguồn, xung tại giắc và góc cơ khí cần đo trực tiếp.

## Kiểm tra IR khi băng chuyền dừng

Web tự đọc UART và hiển thị GPIO, mức tín hiệu IR, trạng thái băng chuyền và RPM. Có thể dùng nút **Đọc trạng thái IR** hoặc lệnh Serial `SENSOR:STATUS` để đọc ngay. Với module Active-LOW, ESP32 báo `level=HIGH,active=0` khi trống và `level=LOW,active=1` khi có vật. Nếu web báo firmware chưa hỗ trợ đọc chân, nạp firmware trong thư mục này trước khi kiểm tra mức tín hiệu. Nếu mức không đổi, kiểm tra LED báo ngõ ra trên module (nếu có), dây DO, GND và khoảng cách phát hiện.

IR 1 báo vật đầu vào bằng `SENSOR:BLOCK` và `SENSOR:CLEAR`. Trong **Băng chuyền và cảm biến IR**, dùng các nút riêng để chọn chiều, áp dụng tốc độ, chạy và dừng. Nếu có `BELT_STALL`, quan sát băng chuyền và đối chiếu RPM. Băng chuyền đứng cần kiểm tra truyền động và nguồn động cơ. Băng chuyền quay trong khi RPM vẫn gần 0 cần kiểm tra xung và dây A/B của encoder.

## Thử camera, đọc mã và định vị

Sau khi nạp firmware, ESP32 chờ lệnh bật băng chuyền. Cắm camera trước khi khởi động máy chủ thử nghiệm từ thư mục gốc. Trên Windows, dùng `backend\.venv\Scripts\python.exe test_server\server.py` nếu môi trường Python nằm trong `backend\.venv`. Trên macOS, dùng `backend/.venv/bin/python test_server/server.py`. Mở `http://localhost:8099` và chọn nguồn cho Camera 1. Trên Windows, kiểm tra ảnh Camera 1 sau khi thay cổng USB hoặc đổi thứ tự cắm, vì OpenCV nhận camera theo chỉ số. Chụp lại nền và hiệu chuẩn nếu thiết bị hoặc góc nhìn đã đổi.

1. Trong **Camera và đọc mã**, đưa QR hoặc mã vạch vào khung rồi đối chiếu mã vận đơn và vùng phân loại.
2. Dừng băng chuyền và đưa cánh tay ra khỏi ảnh. Trong **Định vị vật trên ảnh**, bấm **Chụp nền trống**. Đặt một vật vào khung rồi bấm **Thử định vị** để xem khung bao và tâm theo pixel. Khung nét đứt báo vật chạm mép vùng quan sát.
3. Để xem tọa độ theo mm, đánh dấu bốn góc của hình chữ nhật đã đo trên cùng mặt phẳng với tâm vật. Chọn theo thứ tự gốc, +X, góc đối diện, +Y. Nhập kích thước hai cạnh, lưu hiệu chuẩn rồi thử lại. Với mẫu trụ nắp trắng, có thể bật **Lấy tâm mặt nắp sáng**.

## Ghi và đối chiếu điểm mẫu

1. Chụp nền trống. Dừng băng chuyền, đặt một vật trong Camera 1 và bấm **Chụp vật** khi kẹp còn ngoài ảnh.
2. Nhích tay bằng bảng **Thử tay và kẹp bằng tay**, rồi bấm **Lưu tư thế phía trên**. Hạ kẹp tới điểm tiếp xúc rồi bấm **Lưu điểm gắp và ảnh**.
3. Lặp lại ở ít nhất ba vị trí không thẳng hàng. Đặt một vật cùng kiểu và chiều cao trong vùng bao bởi các mẫu. Bấm **Xem trước nội suy** để đối chiếu góc servo dự đoán. Thao tác này chỉ xem kết quả tính toán.

Ảnh và góc servo được lưu trong `test_server/pick_samples.sqlite3`. Dạy lại mẫu nếu di chuyển camera hoặc đổi chiều cao vật.
