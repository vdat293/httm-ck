# Firmware (ESP32-S3)

Thư mục này chứa firmware chính thức và file tham chiếu phần cứng cho vi điều khiển **ESP32-S3**.

## Cấu trúc
- `smart_logistics_esp32/smart_logistics_esp32.ino`: **Firmware chính thức** cho hệ thống phân loại bưu kiện thông minh (đồng bộ 100% giao thức UART với `backend/app/hardware/esp32_serial.py`).
- `reference/robot_teaching_web.ino`: File `.ino` mẫu gốc giữ nguyên để đối chiếu sơ đồ chân dây và cấu hình thiết bị.

## Tóm tắt kết nối phần cứng
- **PCA9685 (I2C `0x40`):** `SDA = GPIO 8`, `SCL = GPIO 9` → 6 servo:
  - `0: Base`, `1: Shoulder (TD-8135MG 35kg, giới hạn xung 1000..2000 µs)`, `2: Elbow`, `3: Wrist`, `4: Tool Rotate`, `5: Gripper`.
- **BTS7960 (Động cơ băng tải JGB37-545):** `RPWM = GPIO 2`, `LPWM = GPIO 4` (`R_EN/L_EN = 5V`, PWM 5 kHz 8-bit).
- **Hall Encoder (330 PPR):** `ENC_A = GPIO 5`, `ENC_B = GPIO 6` (PCNT 4x quadrature + PID).
- **Cảm biến tiệm cận LM393:** tín hiệu số `DO` vào `GPIO 19` khi dùng cổng USB-to-UART, hoặc `GPIO 18` khi bật USB CDC native (Active-LOW, debounce 80 ms). Dùng chung GND và bảo đảm chân DO tương thích mức 3,3 V.

## Hướng dẫn nạp code (Arduino IDE)
1. Cài Board package: **esp32 by Espressif Systems (phiên bản 3.x)**.
2. Chọn board **ESP32S3 Dev Module**. Với cổng USB-to-UART, đặt **USB CDC On Boot: Disabled**. Với cổng USB native, dùng **Enabled** và đấu DO vào GPIO18 nếu chân này còn trống.
3. Cài thư viện qua Library Manager: **Adafruit PWM Servo Driver Library**.
4. Mở file `smart_logistics_esp32/smart_logistics_esp32.ino`, chọn đúng cổng Serial và nhấn **Upload**.
5. Mở Serial Monitor ở **115200 baud** (Newline), gõ `PING` → mạch trả về `PONG` là sẵn sàng kết nối với Backend.

## Chỉnh tay theo XYZ và mở đóng kẹp

Dừng băng chuyền và mở **Căn vị trí cánh tay** trên web. Dùng các nút `−`/`+` cạnh từng khớp để chỉnh góc theo bước 2°, 5° hoặc 10°. Các nút này dùng lệnh `GETPOS` và `SERVO`, nên dùng được với firmware cũ hỗ trợ hai lệnh đó. Để dạy kẹp, mở **Dạy độ mở và đóng**, dùng nút `−3°`/`+3°` để căn độ mở, rồi bấm **Lưu góc mở**. Căn độ đóng theo mẫu vật và bấm **Lưu góc đóng**. Sau đó hai nút **Mở kẹp** và **Đóng kẹp** dùng lại hai góc đã lưu qua servo 5.

Để dùng XYZ, nạp firmware hỗ trợ lệnh `ARM:MOVE` và nhập số đo tay thật trong **Hiệu chuẩn tay một lần để dùng XYZ**. Đo theo tâm trục mỗi khớp. Từ một tư thế đã đo, lấy góc servo làm mốc rồi nhập các góc vật lý, chiều và giới hạn từng khớp. Gốc X/Y ở tâm đế, Z đo từ mặt bàn. Góc vai dương khi nâng đoạn vai–khuỷu lên, còn góc khuỷu và cổ tay dương khi quay đoạn phía sau lên trong mặt phẳng của cánh tay.

Dùng **Đọc vị trí** rồi thử từng bước nhỏ. Bảng XYZ giữ hướng nghiêng của kẹp tại đầu mỗi lệnh và giữ nguyên servo xoay kẹp, servo đóng mở. Các số mm được tính từ góc lệnh và kích thước đã hiệu chuẩn. Đo và kiểm tra hướng của từng trục trước khi đưa kẹp tới gần vật, băng chuyền hoặc khay.

Khi góc lệnh đổi trên web nhưng tay đứng yên, gửi `ARM:DIAG` trong ô lệnh UART. Firmware đọc PCA9685 ở địa chỉ `0x40`, kiểm tra thanh ghi chế độ, bộ chia tần số và số kênh đang lưu giá trị PWM đúng với góc lệnh. Nếu các thanh ghi khớp mà tay vẫn đứng yên, kiểm tra điện áp V+/GND ở giắc servo khi có tải, mức chân OE và xung ngay trên chân tín hiệu servo. Thanh ghi PWM xác nhận cấu hình trong chip. Điện áp nguồn, xung tại giắc và góc cơ khí cần đo trực tiếp.

## Kiểm tra IR khi băng chuyền dừng

Web tự đọc UART và hiển thị GPIO, mức tín hiệu IR, trạng thái băng chuyền và RPM. Có thể dùng nút **Đọc trạng thái IR** hoặc lệnh Serial `SENSOR:STATUS` để đọc ngay. Với module Active-LOW, ESP32 báo `level=HIGH,active=0` khi trống và `level=LOW,active=1` khi có vật. Nếu web báo firmware chưa hỗ trợ đọc chân, nạp firmware trong thư mục này trước khi kiểm tra mức tín hiệu. Nếu mức không đổi, kiểm tra LED báo ngõ ra trên module (nếu có), dây DO, GND và khoảng cách phát hiện.

IR 1 báo vật đầu vào bằng `SENSOR:BLOCK` và `SENSOR:CLEAR`. Băng chuyền tiếp tục chạy qua hai sự kiện này. Trong chế độ gắp tự động, ESP32 dừng theo `SORT:HOLD` từ camera rồi xác nhận bằng `SORT:HELD_CAMERA` và `DETECT`. Nếu có `BELT_STALL`, quan sát băng chuyền và đối chiếu RPM. Băng chuyền đứng cần kiểm tra truyền động và nguồn động cơ. Băng chuyền quay trong khi RPM vẫn gần 0 cần kiểm tra xung và dây A/B của encoder.

## Thử định vị và gắp từ Camera 1

Camera 1 tìm đường bao của phần thay đổi so với ảnh băng chuyền trống. Khung vàng nét đứt báo vật còn bị cắt ở mép. Khung xanh và tọa độ xuất hiện khi vật vào trọn khung. Với camera cố định, dùng **Chụp nền trống** khi đổi góc máy hoặc ánh sáng thay đổi nhiều. Chế độ chạy thử gửi `BELT:STOP` sau hai ảnh mới liên tiếp thấy trọn vật. Chế độ thử dừng sau 10 giây nếu chưa xác nhận được vật vào trọn khung.

Sau khi nạp firmware, ESP32 chờ lệnh bật băng chuyền. Khởi động lại máy chủ thử nghiệm bằng `backend/.venv/bin/python test_server/server.py` từ thư mục gốc rồi mở `http://localhost:8099`.

1. Dừng băng chuyền, cố định camera và đưa cánh tay ra khỏi ảnh. Mở **Định vị và gắp tự động** và chụp nền trống.
2. Đánh dấu bốn góc của một hình chữ nhật có kích thước đã đo. Đặt mốc ở cùng độ cao với điểm gắp. Chọn theo thứ tự gốc, +X, góc đối diện gốc, +Y rồi nhập hai cạnh theo mm. Với mẫu trụ nắp trắng, bật **Lấy tâm mặt nắp sáng**. Với camera nhìn thẳng xuống, có thể lấy tâm đường bao của vật.
3. Lưu hiệu chuẩn, đặt một vật trong vùng và dùng **Xem thử định vị** để đối chiếu tâm, tọa độ và khay trên ảnh tĩnh. Kiểm tra cả giữa vùng và gần các góc.
4. Dùng các thanh servo để dạy cặp tư thế trên/xuống tại từng góc và từng khay. Dạy một tư thế trung chuyển ở độ cao đủ tránh băng chuyền và khay, với kẹp ở góc mở. Dạy góc đóng bằng servo 5 rồi lưu. Các góc lưu là góc ESP32 đang ra lệnh cho servo.
5. Kiểm tra các đoạn di chuyển ở các điểm thử trước khi chạy với vật. Đưa tay về tư thế trung chuyển đã dạy, rồi bấm **Bật gắp tự động**. Dùng một vật tại một thời điểm, cùng chiều cao và kích thước với mẫu đã dạy.

Sau khi camera yêu cầu ESP32 dừng băng chuyền, hệ thống lấy ảnh mới và xác nhận tâm ổn định giữa hai ảnh. Tọa độ X/Y trên mặt phẳng gắp được dùng để nội suy các góc servo giữa bốn mốc đã dạy. Chuỗi chạy qua các tư thế tiếp cận, hạ, đóng kẹp, nâng, trung chuyển, hạ xuống khay và mở kẹp. Mã không đọc được hoặc cho kết quả mâu thuẫn đi khay `ERROR` khi vẫn định vị được vật. Băng chuyền chạy tiếp khi firmware chạy hết chuỗi. Nếu mất liên lạc hoặc thiếu điều kiện định vị, băng chuyền dừng và cần bật lại tự động sau khi xử lý.

Ảnh nền, mốc và tư thế được lưu trên máy trong `test_server/pick_setup.json`. Chụp lại nền, đo lại mốc và dạy lại điểm gắp khi đổi vị trí camera hoặc chiều cao mẫu. Thao tác **Xem thử định vị** chỉ đọc camera.

## Dạy gắp bằng điểm mẫu

Dùng bảng **Dạy gắp bằng điểm mẫu** với camera cố định và các vật cùng kiểu, cùng chiều cao. Cách này dùng tọa độ ảnh và góc servo đọc từ ESP32.

1. Dừng băng chuyền, đặt một vật trọn trong Camera 1 và bấm **Chụp vật trước khi gắp** khi kẹp còn ngoài ảnh.
2. Đưa kẹp lên phía trên vật và bấm **Lưu tư thế phía trên** nếu muốn dùng điểm đó để gắp tự động.
3. Căn kẹp đúng vị trí tiếp xúc, rồi bấm **Lưu điểm gắp + ảnh** trước khi nâng vật. Mẫu lưu ảnh trước khi gắp, ảnh tại lúc bấm lưu, tâm vật theo pixel và góc servo.
4. Lặp lại ở ít nhất ba vị trí không thẳng hàng. Đặt một vật trong vùng bao bởi các mẫu và bấm **Xem trước nội suy** để xem góc gắp dự đoán. Lưu thêm điểm quanh vùng làm việc nếu cần mở rộng phạm vi.

Trước khi bấm **Gắp theo điểm mẫu**, cần firmware hỗ trợ chu trình gắp, ít nhất ba mẫu có tư thế phía trên, góc đóng kẹp, tư thế trung chuyển với kẹp mở và điểm thả của các khay. Dạy lại các mẫu nếu di chuyển camera. Ảnh và góc servo được lưu trong `test_server/pick_samples.sqlite3`.
