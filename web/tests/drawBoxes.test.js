import test from "node:test";
import assert from "node:assert/strict";
import { cameraShapes } from "../src/controllers/drawBoxes.js";

const obb = [[110, 30], [250, 30], [250, 160], [110, 160]];
const code = { class: "qr_code", bbox: [[140, 70], [215, 70], [215, 130], [140, 130]], source: "live_obb" };
const frame = { frame_size: [640, 480], objects: [{ obb, live_code_boxes: [code] }] };

test("unreadable QR has a separate outline, even with no parcel", () => {
  const shapes = cameraShapes(frame, []);
  assert.equal(shapes.length, 2);
  assert.deepEqual(shapes.find(s => s.qr).points, code.bbox);
  assert.match(shapes.find(s => !s.qr).label, /Chưa xác nhận/);
  const lone = cameraShapes({objects: [], unmatched_live_boxes: [code]}, []);
  assert.equal(lone.length, 1);
  assert.ok(lone[0].qr);
});

test("only a matching line confirmation can mark the parcel as verified", () => {
  const scan = { state: "locked", label: "NAM-001", obb };
  const parcel = scans => cameraShapes(frame, scans).find(s => !s.qr);
  assert.match(parcel([scan]).label, /Đã xác nhận · NAM-001/);
  assert.doesNotMatch(parcel([{...scan, obb: obb.map(([x,y]) => [x+250,y])}]).label, /NAM-001/);
  assert.doesNotMatch(parcel([scan, scan]).label, /NAM-001/);
  assert.deepEqual(cameraShapes({objects: []}, [scan]), []);
});

test("do not show stale projected coordinates or paint barcode as QR", () => {
  const boxes = [{...code, source: "projected"}, {...code, class: "barcode"}];
  const shapes = cameraShapes({objects: [{bbox: [110,30,250,160], candidate: true, live_code_boxes: boxes}]}, []);
  assert.equal(shapes.length, 2);
  assert.equal(shapes[0].label, "Vùng mã");
  assert.deepEqual(shapes[1].points, obb);
  assert.match(shapes[1].label, /Vật nghi vấn/);
  assert.deepEqual(cameraShapes(null, []), []);
});
