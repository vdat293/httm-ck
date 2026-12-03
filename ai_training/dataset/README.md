# AI Training (YOLO11n-OBB)

Thư mục này dùng để lưu trữ dataset, file cấu hình và trọng số huấn luyện cho mô hình **YOLO11n-OBB** (Oriented Bounding Box).

## 4 lớp cần gán nhãn (`configs/parcel_obb.yaml`)
0. `parcel_ok`: Bưu kiện nguyên vẹn (dùng OBB để lấy tâm `(x, y)` và góc xoay `θ`).
1. `parcel_damaged`: Bưu kiện bị móp méo, rách vỏ (đẩy thẳng vào `ZONE_ERROR`).
2. `qr_code`: Vùng chứa mã QR trên nhãn bưu kiện.
3. `barcode`: Vùng chứa mã vạch 1D trên nhãn bưu kiện.

## Bộ dữ liệu tổng hợp QR và mã vạch

| Tập | QR | Code 128 | Code 39 | EAN-13 | Tổng |
| --- | ---: | ---: | ---: | ---: | ---: |
| `train` | 120 | 40 | 40 | 40 | 240 |
| `val` | 24 | 8 | 8 | 8 | 48 |
| `test` | 24 | 8 | 8 | 8 | 48 |
| Quét thử | 12 | 4 | 4 | 4 | 24 |

- `images/{train,val,test}` chứa ảnh JPEG 640×640. Mỗi ảnh có một mã với góc xoay, tỷ lệ, nền và điều kiện sáng khác nhau. Các mẫu khó có thêm biến dạng phối cảnh, nhiễu và nhòe.
- `labels/{train,val,test}` chứa nhãn cùng tên theo định dạng YOLO-OBB `class x1 y1 x2 y2 x3 y3 x4 y4`. Bốn góc bao quanh phần in của mã, với tọa độ chuẩn hóa theo kích thước ảnh.
- `decoder_fixtures/images` chứa PNG nền trắng để quét từng mã. Hai tờ `decoder_fixtures/qr-print.png` và `decoder_fixtures/barcodes-print.png` có thể mở trên màn hình hoặc in để quét bằng camera.
- `synthetic_codes.json` ghi đường dẫn, định dạng, payload, mức biến đổi và kết quả phân vùng mong đợi. Payload là duy nhất trên cả bốn tập. QR chứa chuỗi hoặc JSON, có cả địa danh tiếng Việt. Mã EAN-13 được phân vào `ERROR` vì payload chỉ chứa số. Các mã đọc được nhưng chứa vùng lạ cũng có giá trị mong đợi là `ERROR`.

Ảnh tổng hợp chỉ cung cấp lớp `qr_code` và `barcode`. Để huấn luyện đủ bốn lớp và đánh giá trên băng tải, bổ sung ảnh camera thật có nhãn `parcel_ok` và `parcel_damaged`.

## Tạo lại và sử dụng

Chạy từ thư mục gốc dự án bằng môi trường Python của backend đã có NumPy, OpenCV và ZXing-C++ 3.x.

```bash
backend/.venv/bin/python ai_training/scripts/generate_codes.py
```

Script dùng seed cố định và ghi lại các tệp có tên `synthetic_*`, manifest và hai tờ in. Git bỏ qua các tệp được sinh này.

Trong môi trường có Ultralytics, dùng tập `train` và `val` để huấn luyện, rồi đánh giá bộ trọng số trên tập `test`.

```bash
yolo obb train model=yolo11n-obb.pt data="$PWD/ai_training/configs/parcel_obb.yaml" imgsz=640 project=runs/obb name=parcel_codes
yolo obb val model=runs/obb/parcel_codes/weights/best.pt data="$PWD/ai_training/configs/parcel_obb.yaml" split=test
```

Để thử bộ giải mã qua API, gửi một ảnh PNG từ `decoder_fixtures/images` đến `POST /api/parcels/decode-image?dispatch_robot=false` bằng trường multipart `file`. Đối chiếu `parcel.raw_payload`, `parcel.zone` và `parcel.detect_method` với manifest.

Với ZXing-C++ 3.2.0.post1, API trả đúng kết quả cho 24/24 ảnh PNG nền trắng. Giải mã trực tiếp ảnh JPEG trong tập `test` cho 40/48 kết quả đúng, 7 ảnh không đọc được và 1 ảnh EAN-13 đọc sai payload. `expected_zone` trong manifest là vùng mong đợi khi payload được đọc đúng.
