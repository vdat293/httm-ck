# Đặc tả Kiến trúc Hệ thống Phân loại Bưu kiện Thông minh

**Môn học:** Hệ thống thông minh (Đồ án cuối kỳ)  
**Đề tài:** Hệ thống phân loại bưu kiện tự động theo khu vực tại trung tâm logistics thông minh  
**Tham chiếu phần cứng:** `firmware/reference/robot_teaching_web.ino`

---

## 1. Phát biểu bài toán & Mục tiêu

Xây dựng một hệ thống khép kín kết hợp **Thị giác máy tính + Học sâu (Deep Learning)** và **Điều khiển phần cứng tự động (ESP32-S3 + Băng tải + Cánh tay robot 6 DOF)** để:

1. Tự động phát hiện bưu kiện trên băng tải bằng cảm biến tiệm cận **LM393**.
2. Sử dụng camera và mô hình **YOLO11n-OBB** (4 lớp) để:
   - Phát hiện ngoại quan bưu kiện (`parcel_ok` / `parcel_damaged`) và xác định tâm `(x, y)` cùng góc xoay `θ` (Oriented Bounding Box).
   - Phát hiện vùng nhãn **QR Code** và **Barcode 1D** (`qr_code`, `barcode`), cắt và xoay thẳng trước khi giải mã.
3. Giải mã nội dung bằng **`zxing-cpp` / `WeChatQRCode`** hỗ trợ cả **chuỗi đơn giản** và **JSON**.
4. Kích hoạt cơ chế **Fallback thông minh bằng `PaddleOCR`** đọc chữ mã vùng in trên nhãn khi mã vạch bị mờ/rách không thể giải mã.
5. Điều khiển **cánh tay robot 6 DOF** gắp chuẩn xác (có hiệu chỉnh vị trí & góc xoay `Tool Rotate`) và phân loại vào **4 khu vực**:
   - `BAC` (Miền Bắc)
   - `TRUNG` (Miền Trung)
   - `NAM` (Miền Nam)
   - `ERROR` (Hàng lỗi: móp/rách, không đọc được mã, hoặc mã không hợp lệ)
6. Lưu trữ lịch sử, ảnh chụp minh chứng vào cơ sở dữ liệu và cung cấp **Web Dashboard** + **Mobile App** giám sát, thống kê và xử lý ngoại lệ theo thời gian thực.

---

## 2. Kiến trúc tổng thể (5 tầng)

```mermaid
flowchart LR
    HW["Tầng 1: Phần cứng ESP32-S3\nLM393 + BTS7960/Encoder + Robot 6 DOF"] <-->|UART 115200 baud| BE["Tầng 3: Backend FastAPI\nĐiều phối + REST API + WebSocket"]
    CAM["Camera băng tải"] --> AI["Tầng 2: AI Pipeline\nYOLO11n-OBB + zxing-cpp + PaddleOCR"]
    AI --> BE
    BE <--> DB[("Tầng 4: Database\nSQLite / PostgreSQL + Ảnh chụp")]
    BE <--> WEB["Tầng 5a: Web Dashboard\nLive Camera + Điều khiển + Thống kê"]
    BE <--> APP["Tầng 5b: Mobile App\nGiám sát + Cảnh báo lỗi + Tra cứu"]
```

---

## 3. Tham chiếu phần cứng & Giao thức UART (`robot_teaching_web.ino`)

### 3.1. Sơ đồ chân (ESP32-S3)

| Thiết bị | Chân / Giao tiếp | Ghi chú |
| :--- | :--- | :--- |
| **PCA9685** (6 servo) | I2C `0x40`, `SDA = GPIO 8`, `SCL = GPIO 9` (mô hình kẹp đen) | 50 Hz, `470..2400 µs`, riêng vai `1000..2000 µs`; kênh `0:Base`, `1:Shoulder (35 kg)`, `2:Elbow`, `3:Wrist`, `7:Tool Rotate` (servo 4, giắc đã dời khi tìm lỗi), `5:Gripper` |
| **BTS7960** (Cầu H băng tải) | `RPWM = GPIO 2`, `LPWM = GPIO 4` | PWM 5 kHz, 8-bit (`0..255`); `R_EN/L_EN` nối 5V |
| **Encoder JGB37-545** | `ENC_A = GPIO 5`, `ENC_B = GPIO 6` | Hall sensor, `330 PPR` (11 PPR × 1:30 gearbox), dùng PCNT + PID |
| **Hai cảm biến tiệm cận** | `GPIO 19` (cảm biến 1, cạnh cột gỗ gắn camera), `GPIO 20` (cảm biến 2, cạnh hộp nguồn) | Active-LOW (`LOW` = có bưu kiện, debounce 80 ms). Cả hai chỉ báo trạng thái, băng dừng theo camera |
| **Giao tiếp PC / Backend** | UART `115200 baud` | Line-based (`\n`), RX buffer 1024 bytes |

### 3.2. Giao thức UART chính

* **ESP32 → Python:**
  * `READY`, `PONG`, `DONE`, `ERROR:<msg>`, `LOG:<msg>`
  * `SENSOR:BLOCK` / `SENSOR:CLEAR` (GPIO 19), `SENSOR2:BLOCK` / `SENSOR2:CLEAR` (GPIO 20)
  * `DETECT` (yêu cầu Python chụp ảnh & phân loại)
  * `BELT_STATUS:rpm=<r>,duty=<d>,state=<S>`
  * `POS_CURRENT:b,s,e,w,t,g`
  * `PROTO:2`, `LINK:PONG` và kết quả `ACK:<id>`, `DONE:<id>` hoặc `ERROR:<id>:<lý do>` cho lệnh có mã
* **Python → ESP32:**
  * `PING`, `HOME`, `STOP`, `NO_DETECT`, `RELEASE_OBJECT`
  * `RUN:<step1>|<step2>|...` (mỗi step `"b,s,e,w,t,g"`)
  * `PROTO?`, `LINK:PING` và `RUNID:<id>:<step1>|<step2>|...` cho backend quản lý trạng thái lệnh
  * `SERVO:<id>:<angle>`, `GETPOS`, `GETHOME`, `SETHOME:...`
  * `BELT:START`, `BELT:STOP`, `BELT:DIR:FWD|REV`, `BELT:SPEED:<pct>`, `BELT:PID:<Kp>,<Ki>,<Kd>`, `BELT:STATUS`

---

## 4. Pipeline AI & Thị giác máy tính (Decision Cascade)

```mermaid
flowchart TD
    A["Nhận tín hiệu DETECT từ ESP32\nChụp khung hình từ Camera"] --> B["YOLO11n-OBB (4 lớp)\nparcel_ok | parcel_damaged | qr_code | barcode"]
    B --> C{"Phát hiện\nparcel_damaged?"}
    C -- Có --> E1["ZONE_ERROR\n(method=DAMAGED)"]
    C -- Không --> D["Crop qr_code / barcode\nXoay thẳng theo góc OBB"]
    D --> F["Giải mã: zxing-cpp\n(+ WeChatQRCode dự phòng)"]
    F --> G{"Giải mã &\nParse hợp lệ?"}
    G -- Có --> H["Trích xuất Zone\n(BAC / TRUNG / NAM)"]
    G -- Không --> I["Fallback: PaddleOCR\nđọc chữ mã vùng trên nhãn"]
    I --> J{"Tìm thấy từ khóa\nkhu vực?"}
    J -- Có --> H
    J -- Không --> E2["ZONE_ERROR\n(method=UNREADABLE)"]
    H --> K["Homography + góc OBB θ\nTính quỹ đạo gắp & xoay Tool Rotate"]
    E1 --> K
    E2 --> K
    K --> L["Gửi RUNID kèm mã lệnh xuống ESP32\nCập nhật trạng thái khi nhận DONE cùng mã"]
```

### 4.1. Quy ước dữ liệu mã (Hỗ trợ cả 2 định dạng)

1. **Dạng chuỗi đơn giản:**
   - Ví dụ: `BAC-001`, `HN-202601`, `TRUNG-042`, `DN-088`, `NAM-108`, `HCM-555`.
   - Quy tắc ánh xạ prefix:
     - `BAC`, `HN`, `MB` → `BAC`
     - `TRUNG`, `DN`, `MT` → `TRUNG`
     - `NAM`, `HCM`, `MN` → `NAM`
2. **Dạng JSON chi tiết:**
   ```json
   {
     "id": "PK-2026-0001",
     "zone": "NAM",
     "destination": "TP.HCM",
     "weight_kg": 1.2,
     "priority": "NORMAL"
   }
   ```

---

## 5. Thiết kế Cơ sở dữ liệu (Database Schema)

Sử dụng **SQLite** (mặc định khi phát triển/demo cục bộ) và tương thích **PostgreSQL** qua SQLAlchemy.

### Bảng `parcels`
| Cột | Kiểu dữ liệu | Mô tả |
| :--- | :--- | :--- |
| `id` | INTEGER (PK) | Khóa chính tự tăng |
| `tracking_code` | VARCHAR(64) | Mã vận đơn trích xuất được (nullable nếu lỗi) |
| `raw_payload` | TEXT | Chuỗi gốc giải mã từ QR/Barcode hoặc OCR |
| `payload_format` | VARCHAR(16) | `STRING`, `JSON`, `OCR_TEXT`, `NONE` |
| `zone` | VARCHAR(16) | `BAC`, `TRUNG`, `NAM`, `ERROR` |
| `detect_method` | VARCHAR(16) | `QR`, `BARCODE`, `OCR`, `DAMAGED`, `UNREADABLE` |
| `confidence` | FLOAT | Độ tin cậy từ YOLO / OCR |
| `pos_x` / `pos_y` / `angle_deg` | FLOAT | Tâm (mm) và góc xoay (độ) của bưu kiện |
| `image_path` | VARCHAR(255) | Đường dẫn ảnh snapshot đã vẽ overlay |
| `status` | VARCHAR(16) | `DECODED`, `PENDING_SORT`, `SORTED`, `MANUAL_REVIEW`, `RESOLVED` |
| `created_at` | DATETIME | Thời điểm xử lý |

### Bảng `zone_trajectories`
Lưu kịch bản góc servo (`HOME`, điểm tiếp cận, điểm thả cho từng khu vực `BAC`, `TRUNG`, `NAM`, `ERROR`) để có thể tinh chỉnh qua Web Dashboard mà không cần sửa code.

---

## 6. Giao diện API & Realtime (Backend ↔ Web / Mobile App)

### REST API (FastAPI)
- `GET /api/health` — Kiểm tra trạng thái Backend, Camera, ESP32.
- `GET /api/parcels` — Danh sách lịch sử bưu kiện (hỗ trợ lọc theo `zone`, `status`, ngày, tìm kiếm `tracking_code`).
- `GET /api/parcels/{id}` — Chi tiết 1 bưu kiện kèm ảnh chụp.
- `PATCH /api/parcels/{id}/resolve` — Nhân viên xác nhận/phân loại lại hàng lỗi từ Web hoặc Mobile App.
- `GET /api/stats/summary` — Thống kê sản lượng theo khu vực (`BAC`, `TRUNG`, `NAM`, `ERROR`) và phương thức nhận diện (`QR`, `BARCODE`, `OCR`, `DAMAGED`).
- `POST /api/hardware/belt` — Điều khiển băng tải (`START`, `STOP`, `SPEED`, `DIR`).
- `POST /api/hardware/robot/home` — Đưa cánh tay robot về vị trí `HOME`.
- `POST /api/hardware/robot/servo` — Điều khiển từng servo để hiệu chỉnh.

### Realtime
- `GET /api/camera/stream` — Luồng MJPEG live camera (có vẽ khung OBB, mã nhận diện, góc xoay).
- `WS /ws/events` — Đẩy sự kiện tức thời (`PARCEL_SORTED`, `PARCEL_ERROR`, `BELT_STATUS`, `ESP32_LOG`) cho cả Web và Mobile App.

---

## 7. Cấu trúc thư mục dự án

```text
httm-ck/
├── docs/
│   └── ARCHITECTURE.md              # Tài liệu đặc tả kiến trúc (file này)
├── firmware/
│   ├── README.md                    # Ghi chú phần cứng & giao thức UART
│   └── reference/
│       └── robot_teaching_web.ino   # File .ino mẫu tham chiếu chân dây & thiết bị
├── backend/                         # Python FastAPI + AI Pipeline + ESP32 UART
│   ├── app/
│   │   ├── main.py                  # Entrypoint FastAPI
│   │   ├── core/config.py           # Cấu hình hệ thống & ánh xạ khu vực
│   │   ├── api/                     # REST endpoints & WebSocket
│   │   ├── hardware/esp32_serial.py # Giao tiếp UART với ESP32-S3
│   │   ├── ai/                      # YOLO-OBB, Decoder, OCR Fallback, Calibration
│   │   └── db/                      # SQLAlchemy models & kết nối DB
│   ├── storage/snapshots/           # Ảnh chụp bưu kiện minh chứng
│   └── requirements.txt
├── ai_training/                     # Dataset, config & script huấn luyện YOLO11n-OBB
│   ├── configs/parcel_obb.yaml
│   ├── dataset/
│   ├── scripts/
│   └── weights/
├── web/                             # Web Dashboard (React / Vite / Next.js)
├── mobile/                          # Mobile App (Flutter / React Native)
├── .gitignore
└── README.md
```

---

## 8. Lộ trình triển khai (4 giai đoạn)

1. **Giai đoạn 1 — Core Pipeline & Phần cứng:** Giao tiếp UART với ESP32-S3 + Camera đọc QR/Barcode (chuỗi & JSON) + phân loại 4 khu vực cơ bản.
2. **Giai đoạn 2 — Deep Learning & Định vị gắp:** Thu thập dữ liệu, huấn luyện `YOLO11n-OBB` (4 lớp) + tích hợp `PaddleOCR` fallback + hiệu chuẩn Homography tính `(x, y, θ)`.
3. **Giai đoạn 3 — Backend + Database + Web Dashboard:** Hoàn thiện FastAPI, SQLite, stream camera live, bảng điều khiển và biểu đồ thống kê.
4. **Giai đoạn 4 — Mobile App & Kiểm thử tổng thể:** Xây dựng App kết nối chung Backend, cảnh báo hàng lỗi, chạy thực nghiệm đánh giá độ chính xác cho báo cáo cuối kỳ.
