"""Huấn luyện mô hình YOLO11n-OBB phát hiện QR/Barcode ở nhiều góc xoay và điều kiện ánh sáng xấu."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

import torch
from ultralytics import YOLO

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA = ROOT / "ai_training" / "configs" / "parcel_obb.yaml"
DEFAULT_BASE_MODEL = ROOT / "ai_training" / "weights" / "yolo11n-obb.pt"
DEFAULT_WEIGHTS_OUT = ROOT / "ai_training" / "weights" / "best.pt"
RUNS_DIR = ROOT / "runs" / "obb"


def select_device(requested: str) -> str:
    if requested != "auto":
        return requested
    if torch.cuda.is_available():
        return "0"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def main() -> None:
    parser = argparse.ArgumentParser(description="Train YOLO11n-OBB for rotated & harsh-lighting QR/Barcode detection.")
    parser.add_argument("--model", default=str(DEFAULT_BASE_MODEL), help="Pretrained YOLO-OBB base weights")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, help="Path to parcel_obb.yaml")
    parser.add_argument("--epochs", type=int, default=35, help="Number of training epochs")
    parser.add_argument("--imgsz", type=int, default=640, help="Training image size")
    parser.add_argument("--batch", type=int, default=16, help="Batch size")
    parser.add_argument("--device", default="auto", help="auto | mps | cpu | 0")
    parser.add_argument("--name", default="parcel_codes_obb", help="Run name")
    parser.add_argument("--out", type=Path, default=DEFAULT_WEIGHTS_OUT, help="Destination path for best.pt")
    args = parser.parse_args()

    device = select_device(args.device)
    print(f"[train_obb] model={args.model} device={device} epochs={args.epochs} imgsz={args.imgsz} batch={args.batch}")

    model = YOLO(args.model)
    results = model.train(
        data=str(args.data.resolve()),
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=device,
        project=str(RUNS_DIR),
        name=args.name,
        exist_ok=True,
        patience=12,
        workers=4,
        # Tăng cường góc xoay toàn phần & ánh sáng khắc nghiệt
        degrees=180.0,
        translate=0.15,
        scale=0.60,
        shear=6.0,
        perspective=0.0008,
        hsv_h=0.03,
        hsv_s=0.70,
        hsv_v=0.60,
        fliplr=0.5,
        flipud=0.5,
        mosaic=0.8,
        erasing=0.15,
    )

    best_pt = Path(results.save_dir) / "weights" / "best.pt"
    if not best_pt.exists():
        raise FileNotFoundError(f"Không tìm thấy trọng số best.pt tại {best_pt}")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(best_pt, args.out)
    print(f"[train_obb] Đã lưu trọng số tốt nhất tại {args.out}")

    # Đánh giá trên tập test độc lập
    best_model = YOLO(str(args.out))
    metrics = best_model.val(data=str(args.data.resolve()), split="test", imgsz=args.imgsz, device=device)
    print(
        f"[train_obb] TEST metrics: mAP50={metrics.box.map50:.4f}, "
        f"mAP50-95={metrics.box.map:.4f}, P={metrics.box.mp:.4f}, R={metrics.box.mr:.4f}"
    )


if __name__ == "__main__":
    main()
