/* Các tọa độ lắp ráp dùng mm, trục Y hướng lên và Z hướng về mặt trước. */
"use strict";

const add = (a, b) => a.map((value, i) => value + b[i]);
const sub = (a, b) => a.map((value, i) => value - b[i]);
const scale = (a, k) => a.map(value => value * k);
const dot = (a, b) => a.reduce((sum, value, i) => sum + value * b[i], 0);
const cross = (a, b) => [
  a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0],
];
const unit = a => scale(a, 1 / Math.hypot(...a));
const axes = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
const rgb = hex => hex.match(/../g).map(value => parseInt(value, 16) / 255);
const groups = [
  ["Băng tải", "6fbea1", [-49, 92, -29], "Băng cao su xanh trên khung kim loại, có con lăn hai đầu."],
  ["Camera 1", "a9cfee", [-220, 246, -33], "Camera ở đầu trái băng tải, gắn trên khung ống trắng."],
  ["Camera 2", "a9cfee", [117, 303, -137], "Camera gần đầu gắp và các khay phân loại, gắn trên cột gỗ."],
  ["Cánh tay robot · 6 servo", "c2bddb", [124, 238, 99], "Sáu servo thể hiện các khớp xoay đế, vai, khuỷu, cổ tay, xoay đầu gắp và đóng mở kẹp."],
  ["4 khay phân loại", "e4dcca", [238, 48, 45], "Thùng lỗi đặt riêng trước băng tải. Tâm Bắc, Trung, Nam cách mép trước lần lượt 20,5 cm, 29 cm và 37,5 cm."],
  ["ESP32-S3 DevKit", "84d3ab", [-15, 53, 145], "Bộ điều khiển trung tâm, kết nối máy tính qua USB–UART."],
  ["PCA9685", "84d3ab", [17, 43, 208], "Mạch I²C 0x40, phát PWM 50 Hz cho 6 servo."],
  ["BTS7960", "82bcea", [-139, 54, 158], "Driver cầu H, điều khiển động cơ băng tải bằng PWM."],
  ["JGB37-545 + encoder", "d7bb80", [-177, 83, -117], "Động cơ DC giảm tốc, có encoder A/B, nối với con lăn đầu trái."],
  ["Cảm biến LM393", "f2c86e", [144, 119, -99], "Cảm biến phát hiện vật trên băng tải, đặt gần đầu gắp."],
  ["Hai bộ nguồn", "c6d2dc", [-238, 70, 115], "Nguồn servo 5–6 V và nguồn động cơ; hai bộ nguồn dùng chung GND theo danh sách linh kiện."],
  ["Đế gỗ 60 × 50 cm", "d1a177", [-77, 16, 247], "Kích thước mặt đế 600 × 500 mm theo ảnh. Độ dày minh họa là 18 mm."],
  ["Giỏ nạp bưu kiện", "e7b16e", [-144, 202, -29], "Giỏ minh họa đặt trên đầu trái của băng tải. Bấm Thả bưu kiện để chạy mô phỏng."],
].map(([name, color, anchor, description]) => ({name, color, anchor, description, meshes: new Map()}));

const steel = "a6afb0", darkSteel = "646e71", black = "23282b", charcoal = "30363b";
const bolt = "cbd1ce", pcb = "266b58";
const armParts = ["Đế xoay", "Khâu vai", "Khâu khuỷu", "Cổ tay và bàn kẹp", "Má kẹp trái", "Má kẹp phải"]
  .map(name => ({name, meshes: new Map()}));
let group;
const select = index => { group = groups[index]; };

function shiftGroupZ(part, distance) {
  for (const {positions} of part.meshes.values()) {
    for (let i = 2; i < positions.length; i += 3) positions[i] += distance;
  }
  part.anchor[2] += distance;
}

function material(color) {
  if (!group.meshes.has(color)) group.meshes.set(color, {positions: [], normals: []});
  return group.meshes.get(color);
}

function triangle(mesh, a, b, c, normal) {
  mesh.positions.push(...a, ...b, ...c);
  mesh.normals.push(...normal, ...normal, ...normal);
}

function quad(mesh, a, b, c, d, normal) {
  triangle(mesh, a, b, c, normal);
  triangle(mesh, a, c, d, normal);
}

function box(color, center, size, basis = axes) {
  const mesh = material(color);
  for (let i = 0; i < 3; i++) {
    const j = (i + 1) % 3, k = (i + 2) % 3;
    const u = scale(basis[j], size[j] / 2), v = scale(basis[k], size[k] / 2);
    for (const sign of [-1, 1]) {
      const n = scale(basis[i], sign);
      const p = add(center, scale(n, size[i] / 2));
      const t = scale(v, sign);
      quad(mesh, sub(sub(p, u), t), add(sub(p, t), u), add(add(p, u), t), add(sub(p, u), t), n);
    }
  }
}

function basisBetween(from, to) {
  const y = unit(sub(to, from));
  const reference = Math.abs(y[0]) < .94 ? axes[0] : axes[2];
  const z = unit(cross(reference, y));
  return [cross(y, z), y, z];
}

function beam(color, from, to, width, depth) {
  box(color, scale(add(from, to), .5), [width, Math.hypot(...sub(to, from)), depth], basisBetween(from, to));
}

function rod(color, from, to, radius, segments = 16) {
  const mesh = material(color);
  const [u, axis, v] = basisBetween(from, to);
  const ring = angle => add(scale(u, Math.cos(angle)), scale(v, -Math.sin(angle)));
  for (let i = 0; i < segments; i++) {
    const t = i * 2 * Math.PI / segments, s = (i + 1) * 2 * Math.PI / segments;
    const a = scale(ring(t), radius), b = scale(ring(s), radius);
    const lowA = add(from, a), lowB = add(from, b), highA = add(to, a), highB = add(to, b);
    quad(mesh, lowA, lowB, highB, highA, ring((t + s) / 2));
    triangle(mesh, from, lowB, lowA, scale(axis, -1));
    triangle(mesh, to, highA, highB, axis);
  }
}

function upright(color, x, z, low, high, radius, segments) {
  rod(color, [x, low, z], [x, high, z], radius, segments);
}

function screw(x, z, y, radius = 2.3) {
  upright(bolt, x, z, y, y + 1.4, radius, 8);
  box(darkSteel, [x, y + 1.45, z], [radius * 1.4, .12, .55]);
}

function cable(color, points, radius = 1.5) {
  let previous = points[0];
  for (let i = 0; i < points.length - 1; i++) {
    const a = points[Math.max(0, i - 1)], b = points[i];
    const c = points[i + 1], d = points[Math.min(points.length - 1, i + 2)];
    for (let step = 1; step <= 6; step++) {
      const t = step / 6;
      const next = b.map((value, j) => .5 * (2 * value + (-a[j] + c[j]) * t
        + (2 * a[j] - 5 * value + 4 * c[j] - d[j]) * t * t
        + (-a[j] + 3 * value - 3 * c[j] + d[j]) * t * t * t));
      rod(color, previous, next, radius, 7);
      previous = next;
    }
  }
}

select(11);
box("c69763", [0, 9, 0], [599.8, 18, 499.8]);
box("d5ac7b", [0, 17.65, 0], [600, .7, 500]);
let randomSeed = 240;
function random() {
  randomSeed = (1664525 * randomSeed + 1013904223) >>> 0;
  return randomSeed / 4294967296;
}
for (let i = 0; i < 165; i++) {
  const x = random() * 596 - 298, z = random() * 490 - 245;
  const length = Math.min(10 + random() * 82, (298 - Math.abs(x)) * 2);
  box(i % 2 ? "d9b183" : "cca274", [x, 18.025, z], [length, .05, .15 + random() * .7]);
}
for (const y of [3, 6, 9, 12, 15]) {
  const color = y % 2 ? "b08359" : "d2a773";
  for (const z of [-249.95, 249.95]) box(color, [0, y, z], [600, .55, .1]);
  for (const x of [-299.95, 299.95]) box(color, [x, y, 0], [.1, .55, 500]);
}
for (const x of [-283, 282]) for (const z of [-232, 232]) screw(x, z, 18, 3);

select(0);
const beltEnds = [-206, 153];
for (const x of beltEnds) {
  for (const z of [-87, 27]) {
    box(darkSteel, [x, 32, z], [19, 28, 12]);
    box(steel, [x, 20, z], [28, 4, 22]);
    screw(x - 9, z, 22);
  }
  rod("285344", [x, 54, -83], [x, 54, 24], 11, 24);
  rod(steel, [x, 54, -95], [x, 54, 37], 5, 14);
}
box("30634f", [-26.5, 54, -29.5], [359, 22, 107]);
box("34715c", [-26.5, 64.8, -29.5], [359, .6, 104]);
for (const z of [-85, 26]) {
  box(darkSteel, [-26.5, 47, z], [394, 15, 5]);
  box(steel, [-26.5, 51, z], [394, 8, 5.2]);
  for (const x of [-212, -138, -61, 15, 91, 153]) {
    rod(bolt, [x, 50, z], [x, 50, z + (z < 0 ? -3.3 : 3.3)], 2.7, 8);
  }
}
box("d9dfd0", [-36, 65.2, -25], [10, .25, 26]);
box("d9dfd0", [-43, 65.2, -25], [4, .25, 8]);
// Mũi tên nhỏ trên mặt băng.
{
  const mesh = material("d9dfd0"), normal = [0, 1, 0];
  triangle(mesh, [-31, 65.3, -39], [-31, 65.3, -11], [-16, 65.3, -25], normal);
}

select(8);
rod(steel, [-206, 54, -91], [-206, 54, -100], 7, 12);
rod(darkSteel, [-206, 54, -100], [-206, 54, -121], 18.5, 24);
rod("bba36c", [-206, 54, -121], [-206, 54, -166], 16.5, 24);
rod(steel, [-206, 54, -146], [-206, 54, -161], 16.7, 24);
rod(black, [-206, 54, -166], [-206, 54, -176], 13, 20);
box(pcb, [-206, 54, -177], [22, 14, 2]);
box(darkSteel, [-206, 25, -123], [43, 14, 22]);
for (const x of [-222, -190]) screw(x, -123, 32);

select(1);
box("aeb8b9", [-273, 22, -135], [42, 8, 52]);
for (const x of [-286, -261]) for (const z of [-151, -120]) screw(x, z, 26);
upright("e7e6dc", -273, -135, 24, 237, 13);
rod("e7e6dc", [-273, 234, -135], [-273, 234, -40], 12);
rod("c9ceca", [-273, 234, -42], [-247, 228, -30], 9);
upright("e5e5da", -273, -135, 216, 241, 15);
box(black, [-221, 222, -27], [87, 17, 36]);
box(charcoal, [-221, 231, -27], [79, 2, 31]);
rod("191e23", [-218, 215, -25], [-212, 206, -26], 11, 20);
rod("44778e", [-212, 206, -26], [-210, 203, -26.3], 7, 20);
for (let i = 0; i < 8; i++) box("414b4e", [-256 + i * 3, 231.9, -27], [.8, .3, 18]);
cable(black, [[-254, 228, -42], [-271, 229, -88], [-283, 201, -132], [-285, 37, -138], [-297, 26, -189]], 2);

select(2);
box("a77a4f", [119, 21, -195], [52, 6, 44]);
box("b38b61", [119, 145, -195], [30, 246, 32]);
for (const x of [108, 115, 124, 129]) box("c09a70", [x, 153, -178.9], [.55, 218, .3]);
for (const x of [99, 139]) screw(x, -195, 24);
box(darkSteel, [117, 266, -166], [38, 7, 91]);
box(black, [117, 272, -132], [102, 20, 43]);
box("3e464b", [117, 282.5, -133], [93, 2, 37]);
box(black, [117, 291, -163], [55, 12, 13]);
rod("191e23", [115, 264, -128], [119, 254, -120], 12, 20);
rod("44778e", [119, 254, -120], [120.5, 250.2, -117], 7, 20);
for (const x of [80, 151]) box("525a5e", [x, 283.8, -132], [8, .5, 20]);
cable(black, [[72, 272, -148], [98, 259, -195], [106, 185, -199], [109, 36, -204], [67, 25, -226], [-131, 23, -224]], 2);

select(3);
const armColor = "333a3f", servoColor = "22282d";
const armShiftZ = -30;
box(black, [140, 22, 146], [105, 8, 99]);
box(charcoal, [140, 28, 146], [87, 5, 84]);
for (const x of [97, 182]) for (const z of [107, 184]) screw(x, z, 26, 3);
shiftGroupZ(group, armShiftZ);
group = armParts[0];
upright(armColor, 140, 146, 30, 47, 35, 32);
upright(steel, 140, 146, 35, 38, 36, 32);
upright(black, 140, 146, 45, 54, 29, 24);
box(servoColor, [140, 55, 146], [45, 25, 28]);
const shoulder = [140, 83, 146], elbow = [128, 206, 106], wrist = [106, 154, 15];

function servo(center, width = 48, height = 36, depth = 34) {
  const [x, y, z] = center;
  box(servoColor, center, [width, height, depth]);
  box(armColor, [x, y + height * .36, z], [width + 10, height * .19, depth + 4]);
  for (const side of [-1, 1]) {
    const face = x + side * (width / 2);
    rod(darkSteel, [face, y, z], [face + side * 3, y, z], height * .30, 20);
    rod(bolt, [face + side * 3, y, z], [face + side * 4, y, z], height * .10, 12);
    for (const offset of [-.36, .36]) {
      rod(steel, [face, y + height * offset, z + depth * .35],
        [face + side * .8, y + height * offset, z + depth * .35], 1.45, 8);
    }
  }
}
group = armParts[1];
servo(shoulder, 55, 47, 50);
group = armParts[2];
servo(elbow);
for (const offset of [-30, 30]) {
  group = armParts[1];
  const shift = [offset, 0, 0];
  beam(armColor, add(shoulder, shift), add(elbow, shift), 5, 26);
  beam(darkSteel, add([140, 103, 139], shift), add([128, 183, 113], shift), 5.3, 10);
  group = armParts[2];
  const foreShift = [offset * .78, 0, 0];
  beam(armColor, add(elbow, foreShift), add(wrist, foreShift), 4.5, 22);
}
group = armParts[3];
servo(wrist, 39, 31, 31);
servo([106, 126, -2], 36, 25, 27);
servo([106, 106, -12], 31, 19, 24);
rod(darkSteel, [106, 144, 13], [106, 117, -8], 10, 18);
box(armColor, [106, 95, -14], [47, 5, 31]);
for (const side of [-1, 1]) {
  group = armParts[side < 0 ? 4 : 5];
  const x = 106 + side * 20;
  beam(steel, [x, 95, -13], [x + side * 8, 83, -20], 6, 14);
  beam(black, [x + side * 8, 83, -20], [x + side * 4, 70, -25], 7, 12);
  beam(black, [x + side * 4, 70, -25], [x + side * 1, 70, -26], 8, 11);
}
for (const [index, color] of ["af473a", "564442", "cc9450"].entries()) {
  const offset = index * 3;
  group = armParts[1];
  cable(color, [[169 + offset, 78, 153], [174 + offset, 121, 152], [165 + offset, 187, 128], [153 + offset, 205, 108]], 1.3);
  group = armParts[2];
  cable(color, [[151 + offset, 205, 109], [149 + offset, 198, 69], [127 + offset, 156, 16]], 1.3);
  group = armParts[3];
  cable(color, [[127 + offset, 156, 16], [125 + offset, 133, 4], [124 + offset, 108, -9]], 1.3);
}

select(4);
const trayLetters = {
  F: ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
  B: ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
  T: ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
  N: ["10001", "11001", "11001", "10101", "10011", "10011", "10001"],
};
const trayCapacity = 2;
const widthMm = 70, depthMm = 50, heightMm = 30, wall = 2;
const deckY = 18, trayFloor = deckY + wall;
const deckDepth = 500, frontGap = 180, rearGap = 100;
const trayGap = (deckDepth - frontGap - rearGap - 3 * depthMm) / 2;
const firstZ = deckDepth / 2 - frontGap - depthMm / 2;
const pitch = depthMm + trayGap;
const trays = [
  ["F", "Hàng lỗi", -63, 70, "bd394c", 20],
  ["B", "Bắc", 238, firstZ, "2465b6", 10],
  ["T", "Trung", 238, firstZ - pitch, "06796c", 20],
  ["N", "Nam", 238, firstZ - 2 * pitch, "bb6414", 30],
].map(([letter, name, x, z, color, height]) => ({letter, name, x, z, color, height}));
const trayByLetter = new Map(trays.map(tray => [tray.letter, tray]));
for (const {letter, x, z, color} of trays) {
  const y = trayFloor + (heightMm - wall) / 2;
  box("e9eef2", [x, deckY + wall / 2, z], [widthMm, wall, depthMm]);
  for (const side of [-1, 1]) {
    box(color, [x + side * (widthMm - wall) / 2, y, z], [wall, heightMm - wall, depthMm - 2 * wall]);
    box(color, [x, y, z + side * (depthMm - wall) / 2], [widthMm, heightMm - wall, wall]);
  }
  for (const [row, pattern] of trayLetters[letter].entries()) {
    for (const run of pattern.matchAll(/1+/g)) {
      const width = run[0].length;
      const column = run.index + (width - 1) / 2;
      box(color, [x + (column - 2) * 4, trayFloor + .01, z + (row - 3) * 4], [width * 4, .02, 4]);
    }
  }
}

function board(x, z, width, length, color) {
  box(color, [x, 25, z], [width, 2, length]);
  for (const dx of [-width / 2 + 4, width / 2 - 4]) {
    for (const dz of [-length / 2 + 4, length / 2 - 4]) {
      upright(darkSteel, x + dx, z + dz, 18, 24, 2.4, 8);
      screw(x + dx, z + dz, 26, 1.6);
    }
  }
}

function pins(x, z, count, lengthwise = true, pitch = 2.54) {
  box(black, [x, 28, z], lengthwise ? [2.5, 4, count * pitch] : [count * pitch, 4, 2.5]);
  for (let i = 0; i < count; i++) {
    const offset = (i - (count - 1) / 2) * pitch;
    box("cda35c", [x + (lengthwise ? 0 : offset), 31.5, z + (lengthwise ? offset : 0)], [.7, 4, .7]);
  }
}

function terminal(x, z, count, color) {
  box(color, [x, 31, z], [count * 5.1, 10, 9]);
  for (let i = 0; i < count; i++) screw(x + (i - (count - 1) / 2) * 5.1, z, 36, 1.55);
}

select(5);
board(-22, 134, 48, 77, "337a55");
board(-22, 135, 29, 59, "172d30");
pins(-33, 135, 19);
pins(-11, 135, 19);
box(steel, [-22, 28, 119], [16, 4, 20]);
box(black, [-22, 28.2, 109], [17, 4.2, 5]);
for (const x of [-27, -17]) box(steel, [x, 28.7, 161], [8, 5, 7]);
box("17252b", [-22, 20.5, 176], [11, 5, 17]);
cable(black, [[-22, 27, 169], [-22, 29, 181], [-40, 27, 223], [-96, 25, 236], [-124, 18, 268]], 2);
shiftGroupZ(group, 17);

select(6);
board(21, 207, 65, 28, "356d53");
box(black, [21, 27, 201], [11, 2, 7]);
terminal(-2, 202, 2, "4d886e");
for (const [index, color] of ["62452f", "9b4440", "ba9867"].entries()) {
  box(color, [27, 28, 207 + index * 3.3], [42, 4.3, 3.1]);
  pins(27, 207 + index * 3.3, 16, false);
}

select(7);
board(-139, 158, 58, 52, "2c6690");
box(black, [-138, 30, 154], [34, 9, 28]);
for (let i = 0; i < 7; i++) box(charcoal, [-151 + i * 4.3, 37, 154], [1.5, 8, 26]);
terminal(-144, 176, 4, "45826f");
pins(-139, 137, 8, false);

select(9);
box(darkSteel, [142, 58, -114], [16, 79, 13]);
box(steel, [142, 20, -117], [24, 4, 24]);
screw(142, -124, 22);
rod("d5aa43", [142, 96, -123], [142, 96, -97], 9, 18);
rod(black, [142, 96, -97], [142, 96, -85], 8.5, 18);
rod("745035", [142, 96, -85], [142, 96, -84], 5.8, 16);
box(pcb, [150, 27, -136], [17, 2, 33]);
box("1f322c", [150, 29, -136], [6, 2, 7]);
box("4e83a1", [150, 30, -145], [7, 4, 7]);

select(10);
function powerSupply(x, z, width, length, height) {
  box("8d9798", [x, 18 + height / 2, z], [width, height, length]);
  box("b4bcbb", [x, 18 + height, z], [width + .5, 1, length]);
  box(charcoal, [x, 25, z + length / 2 + 1], [width - 14, 13, 5]);
  for (let i = -width / 2 + 8; i < width / 2 - 6; i += 7) {
    for (let j = -length / 2 + 8; j < length / 2 - 9; j += 7) {
      upright("434b4b", x + i, z + j, 18.5 + height, 18.65 + height, 1.8, 8);
    }
    screw(x + i, z + length / 2 + 1, 31.5, 2);
  }
  for (const side of [-1, 1]) for (let i = -length / 2 + 10; i < length / 2 - 7; i += 8) {
    box("626e70", [x + side * (width / 2 + .1), 23 + height / 2, z + i], [.3, height * .43, 2.7]);
  }
}
powerSupply(-236, 121, 90, 151, 32);
powerSupply(-164, -189, 95, 68, 28);

const red = "aa493e", wiringBlack = "363a3b";
for (const [index, color] of [red, wiringBlack].entries()) {
  const shift = index * 5;
  cable(color, [[-242 + shift, 30, 200], [-240 + shift, 24, 223], [-165, 23 + shift, 228],
    [-65, 23 + shift, 236], [-5 + shift, 25, 224], [-1 + shift, 36, 201]], 1.7);
  cable(color, [[-177 + shift, 32, -153], [-149, 24, -130 + shift], [-118, 22, -82 + shift],
    [-104, 22 + shift, 64], [-121, 24 + shift, 127], [-144 + shift, 32, 177]], 1.6);
}
select(8);
cable(red, [[-198, 55, -175], [-181, 37, -153], [-140, 25, -134], [-119, 24, 57], [-137, 31, 175]]);
cable(wiringBlack, [[-213, 52, -175], [-194, 33, -151], [-144, 22, -131], [-124, 22, 62], [-143, 30, 176]]);
select(6);
for (const [index, color] of ["b64a40", "7c543d", "d18f4c", "513e43", "b39d71", "8f5b43"].entries()) {
  const i = index * 3;
  cable(color, [[25 + i, 32, 214], [45 + i, 24, 230 + i / 3], [93 + i, 25, 223 - i / 2],
    [116 + i, 37, 156], [142 + i, 66, 137]], 1.12);
}
cable("e0b74c", [[-9, 30, 146], [6, 26, 149], [-10, 23, 174], [5, 25, 192], [9, 31, 207]], 1.15);
cable("f0e1be", [[-11, 31, 149], [13, 27, 151], [-4, 25, 175], [10, 26, 193], [12, 31, 210]], 1.15);
select(9);
cable(wiringBlack, [[142, 96, -123], [151, 76, -127], [151, 31, -135], [83, 23, -135],
  [51, 22, -81], [36, 22, 45], [5, 27, 145], [-12, 31, 147]], 1.5);

const feedX = -144, beltZ = -29, beltSurface = 65.1;
const parcelHeight = 20;
const loadHeight = 175, beltHeight = beltSurface + parcelHeight / 2;
const dropTime = .7, pauseUntil = .92, arrivalTime = 8.25;
const pickup = [106, beltHeight, beltZ], restGrip = add(pickup, [0, 28, 0]);
const parcelTrack = Array.from({length: 15}, (_, i) => {
  const fraction = i / 14;
  return {time: dropTime * fraction, position: [feedX, loadHeight + (beltHeight - loadHeight) * fraction ** 2, beltZ]};
});
parcelTrack.push(
  {time: pauseUntil, position: [feedX, beltHeight, beltZ]},
  {time: arrivalTime, position: pickup},
);

function parcelPosition(time) {
  const end = parcelTrack.findIndex(frame => frame.time >= time);
  if (end <= 0) return parcelTrack[end === 0 ? 0 : parcelTrack.length - 1].position;
  const a = parcelTrack[end - 1], b = parcelTrack[end];
  const mix = (time - a.time) / (b.time - a.time);
  return add(a.position, scale(sub(b.position, a.position), mix));
}

const blend = (from, to, amount) => add(from, scale(sub(to, from), amount));
const ease = value => value * value * (3 - 2 * value);
const upperLength = Math.hypot(...sub(elbow, shoulder));
const foreLength = Math.hypot(...sub(wrist, elbow));
const handLength = Math.hypot(...sub(pickup, wrist));
const baseAcross = [1, 0, 0];
const shoulderMount = add(shoulder, [0, 0, armShiftZ]);

function linkBasis(from, to, across) {
  const along = unit(sub(to, from));
  const sideways = unit(sub(across, scale(along, dot(across, along))));
  return [sideways, along, cross(sideways, along)];
}

function linkTransform(origin, destination, source, target) {
  const rotate = point => target.reduce((sum, axis, i) => add(sum, scale(axis, dot(source[i], point))), [0, 0, 0]);
  return {rotation: axes.map(rotate).flat(), offset: sub(destination, rotate(origin))};
}

function armTransforms(grip, closure) {
  const radial = [grip[0] - shoulderMount[0], 0, grip[2] - shoulderMount[2]];
  const radius = Math.hypot(...radial);
  const forward = unit(radial);
  const across = cross(forward, axes[1]);
  const extension = Math.max(26, Math.min(79, 43 + (radius - 175) * .44));
  const newWrist = add(sub(grip, scale(forward, extension)), [0, Math.sqrt(handLength ** 2 - extension ** 2), 0]);
  const towardWrist = sub(newWrist, shoulderMount);
  const reach = Math.hypot(...towardWrist);
  const direction = unit(towardWrist);
  const bend = unit(sub(axes[1], scale(direction, dot(axes[1], direction))));
  const along = (upperLength ** 2 - foreLength ** 2 + reach ** 2) / (2 * reach);
  const newElbow = add(add(shoulderMount, scale(direction, along)), scale(bend, Math.sqrt(Math.max(0, upperLength ** 2 - along ** 2))));
  const handBasis = linkBasis(wrist, pickup, baseAcross);
  const handTarget = linkBasis(newWrist, grip, across);
  const hand = linkTransform(wrist, newWrist, handBasis, handTarget);
  const jawTravel = 6 - 10 * closure;
  return [
    linkTransform(shoulder, shoulderMount, axes, [across, axes[1], cross(across, axes[1])]),
    linkTransform(shoulder, shoulderMount, linkBasis(shoulder, elbow, baseAcross), linkBasis(shoulderMount, newElbow, across)),
    linkTransform(elbow, newElbow, linkBasis(elbow, wrist, baseAcross), linkBasis(newElbow, newWrist, across)),
    hand,
    {...hand, offset: sub(hand.offset, scale(handTarget[0], jawTravel))},
    {...hand, offset: add(hand.offset, scale(handTarget[0], jawTravel))},
  ];
}

const transferEnd = 7.4, releaseAt = 5.2, settleAt = 5.55;

// Hai vị trí cùng tọa độ dọc, lệch tâm ngang 16 mm.
function storedPosition(tray, slot) {
  return [tray.x + (slot ? 16 : -16), trayFloor + .02 + tray.height / 2, tray.z];
}

function parcelScale(tray) {
  return [1, (tray?.height ?? parcelHeight) / parcelHeight, 1];
}

function onBelt(position, tray) {
  return add(position, [0, ((tray?.height ?? parcelHeight) - parcelHeight) / 2, 0]);
}

function transferPose(tray, time, slot = 0) {
  const settled = storedPosition(tray, slot);
  const grasp = onBelt(pickup, tray);
  const release = [settled[0], 77, settled[2]];
  const lifted = [pickup[0], 145, pickup[2]];
  const above = [release[0], tray.letter === "N" ? 110 : 120, release[2]];
  const pass = tray.letter === "F" ? [30, 155, 45] : [188, 158, tray.z * .31 - 18];
  const poses = [
    [0, restGrip, 0], [.8, grasp, 0], [1.2, grasp, 1], [2.1, lifted, 1],
    [3, pass, 1], [4.1, above, 1], [4.9, release, 1], [releaseAt, release, 0],
    [6, above, 0], [6.65, pass, 0], [transferEnd, restGrip, 0],
  ];
  const index = poses.findIndex(([end]) => end >= time);
  const last = index < 0 ? poses.length - 1 : Math.max(1, index);
  const [fromTime, from, fromClosure] = poses[last - 1];
  const [toTime, to, toClosure] = poses[last];
  const fraction = ease(Math.max(0, Math.min(1, (time - fromTime) / (toTime - fromTime))));
  const grip = blend(from, to, fraction);
  let position = grasp;
  if (time >= releaseAt) {
    const fall = Math.min(1, (time - releaseAt) / (settleAt - releaseAt));
    position = blend(release, settled, fall ** 2);
  } else if (time >= 1.2) {
    position = grip;
  }
  return {grip, closure: fromClosure + (toClosure - fromClosure) * fraction, position};
}

select(12);
const feedFrame = "939e9b", feedRail = "c0c9c2";
box(darkSteel, [feedX + 2, 20, -108], [44, 4, 30]);
for (const x of [feedX - 12, feedX + 16]) {
  screw(x, -111, 22);
  box(feedFrame, [x, 78, -108], [8, 112, 8]);
  beam(feedFrame, [x, 129, -108], [x, 129, -60], 8, 9);
  beam(darkSteel, [x, 98, -108], [x, 129, -71], 4, 6);
}
for (const side of [-1, 1]) {
  const outerX = feedX + side * 34, innerX = feedX + side * 22;
  const outerZ = beltZ + side * 30, innerZ = beltZ + side * 22;
  box(feedRail, [outerX, 170, beltZ], [4, 4, 64]);
  box(feedRail, [feedX, 170, outerZ], [64, 4, 4]);
  box(feedFrame, [innerX, 126, beltZ], [4, 4, 48]);
  box(feedFrame, [feedX, 126, innerZ], [48, 4, 4]);
  for (const zSide of [-1, 1]) {
    beam(feedRail, [outerX, 170, beltZ + zSide * 30], [innerX, 126, beltZ + zSide * 22], 3.4, 3.4);
  }
  for (const offset of [-20, -10, 0, 10, 20]) {
    beam(feedFrame, [outerX, 168, beltZ + offset], [innerX, 128, beltZ + offset * .73], 1.9, 1.9);
  }
}
for (const offset of [-20, -10, 0, 10, 20]) {
  beam(feedFrame, [feedX + offset, 168, beltZ - 30], [feedX + offset * .73, 128, beltZ - 22], 1.9, 1.9);
}

const parcel = {
  name: "Bưu kiện mẫu",
  description: "Bưu kiện rơi từ giỏ xuống băng tải và dừng tại tay gắp.",
  meshes: new Map(),
};
group = parcel;
box("b78048", [0, -.1, 0], [30, parcelHeight - .2, 30]);
box("dfaa6f", [0, 9.85, 0], [30, .1, 30]);
box("ffffff", [0, 9.95, 0], [30, .1, 30]);

// Cùng quy ước với backend/app/ai/decoder.py. Tem vận đơn mẫu lấy từ sample_shipments.json.
const qrZones = new Map([
  ["B", ["BAC", "MIENBAC", "MB", "HN", "HANOI", "HAIPHONG", "NORTH", "ZONEA", "A"]],
  ["T", ["TRUNG", "MIENTRUNG", "MT", "DN", "DANANG", "HUE", "CENTRAL", "ZONEB", "B"]],
  ["N", ["NAM", "MIENNAM", "MN", "HCM", "TPHCM", "SG", "SAIGON", "CANTHO", "SOUTH", "ZONEC", "C"]],
].flatMap(([letter, aliases]) => aliases.map(alias => [alias, letter])));
const shipmentTrays = new Map([
  ["B", ["260101", "260102", "260103"]],
  ["T", ["260104", "260105", "260106"]],
  ["N", ["260107", "260108", "260109", "260110"]],
].flatMap(([letter, codes]) => codes.map(code => [code, letter])));
const qrExamples = {
  bac: ["260101", false], trung: ["260104", false], nam: ["260107", false],
  damaged: ["260101", true], invalid: ["UNKNOWN-123", false], missing: ["", false],
};
const demoExamples = ["bac", "trung", "nam", "damaged", "bac", "invalid", "trung", "nam", "missing", "damaged"];

function normalizeZone(value) {
  if (typeof value !== "string") return "";
  return value.normalize("NFD").replace(/\p{M}/gu, "").replace(/[đĐ]/g, "D").toUpperCase().replace(/[^A-Z0-9]/g, "");
}

function matchZone(value) {
  if (typeof value !== "string") return undefined;
  return qrZones.get(normalizeZone(value)) ?? value.split(/[\s\-_:/|,]+/)
    .map(token => qrZones.get(normalizeZone(token))).find(Boolean);
}

function reportsFault(value) {
  const marker = normalizeZone(value);
  return ["F", "LOI", "HANGLOI"].includes(marker)
    || (typeof value === "string" && /^(ERROR|DAMAGED|UNREADABLE)(?:$|[\s\-_:/|,])/i.test(value.trim()));
}

function classifyQr({raw, damaged}) {
  const errorTray = trayByLetter.get("F");
  if (damaged) return {tray: errorTray, reason: "Bưu kiện hư hỏng"};
  const text = raw.trim();
  if (!text) return {tray: errorTray, reason: "Không đọc được mã QR"};
  let letter;
  if (text.startsWith("{") || text.startsWith("[")) {
    let data;
    try {
      data = JSON.parse(text);
    } catch {
      return {tray: errorTray, reason: "Nội dung QR không hợp lệ"};
    }
    if (!data || typeof data !== "object" || Array.isArray(data)) {
      return {tray: errorTray, reason: "Nội dung QR không hợp lệ"};
    }
    if (data.damaged === true) return {tray: errorTray, reason: "Bưu kiện hư hỏng"};
    const zone = data.zone || data.region || data.area || data.khu_vuc || data.destination;
    if (reportsFault(zone) || reportsFault(data.status)) return {tray: errorTray, reason: "Mã QR đánh dấu kiện lỗi"};
    if (data.recipient && typeof data.recipient === "object" && Object.hasOwn(data.recipient, "province")) {
      letter = qrZones.get(normalizeZone(data.recipient.province));
    } else {
      const tracking = data.id || data.tracking_code || data.code || data.order_id;
      letter = matchZone(zone) ?? matchZone(tracking);
    }
  } else {
    if (reportsFault(text)) return {tray: errorTray, reason: "Mã QR đánh dấu kiện lỗi"};
    letter = shipmentTrays.get(text) ?? matchZone(text);
  }
  return letter
    ? {tray: trayByLetter.get(letter), reason: "Đọc được khu vực từ mã QR"}
    : {tray: errorTray, reason: "Mã QR không có khu vực hợp lệ"};
}

function exportGlb() {
  const fs = require("node:fs");
  const path = require("node:path");
  const doc = {
    asset: {version: "2.0", generator: "Mô hình trạm phân loại bưu kiện"},
    scene: 0, scenes: [{name: "Trạm phân loại bưu kiện", nodes: []}],
    nodes: [], meshes: [], materials: [], accessors: [], bufferViews: [], buffers: [],
    extras: {baseWidthMm: 600, baseDepthMm: 500, traySizeMm: [widthMm, depthMm, heightMm], trayGapMm: trayGap, trays},
  };
  const chunks = [], materials = new Map();
  let binaryLength = 0;
  const linear = value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4;
  function attribute(values, {type = "VEC3", meters = false, bounds = false, target} = {}) {
    const components = {SCALAR: 1, VEC3: 3, VEC4: 4}[type];
    const bytes = Buffer.alloc(values.length * 4);
    const min = Array(components).fill(Infinity), max = Array(components).fill(-Infinity);
    for (let i = 0; i < values.length; i++) {
      const value = Math.fround(meters ? values[i] / 1000 : values[i]);
      bytes.writeFloatLE(value, i * 4);
      if (bounds) {
        min[i % components] = Math.min(min[i % components], value);
        max[i % components] = Math.max(max[i % components], value);
      }
    }
    chunks.push(bytes);
    const bufferView = doc.bufferViews.push({buffer: 0, byteOffset: binaryLength, byteLength: bytes.length, target}) - 1;
    binaryLength += bytes.length;
    return doc.accessors.push({bufferView, componentType: 5126, count: values.length / components, type, ...(bounds && {min, max})}) - 1;
  }
  for (const part of [...groups, parcel, ...armParts]) {
    const primitives = [];
    for (const [color, mesh] of part.meshes) {
      if (!materials.has(color)) {
        materials.set(color, doc.materials.push({
          name: "#" + color,
          pbrMetallicRoughness: {baseColorFactor: [...rgb(color).map(linear), 1], metallicFactor: 0, roughnessFactor: .72},
        }) - 1);
      }
      primitives.push({
        attributes: {
          POSITION: attribute(mesh.positions, {meters: true, bounds: true, target: 34962}),
          NORMAL: attribute(mesh.normals, {target: 34962}),
        },
        material: materials.get(color),
      });
    }
    const mesh = doc.meshes.push({name: part.name, primitives}) - 1;
    doc.scenes[0].nodes.push(doc.nodes.push({name: part.name, mesh, extras: {description: part.description}}) - 1);
  }
  const parcelNode = groups.length;
  const armNode = parcelNode + 1;
  doc.nodes[parcelNode].translation = scale(parcelTrack[0].position, .001);
  const rest = armTransforms(restGrip, 0);
  for (const [index, pose] of rest.entries()) {
    const node = doc.nodes[armNode + index];
    node.translation = scale(pose.offset, .001);
    node.rotation = quaternion(pose.rotation);
  }
  function clip(name) {
    return {name, samplers: [], channels: []};
  }
  function channel(animation, node, path, input, values) {
    const options = path === "rotation" ? {type: "VEC4"} : {meters: path === "translation"};
    const sampler = animation.samplers.push({input, output: attribute(values.flat(), options), interpolation: "LINEAR"}) - 1;
    animation.channels.push({sampler, target: {node, path}});
  }
  const feed = clip("Thả bưu kiện và chuyển đến tay gắp");
  const feedTimes = attribute(parcelTrack.map(frame => frame.time), {type: "SCALAR", bounds: true});
  channel(feed, parcelNode, "translation", feedTimes, parcelTrack.map(frame => frame.position));
  channel(feed, parcelNode, "scale", feedTimes, parcelTrack.map(() => parcelScale(null)));
  doc.animations = [feed];
  const sampleCount = Math.ceil(transferEnd * 30);
  const motionTimes = Array.from({length: sampleCount + 1}, (_, i) => transferEnd * i / sampleCount);
  for (const tray of trays) {
    const animation = clip(tray.letter + " · " + tray.name);
    const poses = motionTimes.map(time => transferPose(tray, time));
    const transferTimes = motionTimes.map(time => arrivalTime + time);
    const feedFrames = parcelTrack.slice(0, -1);
    const parcelTimes = attribute([...feedFrames.map(frame => frame.time), ...transferTimes], {type: "SCALAR", bounds: true});
    channel(animation, parcelNode, "translation", parcelTimes, [
      ...feedFrames.map(frame => onBelt(frame.position, tray)), ...poses.map(pose => pose.position),
    ]);
    channel(animation, parcelNode, "scale", parcelTimes, [...feedFrames, ...poses].map(() => parcelScale(tray)));
    const armTimes = attribute([0, ...transferTimes], {type: "SCALAR", bounds: true});
    const frames = [rest, ...poses.map(pose => armTransforms(pose.grip, pose.closure))];
    for (const [index] of armParts.entries()) {
      channel(animation, armNode + index, "translation", armTimes, frames.map(frame => frame[index].offset));
      channel(animation, armNode + index, "rotation", armTimes, frames.map(frame => quaternion(frame[index].rotation)));
    }
    doc.animations.push(animation);
  }
  doc.buffers.push({byteLength: binaryLength});
  const jsonBytes = Buffer.from(JSON.stringify(doc));
  const json = Buffer.alloc(Math.ceil(jsonBytes.length / 4) * 4, 0x20);
  jsonBytes.copy(json);
  const head = Buffer.alloc(20);
  head.write("glTF");
  head.writeUInt32LE(2, 4);
  head.writeUInt32LE(28 + json.length + binaryLength, 8);
  head.writeUInt32LE(json.length, 12);
  head.write("JSON", 16);
  const binHead = Buffer.alloc(8);
  binHead.writeUInt32LE(binaryLength);
  binHead.write("BIN\0", 4);
  fs.writeFileSync(path.join(__dirname, "tram-phan-loai.glb"), Buffer.concat([head, json, binHead, ...chunks]));
}

function quaternion(matrix) {
  const [a, d, g, b, e, h, c, f, i] = matrix;
  // Chọn thành phần có trị tuyệt đối lớn nhất để tránh chia cho số gần 0.
  const terms = [1 + a - e - i, 1 - a + e - i, 1 - a - e + i, 1 + a + e + i];
  const largest = terms.indexOf(Math.max(...terms));
  const candidates = [
    [terms[0], d + b, g + c, h - f],
    [d + b, terms[1], h + f, c - g],
    [g + c, h + f, terms[2], d - b],
    [h - f, c - g, d - b, terms[3]],
  ];
  return unit(candidates[largest]);
}

function viewer() {
  const canvas = document.querySelector("#view");
  const gl = canvas.getContext("webgl", {alpha: false, antialias: true});
  if (!gl) throw new Error("Trình duyệt chưa bật WebGL. Bạn có thể mở tệp .glb trong Blender.");

  function shader(type, source) {
    const result = gl.createShader(type);
    gl.shaderSource(result, source);
    gl.compileShader(result);
    if (!gl.getShaderParameter(result, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(result));
    return result;
  }
  const program = gl.createProgram();
  const vertex = shader(gl.VERTEX_SHADER, `
    attribute vec3 position, normal, color;
    uniform vec3 right, up, forward, target, modelOffset;
    uniform mat3 modelRotation;
    uniform vec2 extent;
    uniform mediump float floorMode;
    varying mediump vec3 world, tint, n;
    void main() {
      world = modelRotation * position + modelOffset;
      vec3 p = world - target;
      float depth = dot(p, forward);
      float w = 1.0 + depth * 0.00032;
      gl_Position = vec4(dot(p, right) / extent.x, dot(p, up) / extent.y,
        depth / 2100.0, w);
      n = modelRotation * normal;
      tint = color;
      if (floorMode > 0.5) gl_Position.z = 0.9 * w;
    }`);
  const fragment = shader(gl.FRAGMENT_SHADER, `
    precision mediump float;
    uniform float floorMode, dim;
    varying vec3 world, tint, n;
    void main() {
      if (floorMode > 0.5) {
        vec2 p = abs(world.xz - vec2(19.0, 25.0));
        vec2 edge = max(p - vec2(296.0, 249.0), vec2(0.0));
        float shade = 1.0 - 0.42 * exp(-length(edge) / 22.0);
        float fade = exp(-length(world.xz) / 750.0);
        vec2 grid = abs(fract(world.xz / 50.0 + 0.5) - 0.5);
        float line = (1.0 - smoothstep(0.003, 0.023, min(grid.x, grid.y))) * fade;
        gl_FragColor = vec4((vec3(0.125, 0.180, 0.216) + line * 0.031) * shade, 1.0);
      } else {
        vec3 normal = normalize(n);
        float key = max(dot(normal, normalize(vec3(-0.48, 0.88, 0.42))), 0.0);
        float fill = max(dot(normal, normalize(vec3(0.62, 0.38, -0.64))), 0.0);
        float nearBase = mix(0.84, 1.0, smoothstep(16.0, 44.0, world.y));
        vec3 lit = tint * (0.60 + 0.42 * key + 0.19 * fill) * nearBase;
        gl_FragColor = vec4(mix(lit, vec3(0.30, 0.36, 0.38), dim), 1.0);
      }
    }`);
  gl.attachShader(program, vertex);
  gl.attachShader(program, fragment);
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
  gl.useProgram(program);
  const attributes = ["position", "normal", "color"].map(name => gl.getAttribLocation(program, name));
  const uniforms = Object.fromEntries(["right", "up", "forward", "target", "modelRotation", "modelOffset", "extent", "floorMode", "dim"]
    .map(name => [name, gl.getUniformLocation(program, name)]));
  gl.enable(gl.DEPTH_TEST);
  gl.clearColor(.125, .180, .216, 1);

  function upload(meshes) {
    const length = [...meshes.values()].reduce((sum, mesh) => sum + mesh.positions.length, 0);
    const data = new Float32Array(length * 3);
    let offset = 0;
    for (const [color, {positions, normals}] of meshes) {
      const tint = rgb(color);
      for (let i = 0; i < positions.length; i += 3) {
        data.set(positions.slice(i, i + 3), offset);
        data.set(normals.slice(i, i + 3), offset + 3);
        data.set(tint, offset + 6);
        offset += 9;
      }
    }
    const buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
    return {buffer, count: length / 3};
  }
  const floorPart = {meshes: new Map()};
  group = floorPart;
  box("20313b", [0, -3, 0], [5200, 2, 5200]);
  const floor = upload(floorPart.meshes);
  const buffers = groups.map(part => upload(part.meshes));
  const parcelBuffer = upload(parcel.meshes);
  const armBuffers = armParts.map(part => upload(part.meshes));
  const restArm = armTransforms(restGrip, 0);
  const partsList = document.querySelector("#parts");
  const markerList = document.querySelector("#markers");
  const description = document.querySelector("#description");
  const labelToggle = document.querySelector("#label-toggle");
  const viewButtons = [...document.querySelectorAll("[data-view]")];
  const dropButton = document.querySelector("#drop-parcel");
  const resetButton = document.querySelector("#reset-parcel");
  const parcelStatus = document.querySelector("#parcel-status");
  const trayButtons = [...document.querySelectorAll("[data-tray]")];
  const sortMode = document.querySelector("#sort-mode");
  const qrFields = document.querySelector("#qr-fields");
  const qrExample = document.querySelector("#qr-example");
  const qrPayload = document.querySelector("#qr-payload");
  const qrDamaged = document.querySelector("#qr-damaged");
  const qrFeedback = document.querySelector("#qr-feedback");
  const qrImage = document.querySelector("#qr-image");
  const qrImageField = document.querySelector("#qr-image-field");
  const qrInputs = [qrExample, qrPayload, qrDamaged, qrImage];
  const qrHelp = "Dùng mã mẫu hoặc nhập nội dung đã giải mã từ tem QR.";
  const runDemoButton = document.querySelector("#run-demo");
  const clearTraysButton = document.querySelector("#clear-trays");
  const trayAlert = document.querySelector("#tray-alert");
  const countsList = document.querySelector("#tray-counts");
  const inventory = trays.map(tray => {
    const row = document.createElement("li");
    const count = document.createElement("strong");
    row.append(tray.letter + " · " + tray.name, count);
    countsList.append(row);
    return {tray, row, count, parcels: 0};
  });
  const inventoryByTray = new Map(inventory.map(bin => [bin.tray, bin]));
  const errorBin = inventory[0];
  const presets = {iso: [.36, .89], top: [0, Math.PI / 2 - .001], front: [0, .17]};
  let [yaw, pitch] = presets.iso;
  let zoom = 1, selected = -1, labels = false, frame = 0;
  let startedAt = null, elapsed = 0;
  let destination = null, activeTray = null, transferStartedAt = null, transferElapsed = 0;
  let qrParcel = null, readingImage = false;
  let demoRunning = false, demoIndex = 0, nextDemoAt = null, cycleRate = 1;
  let activeSlot = 0, deposited = false, blockedBin = null;
  const partButtons = [], markers = [];
  for (const [index, part] of groups.entries()) {
    const button = document.createElement("button");
    button.type = "button";
    button.setAttribute("aria-pressed", "false");
    const dotElement = document.createElement("span");
    dotElement.className = "dot";
    dotElement.style.setProperty("--dot", "#" + part.color);
    button.append(dotElement, part.name);
    partsList.append(button);
    partButtons.push(button);
    const marker = document.createElement("span");
    marker.className = "marker";
    marker.textContent = part.name;
    markerList.append(marker);
    markers.push(marker);
    button.addEventListener("click", () => highlight(selected === index ? -1 : index));
  }

  function highlight(index) {
    selected = index;
    for (const [i, button] of partButtons.entries()) button.setAttribute("aria-pressed", i === index);
    description.textContent = index < 0 ? "Chọn một mục để xác định vị trí trên mô hình." : groups[index].description;
    schedule();
  }

  function drawBuffer({buffer, count}, isFloor, dim) {
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    for (const [i, attribute] of attributes.entries()) {
      gl.enableVertexAttribArray(attribute);
      gl.vertexAttribPointer(attribute, 3, gl.FLOAT, false, 36, i * 12);
    }
    gl.uniform1f(uniforms.floorMode, isFloor ? 1 : 0);
    gl.uniform1f(uniforms.dim, dim);
    gl.drawArrays(gl.TRIANGLES, 0, count);
  }
  function showParcelStatus(text) {
    if (parcelStatus.textContent !== text) parcelStatus.textContent = text;
  }

  function chooseTray(tray) {
    destination = tray;
    for (const button of trayButtons) button.setAttribute("aria-pressed", button.dataset.tray === tray?.letter);
  }

  function syncSortControls() {
    const auto = sortMode.value === "qr";
    const sorting = transferStartedAt !== null;
    const moving = startedAt !== null || sorting;
    const busy = moving || readingImage || demoRunning;
    qrFields.hidden = !auto;
    sortMode.disabled = busy;
    dropButton.disabled = busy;
    for (const input of qrInputs) input.disabled = busy;
    for (const button of trayButtons) button.disabled = auto || sorting || demoRunning;
    runDemoButton.textContent = demoRunning ? "Dừng sau kiện này" : "Chạy liên tục";
    runDemoButton.disabled = readingImage || (!demoRunning && (moving || errorBin.parcels >= trayCapacity || blockedBin !== null));
    clearTraysButton.disabled = busy || !inventory.some(bin => bin.parcels);
  }

  function updateCounts() {
    for (const bin of inventory) {
      bin.count.textContent = bin.parcels + "/" + trayCapacity;
      bin.row.dataset.full = bin.parcels >= trayCapacity;
    }
  }

  function stopDemo() {
    demoRunning = false;
    nextDemoAt = null;
  }

  function warnFull(bin) {
    blockedBin = bin;
    stopDemo();
    trayAlert.textContent = "Cảnh báo: Khay " + bin.tray.letter + " · " + bin.tray.name
      + " đã đầy (" + trayCapacity + "/" + trayCapacity + "). Lấy hàng khỏi khay để chạy tiếp.";
    trayAlert.hidden = false;
  }

  function launchParcel(timestamp, input, rate = 1) {
    highlight(-1);
    startedAt = timestamp;
    elapsed = 0;
    activeTray = null;
    transferElapsed = 0;
    deposited = false;
    qrParcel = input;
    cycleRate = rate;
    if (qrParcel) {
      chooseTray(null);
      qrFeedback.textContent = "Chờ bưu kiện tới camera 2.";
    }
    resetButton.disabled = false;
    dropButton.textContent = "Thả bưu kiện";
    showParcelStatus("Bưu kiện đang rơi từ giỏ nạp.");
    syncSortControls();
    schedule();
  }

  function nextDemoParcel() {
    const example = demoExamples[demoIndex % demoExamples.length];
    const [raw, damaged] = qrExamples[example];
    demoIndex++;
    qrExample.value = example;
    qrPayload.value = raw;
    qrDamaged.checked = damaged;
    return {raw, damaged};
  }

  function selectQrDestination() {
    const {tray, reason} = classifyQr(qrParcel);
    chooseTray(tray);
    qrFeedback.textContent = reason + " → khay " + tray.letter + " · " + tray.name + ".";
  }

  function startTransfer(timestamp) {
    const bin = inventoryByTray.get(destination);
    if (bin.parcels >= trayCapacity) {
      warnFull(bin);
      showParcelStatus("Bưu kiện đang chờ tại tay gắp.");
      syncSortControls();
      return;
    }
    activeTray = destination;
    activeSlot = bin.parcels;
    deposited = false;
    transferStartedAt = timestamp;
    syncSortControls();
    schedule();
  }

  function render(timestamp) {
    frame = 0;
    if (nextDemoAt !== null && timestamp >= nextDemoAt) {
      nextDemoAt = null;
      launchParcel(timestamp, nextDemoParcel(), 3);
    }
    if (startedAt !== null) {
      elapsed = Math.min(arrivalTime, Math.max(0, (timestamp - startedAt) * cycleRate / 1000));
      if (elapsed >= arrivalTime) {
        startedAt = null;
        if (qrParcel) selectQrDestination();
        if (destination) {
          startTransfer(timestamp);
        } else {
          syncSortControls();
          dropButton.textContent = "Thả lại";
          showParcelStatus("Bưu kiện đã tới tay gắp. Chọn F, B, T hoặc N để phân loại.");
        }
      } else if (qrParcel && elapsed >= arrivalTime - .65) {
        showParcelStatus("Camera 2 đang đọc mã QR trong mô phỏng.");
      } else if (elapsed >= pauseUntil) {
        showParcelStatus("Băng tải đang đưa bưu kiện tới tay gắp.");
      } else if (elapsed >= dropTime) {
        showParcelStatus("Bưu kiện đã chạm băng tải.");
      }
    }
    if (transferStartedAt !== null) {
      transferElapsed = Math.min(transferEnd, Math.max(0, (timestamp - transferStartedAt) * cycleRate / 1000));
      const trayLabel = activeTray.letter + " · " + activeTray.name;
      if (transferElapsed >= settleAt && !deposited) {
        deposited = true;
        const bin = inventoryByTray.get(activeTray);
        bin.parcels++;
        updateCounts();
        if (bin === errorBin && bin.parcels >= trayCapacity) {
          warnFull(bin);
          syncSortControls();
        }
      }
      if (transferElapsed >= transferEnd) {
        transferStartedAt = null;
        if (demoRunning) nextDemoAt = timestamp + 250;
        syncSortControls();
        dropButton.textContent = "Thả lại";
        showParcelStatus("Đã phân loại bưu kiện vào khay " + trayLabel + ".");
      } else if (transferElapsed >= releaseAt) {
        showParcelStatus("Đã thả bưu kiện vào khay " + trayLabel + ". Tay gắp đang quay về.");
      } else if (transferElapsed >= 1.2) {
        showParcelStatus("Tay gắp đang đưa bưu kiện tới khay " + trayLabel + ".");
      } else {
        showParcelStatus("Tay gắp đang lấy bưu kiện từ băng tải.");
      }
    }
    const width = canvas.clientWidth, height = canvas.clientHeight;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const pixelWidth = Math.round(width * dpr), pixelHeight = Math.round(height * dpr);
    if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
      canvas.width = pixelWidth;
      canvas.height = pixelHeight;
    }
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    const eye = [Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch), Math.cos(yaw) * Math.cos(pitch)];
    const right = [Math.cos(yaw), 0, -Math.sin(yaw)];
    const up = cross(eye, right), forward = scale(eye, -1);
    const target = [0, 87, 0];
    const halfHeight = Math.max(370, 405 * height / width) / zoom;
    const extent = [halfHeight * width / height, halfHeight];
    for (const [name, value] of Object.entries({right, up, forward, target})) gl.uniform3fv(uniforms[name], value);
    gl.uniform2fv(uniforms.extent, extent);
    gl.uniformMatrix3fv(uniforms.modelRotation, false, axes.flat());
    gl.uniform3f(uniforms.modelOffset, 0, 0, 0);
    drawBuffer(floor, true, 0);
    buffers.forEach((buffer, index) => drawBuffer(buffer, false, selected < 0 || selected === index ? 0 : .32));
    const transfer = activeTray ? transferPose(activeTray, transferElapsed, activeSlot) : null;
    function sizeParcel(tray) {
      const [, sy] = parcelScale(tray);
      gl.uniformMatrix3fv(uniforms.modelRotation, false, [1,0,0, 0,sy,0, 0,0,1]);
    }
    for (const {tray, parcels} of inventory) {
      sizeParcel(tray);
      for (let slot = 0; slot < parcels; slot++) {
        gl.uniform3fv(uniforms.modelOffset, storedPosition(tray, slot));
        drawBuffer(parcelBuffer, false, 0);
      }
    }
    if (!deposited) {
      const sample = activeTray ?? destination ?? (qrParcel && classifyQr(qrParcel).tray);
      sizeParcel(sample);
      gl.uniform3fv(uniforms.modelOffset, transfer ? transfer.position : onBelt(parcelPosition(elapsed), sample));
      drawBuffer(parcelBuffer, false, 0);
    }
    const arm = transfer ? armTransforms(transfer.grip, transfer.closure) : restArm;
    for (const [index, pose] of arm.entries()) {
      gl.uniformMatrix3fv(uniforms.modelRotation, false, pose.rotation);
      gl.uniform3fv(uniforms.modelOffset, pose.offset);
      drawBuffer(armBuffers[index], false, selected < 0 || selected === 3 ? 0 : .32);
    }
    const placed = [];
    const labelOrder = groups.map((_, i) => i);
    if (selected >= 0) labelOrder.unshift(...labelOrder.splice(selected, 1));
    for (const i of labelOrder) {
      const marker = markers[i];
      if (!labels && selected !== i) {
        marker.hidden = true;
        continue;
      }
      const p = sub(groups[i].anchor, target);
      const w = 1 + dot(p, forward) * .00032;
      const x = (1 + dot(p, right) / (extent[0] * w)) * width / 2;
      const y = (1 - dot(p, up) / (extent[1] * w)) * height / 2;
      marker.hidden = false;
      marker.style.left = x + "px";
      marker.style.top = y + "px";
      const radius = marker.offsetWidth / 2 + 3;
      const overlaps = placed.some(box => Math.abs(box.x - x) < box.radius + radius && Math.abs(box.y - y) < 27);
      marker.hidden = x < radius || x > width - radius || y < 77 || y > height - 22 || overlaps;
      if (!marker.hidden) placed.push({x, y, radius});
    }
    if (startedAt !== null || transferStartedAt !== null || nextDemoAt !== null) schedule();
  }

  function schedule() {
    if (!frame) frame = requestAnimationFrame(render);
  }
  function markView(name) {
    for (const button of viewButtons) button.setAttribute("aria-pressed", button.dataset.view === name);
  }
  function rotate(dx, dy) {
    yaw -= dx * .009;
    pitch = Math.max(.075, Math.min(Math.PI / 2 - .001, pitch + dy * .008));
    markView("");
    schedule();
  }
  function zoomBy(factor) {
    zoom = Math.max(.63, Math.min(2.7, zoom * factor));
    schedule();
  }
  for (const button of viewButtons) {
    button.addEventListener("click", () => {
      [yaw, pitch] = presets[button.dataset.view];
      zoom = 1;
      markView(button.dataset.view);
      schedule();
    });
  }
  labelToggle.addEventListener("click", () => {
    labels = !labels;
    labelToggle.setAttribute("aria-pressed", labels);
    labelToggle.textContent = labels ? "Ẩn nhãn" : "Hiện nhãn";
    schedule();
  });
  document.querySelector("#zoom-in").addEventListener("click", () => zoomBy(1.2));
  document.querySelector("#zoom-out").addEventListener("click", () => zoomBy(1 / 1.2));
  sortMode.addEventListener("change", () => {
    chooseTray(null);
    qrFeedback.textContent = qrHelp;
    syncSortControls();
    if (sortMode.value === "qr") {
      showParcelStatus("Chọn mã QR mẫu hoặc nhập nội dung QR, rồi bấm Thả bưu kiện.");
    } else if (elapsed === arrivalTime && !activeTray) {
      showParcelStatus("Bưu kiện đã tới tay gắp. Chọn F, B, T hoặc N để phân loại.");
    }
  });
  qrExample.addEventListener("change", () => {
    const example = qrExamples[qrExample.value];
    if (example) {
      [qrPayload.value, qrDamaged.checked] = example;
    } else {
      qrPayload.focus();
    }
    qrFeedback.textContent = qrHelp;
  });
  qrPayload.addEventListener("input", () => {
    qrExample.value = "custom";
    qrFeedback.textContent = qrHelp;
  });
  qrDamaged.addEventListener("change", () => {
    qrExample.value = "custom";
    qrFeedback.textContent = qrHelp;
  });
  if (typeof BarcodeDetector === "function") {
    BarcodeDetector.getSupportedFormats().then(formats => {
      if (!formats.includes("qr_code")) return;
      const detector = new BarcodeDetector({formats: ["qr_code"]});
      qrImageField.hidden = false;
      qrImage.addEventListener("change", async () => {
        const file = qrImage.files[0];
        if (!file) return;
        readingImage = true;
        syncSortControls();
        qrFeedback.textContent = "Đang đọc ảnh mã QR.";
        let bitmap;
        try {
          bitmap = await createImageBitmap(file);
          const codes = await detector.detect(bitmap);
          const payloads = [...new Set(codes.map(code => code.rawValue.trim()).filter(Boolean))];
          const valid = payloads.length === 1 && payloads[0].length <= qrPayload.maxLength;
          qrPayload.value = valid ? payloads[0] : "";
          qrFeedback.textContent = valid ? "Đã đọc được mã QR từ ảnh."
            : payloads.length > 1 ? "Ảnh có nhiều mã QR khác nhau. Hãy chọn ảnh chỉ có một mã."
              : payloads.length === 1 ? "Nội dung ảnh QR quá dài. Bưu kiện sẽ vào khay F."
                : "Không đọc được mã QR từ ảnh. Bưu kiện sẽ vào khay F.";
        } catch {
          qrPayload.value = "";
          qrFeedback.textContent = "Không đọc được ảnh. Bạn có thể dùng mã mẫu hoặc nhập nội dung QR.";
        } finally {
          bitmap?.close();
          qrExample.value = "custom";
          qrImage.value = "";
          readingImage = false;
          syncSortControls();
        }
      });
    }).catch(() => { qrImageField.hidden = true; });
  }
  for (const button of trayButtons) {
    button.addEventListener("click", () => {
      const tray = trayByLetter.get(button.dataset.tray);
      chooseTray(tray);
      schedule();
      if (elapsed >= arrivalTime && !activeTray) {
        startTransfer(performance.now());
      } else if (startedAt === null) {
        showParcelStatus("Đã chọn khay " + tray.letter + " · " + tray.name + ". Bấm Thả bưu kiện để chạy.");
      }
    });
  }
  updateCounts();
  syncSortControls();
  dropButton.addEventListener("click", () => {
    const input = sortMode.value === "qr" ? {raw: qrPayload.value, damaged: qrDamaged.checked} : null;
    launchParcel(performance.now(), input);
  });
  runDemoButton.addEventListener("click", () => {
    if (demoRunning) {
      stopDemo();
      syncSortControls();
      if (startedAt === null && transferStartedAt === null) showParcelStatus("Đã dừng cấp bưu kiện.");
      return;
    }
    demoRunning = true;
    sortMode.value = "qr";
    const timestamp = performance.now();
    if (elapsed === arrivalTime && !activeTray) {
      qrParcel ??= nextDemoParcel();
      cycleRate = 3;
      selectQrDestination();
      startTransfer(timestamp);
    } else {
      launchParcel(timestamp, nextDemoParcel(), 3);
    }
  });
  clearTraysButton.addEventListener("click", () => {
    for (const bin of inventory) bin.parcels = 0;
    blockedBin = null;
    trayAlert.hidden = true;
    updateCounts();
    syncSortControls();
    showParcelStatus("Đã lấy hàng khỏi các khay.");
    schedule();
  });
  resetButton.addEventListener("click", () => {
    stopDemo();
    demoIndex = 0;
    startedAt = null;
    elapsed = 0;
    transferStartedAt = null;
    transferElapsed = 0;
    activeTray = null;
    deposited = false;
    qrParcel = null;
    chooseTray(null);
    qrFeedback.textContent = qrHelp;
    syncSortControls();
    resetButton.disabled = true;
    dropButton.textContent = "Thả bưu kiện";
    showParcelStatus("Bưu kiện đang ở giỏ nạp.");
    schedule();
  });
  canvas.addEventListener("wheel", event => {
    event.preventDefault();
    const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 150 : 1);
    zoomBy(Math.exp(Math.max(-.5, Math.min(.5, -delta * .0013))));
  }, {passive: false});
  const pointers = new Map();
  const distance = () => {
    const [a, b] = pointers.values();
    return Math.hypot(a[0] - b[0], a[1] - b[1]);
  };
  canvas.addEventListener("pointerdown", event => {
    if (event.button !== 0 || pointers.size >= 2) return;
    canvas.setPointerCapture(event.pointerId);
    pointers.set(event.pointerId, [event.clientX, event.clientY]);
  });
  canvas.addEventListener("pointermove", event => {
    const previous = pointers.get(event.pointerId);
    if (!previous) return;
    const before = pointers.size === 2 ? distance() : 0;
    pointers.set(event.pointerId, [event.clientX, event.clientY]);
    if (before > 1) zoomBy(Math.max(1, distance()) / before);
    else if (pointers.size === 1) rotate(event.clientX - previous[0], event.clientY - previous[1]);
  });
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
    canvas.addEventListener(name, event => pointers.delete(event.pointerId));
  }
  canvas.addEventListener("keydown", event => {
    const actions = {
      ArrowLeft: () => rotate(-18, 0), ArrowRight: () => rotate(18, 0),
      ArrowUp: () => rotate(0, 18), ArrowDown: () => rotate(0, -18),
      "+": () => zoomBy(1.2), "=": () => zoomBy(1.2), "-": () => zoomBy(1 / 1.2),
      Escape: () => highlight(-1),
    };
    if (Object.hasOwn(actions, event.key)) {
      event.preventDefault();
      actions[event.key]();
    }
  });
  new ResizeObserver(schedule).observe(canvas);
  schedule();
}

if (typeof document === "undefined") {
  exportGlb();
} else {
  try {
    viewer();
  } catch (error) {
    const message = document.querySelector("#error");
    message.textContent = error.message;
    message.hidden = false;
    document.querySelector(".hint").hidden = true;
    console.error(error);
  }
}
