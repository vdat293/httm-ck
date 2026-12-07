# AI Training (YOLO11n-OBB)

Thư mục này dùng để lưu trữ dataset, file cấu hình, script huấn luyện và trọng số cho mô hình **YOLO11n-OBB** (Oriented Bounding Box).

## 4 lớp trong cấu hình (`configs/parcel_obb.yaml`)
0. `parcel_ok`: Bưu kiện nguyên vẹn (dùng OBB để lấy tâm `(x, y)` và góc xoay `θ`).
1. `parcel_damaged`: Bưu kiện bị móp méo, rách vỏ (đẩy thẳng vào `ZONE_ERROR`).
2. `qr_code`: Vùng chứa mã QR trên nhãn bưu kiện.
3. `barcode`: Vùng chứa mã vạch 1D trên nhãn bưu kiện.

## Bộ dữ liệu tổng hợp đa góc xoay & điều kiện ánh sáng khắc nghiệt

| Tập | QR | Code 128 | Code 39 | EAN-13 | Tổng ảnh |
| --- | ---: | ---: | ---: | ---: | ---: |
| `train` | 600 | 200 | 200 | 200 | 1.200 |
| `val` | 120 | 40 | 40 | 40 | 240 |
| `test` | 120 | 40 | 40 | 40 | 240 |
| Quét thử (`decoder_fixtures`) | 12 | 4 | 4 | 4 | 24 |

- `images/{train,val,test}` chứa ảnh JPEG `640×640` với **xoay tự do 360°** cho cả QR và mã vạch 1D, nhiều kích thước từ tem nhỏ trên nắp trụ (`60–175 px`) đến tem lớn (`180–360 px`), biến dạng phối cảnh 3D, bối cảnh băng chuyền xanh kèm thân trụ/nhiều vật thể cạnh nhau (~35% ảnh có 2 mã) và 8 nhóm điều kiện ánh sáng/quang học (`clean`, `camera`, `overexposed`, `lowlight`, `shadow`, `glare`, `blur`, `extreme`).
- `labels/{train,val,test}` chứa nhãn cùng tên theo định dạng YOLO-OBB `class x1 y1 x2 y2 x3 y3 x4 y4` (tọa độ chuẩn hóa).
- `decoder_fixtures/images` chứa 24 ảnh PNG nền trắng sạch kèm 2 tờ in `qr-print.png` và `barcodes-print.png`.
- `synthetic_codes.json` ghi đường dẫn, định dạng, profile ánh sáng, payload và phân vùng mong đợi (gồm cả dữ liệu vận đơn thật từ `backend/app/ai/sample_shipments.json`).

Ảnh tổng hợp cung cấp lớp `qr_code` và `barcode`. Để mở rộng sang lớp `parcel_ok` và `parcel_damaged`, bổ sung ảnh camera thật gán nhãn OBB vào cùng cấu trúc thư mục.

## Sinh dữ liệu và huấn luyện

Chạy từ thư mục gốc dự án bằng môi trường Python của backend:

```bash
backend/.venv/bin/python ai_training/scripts/generate_codes.py
backend/.venv/bin/python ai_training/scripts/train_obb.py --epochs 30 --batch 16 --imgsz 640
```

Script `train_obb.py` tự chọn GPU (`mps` trên Apple Silicon / CUDA / CPU), áp dụng tăng cường dữ liệu xoay toàn phần (`degrees=180.0`) và biến thiên ánh sáng mạnh (`hsv_v=0.6`, `hsv_s=0.7`, `perspective=0.0008`), đánh giá trên tập `test`, và sao chép trọng số tốt nhất vào `ai_training/weights/best.pt`.

Khi `ai_training/weights/best.pt` tồn tại, `backend/app/ai/decoder.py` tự động dùng mô hình YOLO-OBB này để phát hiện vùng mã bị xoay/lóa/tối, nắn thẳng phối cảnh (rectify) kèm quiet zone và tăng cường độ nét/tương phản trước khi giải mã bằng ZXing-C++.
