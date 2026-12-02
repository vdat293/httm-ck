# AI Training (YOLO11n-OBB)

Thư mục này dùng để lưu trữ dataset, file cấu hình và trọng số huấn luyện cho mô hình **YOLO11n-OBB** (Oriented Bounding Box).

## 4 lớp cần gán nhãn (`configs/parcel_obb.yaml`)
0. `parcel_ok`: Bưu kiện nguyên vẹn (dùng OBB để lấy tâm `(x, y)` và góc xoay `θ`).
1. `parcel_damaged`: Bưu kiện bị móp méo, rách vỏ (đẩy thẳng vào `ZONE_ERROR`).
2. `qr_code`: Vùng chứa mã QR trên nhãn bưu kiện.
3. `barcode`: Vùng chứa mã vạch 1D trên nhãn bưu kiện.

## Cấu trúc thư mục
- `dataset/images/{train,val}`: Ảnh chụp bưu kiện từ camera băng tải.
- `dataset/labels/{train,val}`: File nhãn định dạng YOLO-OBB (`class x1 y1 x2 y2 x3 y3 x4 y4`).
- `weights/`: Lưu file trọng số sau khi train (`best.pt`).
- `scripts/`: Script gán nhãn, tăng cường dữ liệu (augmentation) và huấn luyện.
