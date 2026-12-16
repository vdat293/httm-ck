# Firmware (ESP32-S3)

Thư mục này chứa firmware chính thức và file tham chiếu phần cứng cho vi điều khiển **ESP32-S3**.

## Cấu trúc
- `smart_logistics_esp32/smart_logistics_esp32.ino`: **Firmware chính thức** cho hệ thống phân loại bưu kiện thông minh (đồng bộ 100% giao thức UART với `backend/app/hardware/esp32_serial.py`).
- `pin_probe/pin_probe.ino`: Sketch chẩn đoán đấu dây. Quét I2C và đọc encoder, cảm biến; không điều khiển servo hay băng tải.
- `bringup_test.py`: Bài thử có hướng dẫn cho servo, băng tải, encoder và cảm biến. Chạy qua `chay_thu_phan_cung.bat` (toàn bộ) hoặc `chay_thu_lai.bat` (nạp firmware rồi thử băng tải) ở thư mục gốc.
- `reference/robot_teaching_web.ino`: File `.ino` mẫu gốc giữ nguyên để đối chiếu sơ đồ chân dây và cấu hình thiết bị.

## Tóm tắt kết nối phần cứng
- **PCA9685 (I2C `0x40`):** `SDA = GPIO 8`, `SCL = GPIO 9` → 6 servo ở kênh `{0,1,2,3,7,5}` (servo 4 xoay kẹp ở kênh 7 vì giắc đã dời khi tìm lỗi ngày 10/12/2026), xung `470..2400 µs`, riêng vai (servo 35 kg) `1000..2000 µs`:
  - Số servo trong lệnh: `0: Base`, `1: Shoulder`, `2: Elbow`, `3: Wrist`, `4: Tool Rotate`, `5: Gripper`.
  - Đây là mô hình **kẹp đen**. Mô hình **kẹp trắng** dùng `SDA = GPIO 10`, `SCL = GPIO 11` và kênh `{0,1,8,3,4,5}`.
- **BTS7960 (Động cơ băng tải JGB37-545):** `RPWM = GPIO 2`, `LPWM = GPIO 4` (`R_EN/L_EN = 5V`, PWM 5 kHz 8-bit).
- **Hall Encoder (330 PPR):** `ENC_A = GPIO 5`, `ENC_B = GPIO 6` (PCNT 4x quadrature + PID).
- **Hai cảm biến tiệm cận (Active-LOW)** cảm biến 1 (B, cạnh cột gỗ gắn camera) vào `GPIO 19`, cảm biến 2 (A, cạnh hộp nguồn và ống nhựa trắng) vào `GPIO 20`, khi dùng cổng USB-to-UART. Nếu bật USB CDC native, cảm biến 1 chuyển sang `GPIO 18` và cảm biến 2 không dùng được. Dùng chung GND. Đo chân tín hiệu khi không có vật: không được vượt 3,3 V.
  - Cảm biến 2 báo `SENSOR2:BLOCK`/`SENSOR2:CLEAR` và các trường `gpio2`, `level2`, `active2` trong `SENSOR:STATUS`. Trên trang chính, `SORT:IR:<pose>` bật dừng băng bằng cảm biến 1 sau 20 ms tín hiệu ổn định. Cảm biến 2 chỉ báo sự kiện. Chế độ thủ công dùng 80 ms. Luồng thử theo camera riêng vẫn dùng `SORT:ARM` và `SORT:HOLD`.
  - Dây của một số servo có khớp nối giữa đường gần đế tay. Ngày 10/12/2026 servo 2 và 4 ngừng chạy dù `ARM:DIAG` bình thường, rồi chạy lại sau khi kiểm tra các khớp nối này. Gặp lại thì xem khớp nối trước khi nghi servo hỏng.
  - Không cắm cảm biến vào `GPIO 0`. Tín hiệu LOW ở chân này lúc khởi động giữ ESP32 ở chế độ chờ nạp. Chạy `chay_xem_gpio0.bat` để kiểm tra.
  - Đế ESP32 có jack nguồn tròn. Rút cả jack này lẫn USB mới ngắt hết điện của ESP32 và PCA9685.
  - Chạy `chay_nap_thu_cam_bien.bat` để nạp firmware và xác định cảm biến nào nằm ở chân nào.

## Hằng số cần chỉnh theo mô hình

Các hằng số nằm ở đầu `smart_logistics_esp32.ino`:

| Hằng số | Mặc định | Ý nghĩa |
| :--- | :--- | :--- |
| `SDA_PIN`, `SCL_PIN`, `SERVO_CHANNELS` | `8`, `9`, `{0,1,2,3,7,5}` | Đấu nối PCA9685 |
| `SERVO_MIN_US`, `SERVO_MAX_US` | `470`, `2400`; riêng vai `1000`, `2000` | Xung ứng với 0° và 180° của từng khớp |
| `HOME_DEFINED`, `HOME_ANGLES` | `1`, `{77,77,100,78,90,90}` | Góc HOME của mô hình kẹp đen. Đặt `HOME_DEFINED = 0` để khóa lệnh `HOME` khi chưa có góc phù hợp |
| `HOME_ON_BOOT` | `0` | `1` để tự về HOME khi khởi động |

Với `HOME_ON_BOOT = 0`, firmware không phát xung mới khi khởi động. Nếu chỉ ESP32 khởi động lại còn PCA9685 vẫn có nguồn, servo giữ góc cũ và firmware đọc lại góc đó.

Servo không báo vị trí về ESP32. Sau khi cấp nguồn mới, `GETPOS` trả 90° cho khớp chưa được cấp xung, và đó là giá trị tạm. Lệnh đầu tiên tới một khớp làm khớp đó đi thẳng tới góc lệnh ở tốc độ tối đa của servo, kể cả khi bấm `−`/`+` trên web. Giữ khoảng trống quanh tay ở lần đầu.

- Khi `HOME_DEFINED = 0`, `HOME` trả `ERROR:ARM_HOME_NOT_SET` cho tới khi nhận `SETHOME`. `SETHOME` mất khi ESP32 khởi động lại.
- `RUN`, `ARM:MOVE` và `SORT:ARM` trả `ERROR:ARM_POSE_UNKNOWN` cho tới khi cả sáu khớp đã được cấp xung, thường là sau `HOME`.
- `HOME` đi lần lượt từng khớp khi còn khớp chưa được cấp xung.
- `ENC:RAW` trả số cạnh đếm riêng của dây encoder A và B. Khi băng chạy, hai số phải cùng tăng và gần bằng nhau, `count` (có dấu) gần bằng tổng của chúng. `b_high`/`b_low` là mức của B tại cạnh lên của A; chia gần đều hai phía nghĩa là A và B không lệch pha đúng.
- `ARM:RELEASE` tắt xung cả sáu khớp và trả `ARM:RELEASED`. Chỉ gửi khi nguồn servo đã tắt hoặc có người đỡ tay, vì tay sẽ mất lực. Dùng trước khi bật nguồn servo để sáu khớp không cùng chạy.
- `ARM:DIAG` có thêm `outputs=` (sáu khớp, `1` là đang có xung) và `home_set=`.

Đổi bảng xung của một khớp làm cùng một góc ra vị trí khác. Dạy lại các tư thế đã lưu sau khi đổi.

### Tốc độ băng tải

- `BELT:SPEED:<%>` đặt mục tiêu 0,85 RPM cho mỗi phần trăm ở trục ra, nên 100% là 85 RPM. Mặc định là 60 RPM.
- Hệ số mặc định `Kp = 0,15`, `Ki = 0,4`, `Kd = 0`, chọn từ lần thử trên máy ngày 2026-12-10: mục tiêu 26 RPM cho trung bình 26,7 (23–34), mục tiêu 60 RPM cho trung bình 60,6 (47–68). `BELT:PID:<Kp>,<Ki>,<Kd>` đổi tạm tới khi ESP32 khởi động lại.
- Lực nền tính từ `BELT_DUTY_OFFSET`, `BELT_DUTY_PER_RPM` và `BELT_START_DUTY`. Đo lại khi đổi động cơ, nguồn hoặc độ căng băng.
- Khi encoder báo dưới 5 RPM, firmware giữ lực nền và không để PID tăng lực. `BELT_STALL` chỉ báo lỗi, không tự dừng băng.
- Bản trước cấu hình hai kênh PCNT cùng chiều nên RPM luôn gần 0. Số RPM ghi lại từ bản đó không dùng được.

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

Sau khi nạp firmware, ESP32 chờ lệnh bật băng chuyền. Cắm camera trước khi khởi động máy chủ thử nghiệm từ thư mục gốc. Trên Windows, dùng `backend\.venv\Scripts\python.exe test_server\server.py` nếu môi trường Python nằm trong `backend\.venv`. Trên macOS, dùng `backend/.venv/bin/python test_server/server.py`. Mở [Thiết lập](http://localhost:8099/console) và chọn nguồn cho Camera 1. Trên Windows, kiểm tra ảnh Camera 1 sau khi thay cổng USB hoặc đổi thứ tự cắm, vì OpenCV nhận camera theo chỉ số. Chụp lại nền và hiệu chuẩn nếu thiết bị hoặc góc nhìn đã đổi.

1. Trong **Camera và đọc mã**, đưa QR hoặc mã vạch vào khung rồi đối chiếu mã vận đơn và vùng phân loại.
2. Dừng băng chuyền và đưa cánh tay ra khỏi ảnh. Trong **Định vị vật trên ảnh**, bấm **Chụp nền trống**. Đặt một vật vào khung rồi bấm **Thử định vị** để xem khung bao và tâm theo pixel. Khung nét đứt báo vật chạm mép vùng quan sát.
3. Để xem tọa độ theo mm, đánh dấu bốn góc của hình chữ nhật đã đo trên cùng mặt phẳng với tâm vật. Chọn theo thứ tự gốc, +X, góc đối diện, +Y. Nhập kích thước hai cạnh, lưu hiệu chuẩn rồi thử lại. Với mẫu trụ nắp trắng, có thể bật **Lấy tâm mặt nắp sáng**.

## Vận hành liên tục

Mở [trang chính](http://localhost:8099/) và chọn camera. Camera tự đọc mã khi có ảnh, kể cả lúc tắt Auto. Nếu tem chưa rõ, hệ thống thử lại trên ảnh mới. Trên camera USB đã hiệu chuẩn của mô hình, macOS gửi đồng thời ảnh 1440 × 1080 để đọc tem và ảnh 640 × 480 để định vị.

**Bật Auto** điều khiển thiết bị thật. Để trống vùng quét của tay và kiểm tra đường tới điểm thả trước khi bật. ESP32 đặt tốc độ băng ở mức 75%. Nếu IR 1 đang bị chắn lúc bật, băng giữ nguyên trạng thái dừng. Khi phát hiện vật, ESP32 tự ngắt động cơ, gửi `SORT:HELD_IR` rồi máy chủ kiểm tra vị trí trên hai ảnh mới. Nhật ký ghi thời gian từ lúc nhận xác nhận dừng đến khi giải mã được. Tem mờ thuộc bộ vận đơn mẫu được căn theo mẫu in và lọc ảnh trước khi ZXing kiểm tra lại dữ liệu. Nếu chưa đọc được, hệ thống thử ảnh mới rồi dừng khi hết thời gian.

- Khi đủ cấu hình gắp và các khay trong [Thiết lập](http://localhost:8099/console#sampleTest), Auto dùng đường gắp thả theo vùng. Tay phải ở đúng tư thế trung chuyển đã lưu.
- Với các mẫu gắp và nâng trụ tím của bộ **Mặc định**, Auto dùng chung điểm thả S0–S5 `[5, 21, 0, 150, 90, 90]`. Tay nâng vật, xoay đế khi đã nâng, hạ tới điểm thả, mở kẹp tới 63°, nâng lên rồi về HOME. Chuỗi có 13 bước. Auto kiểm tra mốc camera và nội suy riêng góc gắp và góc nâng theo tâm vật. Khi các mẫu nằm trên một đường, Auto dùng từng đoạn nối với sai số tối đa 8 px. Khi đủ mẫu 2D, Auto nội suy trong lưới tam giác màu xanh. Nếu tâm nằm ngoài lưới nhưng cách một mẫu gắp và nâng đã thử tối đa 8 px, Auto dùng đúng góc của mẫu đó để bù sai lệch nhỏ giữa các ảnh.

Với cấu hình khay, băng chạy tiếp sau khi ESP32 hoàn tất và IR đã thông. Với bộ trụ tím, băng giữ nguyên trạng thái dừng để chờ đánh giá. Nếu IR còn bị chắn, hệ thống báo `IR_NOT_CLEAR` và giữ băng dừng. Bộ đếm mã và số chu trình tách riêng. Số chu trình cho biết ESP32 đã chạy hết lệnh, không xác nhận vật đã nằm trong kẹp.

Auto chạy trên máy chủ và tiếp tục khi tải lại trang. **Dừng Auto** dừng thiết bị và giữ phần đọc mã. **Dừng khẩn cấp** gửi lệnh STOP tới ESP32.

### Kiểm tra ngay trước khi đóng kẹp

Auto cho trụ tím **Mặc định** cần ESP32 báo `visual_gate=1`. Hệ thống dùng webcam và các chi tiết sẵn có trên băng, trụ và kẹp. Mỗi vị trí cần nằm trong vùng dự đoán hợp lệ và có mẫu kẹp mở trong bán kính 55 px trên ảnh chuẩn 640 × 480. Mẫu lấy từ một lượt đã nâng thành công khi dạy tay hoặc từ ảnh trước khi đóng kẹp của lượt thành công đã được đánh giá Tốt. Cần dạy bổ sung nếu chưa có mẫu gần vị trí gắp.

1. Máy chủ gửi `SORT:GUIDE` kèm mã lượt và 13 tư thế. ESP32 dừng ở cuối bước 3 khi tay đã hạ, kẹp vẫn mở và báo `SORT:OPEN`. Sau 180 ms, máy chủ kiểm tra ba ảnh mới liên tiếp, đối chiếu vị trí hai chốt và thân trụ với mẫu cùng góc nhìn.
2. `SORT:DECIDE` chỉ có hiệu lực đúng mã lượt và vòng đo. `CLOSE` cho phép đóng kẹp. Nếu dữ liệu đã dạy đủ để xác định sai lệch ngang nhỏ, `PLUS` hoặc `MINUS` cho nâng lên, chỉnh đế 1° rồi hạ và đo lại một lần. Nếu không đạt, `BACK` rút tay khỏi vật khi kẹp mở và về HOME.
3. Khi không đủ bằng chứng hoặc mất tín hiệu, máy dừng. ESP32 có giới hạn chờ độc lập 3 giây. Khi đó tay có thể còn ở vị trí thấp. Kiểm tra vùng làm việc trước khi đưa tay về HOME. Khi gắp thành công, băng vẫn dừng cho đến lúc xác nhận trong giao diện.

Camera cần thấy đủ thân trụ, hai chốt khi hạ, mã QR để phân loại và các chi tiết cố định để khớp khung. Khi đổi góc nhìn quá nhiều hoặc cần mở rộng tầm gắp, kiểm tra lại mẫu ở vị trí mới. Góc báo từ ESP32 là góc điều khiển servo.

## Tự căn ảnh trên trang dạy điểm

Mở [Dạy điểm và nội suy 6 góc](http://localhost:8099/teach). Bộ **Mặc định** trên máy đã hiệu chuẩn lưu ảnh gốc, UID camera và các điểm đã dạy trong `test_server/teach.sqlite3`. Sao lưu cơ sở dữ liệu này trước khi chuyển máy. Với một bộ trống mới, chọn camera băng chuyền 640 × 480, giữ khung như hướng dẫn, dừng băng và chọn **Lưu khung gốc cho bộ mới** trước khi dạy điểm. Các mốc tự nhiên được bố trí cho mô hình hiện tại. Kiểm tra năm ô cam bao quanh các chi tiết cố định, có độ tương phản tốt.

- Khi chưa có mã, OpenCV đối chiếu năm mốc tự nhiên và hiệu chỉnh dịch chuyển, xoay, tỷ lệ đồng đều. Mỗi ảnh được so trực tiếp với ảnh gốc để tránh tích lũy sai số. Vị trí mốc được nội suy dưới một pixel bằng đỉnh parabol quanh cực đại tương quan. Auto căn ảnh trước khi tìm tâm, lấy trung bình hai tâm ổn định trong hệ tọa độ chuẩn và đổi đường bao về ảnh camera để đọc QR. Khi rung hoặc bị che mốc sau lúc IR dừng băng, hệ thống tự đo lại trong tối đa 5 giây. Phải có hai ảnh mới đạt yêu cầu liên tiếp. Trong lúc nâng, ảnh chưa căn được không tính vào bằng chứng học.
- Để dùng ArUco, [in một bộ mã 0–3](../test_server/aruco.pdf) ở tỷ lệ 100%, giữ nguyên viền trắng. Đặt mã trên giá cố định cùng mặt phẳng, bao quanh vùng làm việc theo chiều kim đồng hồ từ góc trên trái. Tránh vùng quét của tay và năm ô cam. Xem **Hướng dẫn đặt mã ArUco** trên trang để bật lớp gợi ý. Chỉ gắn một bộ. Không để cả tờ giấy trong khung.
- Giữ băng dừng và để trang ở chế độ trực tiếp. Trang tự ghi nhận các góc mã sau ba ảnh mới ổn định khi cả năm mốc tự nhiên còn xác minh được. Từ đó hệ thống ưu tiên homography từ 16 góc của bốn mã. Các lần mở lại dùng dữ liệu đã lưu. Nếu mất mã, hệ thống kiểm tra mốc tự nhiên cùng các mã còn thấy. Khi các nguồn mâu thuẫn hoặc không đủ tin cậy, trang chặn lưu mẫu và dự đoán.
- Trang căn ảnh trước khi nhận diện vật, chọn tọa độ và lưu mẫu. Sai số mốc đo bằng pixel trên ảnh, không phải sai số đầu kẹp. Nếu thay đổi chiều cao vật, vị trí đế tay hoặc độ nghiêng camera nhiều, kiểm tra lại bằng vật mẫu. Hiệu chỉnh ảnh phẳng không loại bỏ thị sai của vật cao. Tự căn ảnh áp dụng cho `/teach` và Auto với các mẫu gắp và nâng trụ tím. Luồng phân loại theo khay ở Bước 5 dùng bộ dữ liệu riêng.

## Train tay và lưu điểm từ Auto

Mở [Train tay](http://localhost:8099/train-tay) để xem ảnh, vùng đã dạy, góc gắp và nâng, các bước xác nhận và nhật ký. Bấm vào ảnh chỉ xem thử, sau đó chọn **Theo tâm vật** để theo dõi camera. **Bật Auto** điều khiển máy thật, dùng tâm vật đo sau khi dừng IR và đợi đánh giá sau mỗi lượt thành công. Auto trên trang vận hành cũng dùng cùng cơ chế học cho bộ trụ tím **Mặc định**. Các cấu hình khay khác dùng dữ liệu riêng.

Nếu vật nằm ngoài lưới và xa các mốc đã thử, Auto ước tính góc gắp và chuyển động nâng ngay tại tâm vật bằng hồi quy affine hai chiều. Vùng ước tính có viền tím trên trang Train tay. Đây là ngoại suy, có thể kém chính xác hơn nội suy trong tam giác. Cần ít nhất 6 mẫu dạy tay phân bố theo hai chiều với sai số khớp mô hình tối đa 2° trên các mẫu. Tâm phải nằm trong khoảng X và Y đã đo với dung sai 8 px, hệ số leverage tối đa 1,6. Góc gắp, góc nâng và chênh lệch từng khớp phải trong giới hạn đã quan sát. Auto không dịch băng để căn vật. Mẫu tự học được bổ sung vào lưới nhưng không dùng để nới giới hạn của mô hình ngoại suy.

Mỗi lần Auto chuẩn bị gửi lệnh gắp trụ tím, máy chủ ghi một lượt vào bảng `pick_attempts` trong `teach.sqlite3`. Lịch sử lưu cả lần lặp, tâm vật, góc gắp và nâng, thời gian, vùng QR, phương pháp, bằng chứng và kết quả. Xem 40 lượt mỗi trang trong **Lịch sử gắp**. Lượt đang chạy khi máy chủ ngắt được đánh dấu đã gián đoạn ở lần khởi động sau. Chỉ những lượt đã gửi hoặc chuẩn bị gửi lệnh gắp mới có tọa độ trong nhật ký này.

Máy chủ xác minh gắp qua các góc ESP32 báo, ảnh trụ được nâng, băng trống, IR thông, lệnh mở kẹp, HOME và `SORT:DONE`. Chỉ mẫu mới đã xác minh được thêm vào lưới. Camera không quan sát được điểm rơi cuối cùng. Gắp hụt được tính điểm âm khi sau lệnh mở kẹp camera vẫn xác nhận trụ ở vị trí cũ qua nhiều khung hình. Riêng lỗi IR còn chắn được ghi là chu trình thất bại nhưng không tự quy lỗi cho góc gắp. Lượt bị dừng hoặc thiếu bằng chứng không ảnh hưởng đến dự đoán.

Trong bán kính 8 px, kết quả gần tâm hơn có trọng số cao hơn. Nếu cặp góc dự kiến có điểm thất bại ít nhất bằng điểm thành công và đã từng hụt, Auto có thể ưu tiên một mẫu đã gắp thành công gần đó có tỷ lệ tốt hơn. Mỗi khớp gắp và nâng chỉ được lệch tối đa 2° so với dự đoán. Với góc nội suy hoặc ước tính chưa thử, nếu một mẫu trong 4 px có ít nhất hai lần thành công trong 4 px và chưa ghi nhận gắp hụt trong 8 px, hệ thống có thể ưu tiên mẫu đó khi từng khớp lệch tối đa 1°. Nếu chưa có phương án tốt hơn, giữ kết quả nội suy hoặc ước tính ban đầu.

## Đặt nhanh cả sáu góc tay

Mở [Dạy điểm](http://localhost:8099/teach) hoặc [Bước 4 trong bảng điều khiển](http://localhost:8099/console#armTeaching). Mục **Đặt góc đích S0–S5** điền tư thế đầu tiên ESP32 báo về và giữ nguyên các ô khi bạn chỉnh. Bấm **Lấy góc hiện tại** để đọc lại cả sáu góc. Có thể dán một dãy sáu số nguyên 0–180 vào bất kỳ ô nào, cách nhau bằng dấu phẩy hoặc khoảng trắng. **Lưu tư thế** lưu theo tên trong trình duyệt này và dùng chung cho hai trang.

Ở trang Dạy điểm có thể chọn góc gắp, góc nâng của mẫu hoặc kết quả nội suy. Nếu đang xem ảnh chụp, chọn bộ góc rồi bấm **Trực tiếp**. Kiểm tra đường đi, dừng băng và tắt Auto trước khi bấm **Di chuyển mượt**. Tay đi thẳng tới tư thế đích theo góc khớp, không tự tránh chướng ngại hoặc tự nâng qua điểm trung chuyển. ESP32 phối hợp S0–S3 theo các đoạn tối đa 14° mỗi khớp, sau đó xoay S4 và chỉnh S5. Mỗi bước chờ xác nhận trước khi đi tiếp. **Dừng khẩn cấp** ngắt chuyển động.

## Dạy vùng gắp trụ tím cho Auto

1. Tại [Dạy điểm](http://localhost:8099/teach), chọn bộ **Mặc định** và camera đã căn. Khi băng dừng, đặt một trụ tím cùng kích thước tại vị trí cần dạy. Để kẹp ngoài ảnh, bấm **Dạy Auto · Ghi tâm trụ**. Kiểm tra dấu cộng ở đúng tâm. Không dịch vật hoặc chạy băng trong khi dạy.
2. Dùng **Nhích tay thủ công** để căn kẹp, giữ S4 ở 90°. Với bộ trụ tím này, góc mở S5 là 63° và góc giữ là 96°. Khi đã hạ tới điểm gắp và S5 vẫn ở 63°, bấm **Ghi kẹp mở**. Giữ nguyên S0–S4, chỉ đóng S5. Sau khi kẹp đúng vật, bấm **Ghi góc gắp**. Nâng vật khỏi băng, giữ nguyên S0, S4 và S5. Kiểm tra vật đã nhấc lên rồi bấm **Ghi góc nâng và lưu**. Nút nhích tay điều khiển máy thật. Các nút ghi chỉ đọc góc và ảnh.
3. Dạy tối thiểu ba điểm không thẳng hàng. Để phủ cả vùng hình chữ nhật, lấy mẫu tại bốn góc có thể chạm tới và bổ sung mẫu ở giữa. **Chụp để nội suy** cho xem góc gắp và nâng ở điểm bất kỳ trong vùng. Các mẫu chỉ có một tư thế phục vụ xem trước, không tham gia Auto.
4. Kiểm tra đường di chuyển, nhất là góc đế và độ cao khi quay. Chế độ thử một lượt qua `POST /api/pick/test-cycle` với `{"mode":"taught","dry_run":true}` kiểm tra HOME, tâm qua hai ảnh mới và QR rồi trả 13 bước. Đặt `dry_run` thành `false` sẽ điều khiển tay thật một lần, giữ băng dừng. Trạng thái thử nằm ở `/api/pick/test-status`.

## Ghi và đối chiếu điểm mẫu

1. Chụp nền trống. Dừng băng chuyền, đặt một vật trong Camera 1 và bấm **Chụp vật** khi kẹp còn ngoài ảnh.
2. Nhích tay bằng bảng **Thử tay và kẹp bằng tay**, rồi bấm **Lưu tư thế phía trên**. Hạ kẹp tới điểm tiếp xúc rồi bấm **Lưu điểm gắp và ảnh**.
3. Lặp lại ở ít nhất ba vị trí không thẳng hàng. Đặt một vật cùng kiểu và chiều cao trong vùng bao bởi các mẫu. Bấm **Xem trước nội suy** để đối chiếu góc servo dự đoán. Thao tác này chỉ xem kết quả tính toán.

Ảnh và góc servo được lưu trong `test_server/pick_samples.sqlite3`. Dạy lại mẫu nếu di chuyển camera hoặc đổi chiều cao vật.
