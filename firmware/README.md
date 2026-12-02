# Firmware (ESP32-S3)

Thư mục này chứa tài liệu tham chiếu phần cứng và firmware cho vi điều khiển **ESP32-S3**.

## File tham chiếu hiện tại
- `reference/robot_teaching_web.ino`: File mẫu gốc tham chiếu sơ đồ chân dây, cấu hình thiết bị và giao thức UART `115200 baud`. **Giữ nguyên file này để đối chiếu phần cứng.**

## Tóm tắt kết nối phần cứng
- **PCA9685 (0x40):** `SDA = GPIO 8`, `SCL = GPIO 9` → 6 servo (`Base`, `Shoulder`, `Elbow`, `Wrist`, `Tool Rotate`, `Gripper`).
- **BTS7960 (Động cơ băng tải JGB37-545):** `RPWM = GPIO 2`, `LPWM = GPIO 4` (`R_EN/L_EN = 5V`).
- **Hall Encoder (330 PPR):** `ENC_A = GPIO 5`, `ENC_B = GPIO 6`.
- **Cảm biến tiệm cận LM393:** `GPIO 19` (Active-LOW, debounce 80 ms).
