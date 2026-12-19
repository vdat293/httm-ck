"""Chạy thử phần cứng có hướng dẫn: từng servo, băng tải kèm encoder, cảm biến.

Chạy khi đứng cạnh máy:  python firmware/bringup_test.py COM6
Chỉ đọc trạng thái:      python firmware/bringup_test.py COM6 --check
Chạy một mạch:           python firmware/bringup_test.py COM6 --auto
Thử lại servo 4 và băng: python firmware/bringup_test.py COM6 --retest
Chỉ thử băng và tốc độ:   python firmware/bringup_test.py COM6 --belt
Thử hai cảm biến:  python firmware/bringup_test.py COM6 --sensors
Về HOME từng khớp:          python firmware/bringup_test.py COM6 --home
Mặc định mỗi chuyển động đều chờ xác nhận. Với --auto, script báo trước 3 giây rồi tự chạy;
chỉ dùng khi có người đứng cạnh công tắc nguồn servo, và người đó phải tự xác nhận khớp nào đã chạy. Kết quả lưu ở output/bringup_<thời gian>.log.
"""
import argparse
import sys
import time
from pathlib import Path

import serial

HOME = [77, 77, 100, 78, 90, 90]  # phải khớp với HOME_ANGLES trong firmware
NAMES = ["Đế", "Vai", "Khuỷu", "Cổ tay", "Xoay kẹp", "Kẹp"]
ORDER = [5, 4, 3, 2, 1, 0]
CHANNELS = [0, 1, 2, 3, 7, 5]  # servo 4 đang cắm ở kênh 7 thay vì kênh 4
JOG_DEG = [10, 10, 10, 10, 30, 10]  # khớp xoay kẹp cần góc lớn hơn mới dễ thấy
MIN_BELT_RPM = 5.0  # băng chạy thật phải vượt mức này; bằng ngưỡng báo kẹt của firmware
BELT_DUTY = 60  # trên thang 255
BELT_SECONDS = 3
PID_SPEEDS = [30, 70]  # phần trăm; firmware đặt mục tiêu = 0,85 RPM cho mỗi phần trăm
PID_GAINS = [(0.15, 0.4), (0.3, 0.6), (0.5, 0.8)]  # bộ đầu là mặc định của firmware


class Abort(Exception):
    pass


class Rig:
    def __init__(self, port, log, auto=False):
        self.log_file = log
        self.auto = auto
        self.ser = serial.Serial()
        self.ser.port, self.ser.baudrate, self.ser.timeout = port, 115200, 0.1
        self.ser.dtr = self.ser.rts = False  # không reset ESP32 khi mở cổng
        self.ser.open()

    def say(self, text):
        print(text, flush=True)
        self.log_file.write(text + "\n")
        self.log_file.flush()

    def run(self, action):
        """Xin phép TRƯỚC khi chạy. True: Enter. False: b (bỏ qua)."""
        if self.auto:
            self.say(f"{action} (tự chạy sau 3 giây)")
            time.sleep(3)
            return True
        while True:
            answer = input(f"{action}\n    >>> Nhấn ENTER để CHẠY  (b = bỏ qua, q = dừng hẳn): ").strip().lower()
            self.log_file.write(f"{action} -> {answer or 'CHẠY'}\n")
            if answer == "q":
                raise Abort("Người dùng dừng.")
            if answer in ("", "b"):
                return answer == ""

    def saw(self, question, choices):
        """Hỏi SAU khi chạy xem người dùng thấy gì. Bắt buộc chọn, không có mặc định."""
        if self.auto:
            return None
        text = ", ".join(f"{key} = {label}" for key, label in choices.items())
        while True:
            answer = input(f"    {question}\n    Gõ {text}, q = dừng hẳn: ").strip().lower()
            self.log_file.write(f"{question} -> {answer}\n")
            if answer == "q":
                raise Abort("Người dùng dừng.")
            if answer in choices:
                return answer

    def send(self, command):
        self.log_file.write(f">> {command}\n")
        self.ser.write((command + "\n").encode())

    def wait(self, prefix, timeout=4.0, stall_ok=False):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            line = self.ser.readline().decode("utf8", "replace").strip()
            if not line:
                continue
            self.log_file.write(f"<< {line}\n")
            if line.startswith(prefix):
                return line
            if line == "ERROR:BELT_STALL" and stall_ok:
                continue  # băng vẫn dừng đúng giờ; kết luận ở cuối bước
            if line.startswith("ERROR:") and line != "ERROR:LINK_LOST":
                raise Abort(f"ESP32 báo {line}")
            if line == "READY":
                raise Abort("ESP32 vừa khởi động lại. Kiểm tra nguồn (sụt áp khi servo chạy).")
        raise Abort(f"ESP32 không trả lời {prefix} sau {timeout:.0f} giây.")

    def drain(self):
        """Ghi lại các dòng đến giữa hai lệnh; báo nếu ESP32 vừa khởi động lại."""
        while self.ser.in_waiting:
            line = self.ser.readline().decode("utf8", "replace").strip()
            if line:
                self.log_file.write(f"<< {line}\n")
            if line == "READY":
                raise Abort("ESP32 vừa khởi động lại. Nguồn bị sụt khi servo chạy. NGẮT NGUỒN SERVO.")

    def query(self, command, prefix, timeout=4.0, stall_ok=False):
        self.drain()
        self.send(command)
        return self.wait(prefix, timeout, stall_ok)

    def servo(self, joint, angle):
        self.query(f"SERVO:{joint}:{angle}", "POS_CURRENT:", 6)


def fields(line):
    return dict(part.split("=", 1) for part in line.split(":", 1)[1].split(",") if "=" in part)


def encoder_edges(rig):
    """Số cạnh của dây A, dây B và tổng đếm, hoặc None nếu firmware chưa có lệnh ENC:RAW."""
    try:
        data = fields(rig.query("ENC:RAW", "ENC_RAW:"))
    except Abort as error:
        if "UNKNOWN_CMD" in str(error):
            return None
        raise
    return [int(data.get(key, 0)) for key in ("a_edges", "b_edges", "count", "b_high", "b_low")]


def connect(rig):
    """Chờ ESP32 khởi động xong. Nếu vẫn im lặng, reset ESP32 một lần để đọc chế độ khởi động."""
    for _ in range(6):
        rig.ser.reset_input_buffer()
        rig.send("PING")
        try:
            rig.wait("PONG", 1.5)
            return
        except Abort:
            pass  # đang khởi động: có thể chưa trả lời hoặc vừa gửi READY
    rig.ser.reset_input_buffer()
    rig.ser.rts = True
    time.sleep(0.2)
    rig.ser.rts = False
    boot, end = "", time.monotonic() + 2.5
    while time.monotonic() < end:
        boot += rig.ser.readline().decode("utf8", "replace")
    rig.log_file.write(boot)
    if "DOWNLOAD" in boot:
        raise Abort("ESP32 kẹt ở chế độ chờ nạp vì chân GPIO0 (nút BOOT) đang bị kéo xuống GND. "
                    "Giữ nguồn servo TẮT, kiểm tra nút BOOT và dây ở chân 0, rồi chạy lại.")
    if not boot.strip():
        raise Abort("ESP32 im lặng cả khi khởi động lại. Kiểm tra cáp USB và đúng cổng COM.")
    raise Abort("ESP32 khởi động được nhưng không trả lời. Gửi file log.")


def check(rig):
    connect(rig)
    home = rig.query("GETHOME", "HOME:")
    if home != "HOME:" + ",".join(map(str, HOME)):
        raise Abort(f"HOME trong mạch ({home}) khác với script ({HOME}).")
    diag = rig.query("ARM:DIAG", "ARM:DIAG:")
    if "clock_matches=1" not in diag:
        raise Abort(f"PCA9685 chưa sẵn sàng: {diag}")
    rig.say(f"Mạch OK. {home}. Servo đang có xung: {fields(diag.removeprefix('ARM:')).get('outputs')}")
    channels = rig.query("GETMAP", "MAP:")
    expected = "MAP:" + ",".join(map(str, CHANNELS))
    rig.say(f"Kênh servo: {channels}" + (" (đúng)" if channels == expected else f" KHÁC với {expected}"))
    rig.say("Cảm biến: " + rig.query("SENSOR:STATUS", "SENSOR_LEVEL:"))
    rig.say("Băng tải: " + rig.query("BELT:STATUS", "BELT_STATUS:"))


HOLD_UPRIGHT = ("Đỡ cả cánh tay THẲNG ĐỨNG như ảnh HOME, vai, khuỷu và cổ tay gần thẳng hàng, "
                "để mỗi khớp chỉ đi một đoạn ngắn.")


def test_servos(rig):
    rig.say(f"\n[1] SERVO. Dọn trống xung quanh. {HOLD_UPRIGHT}")
    rig.say("    Giữ như vậy rồi mới BẬT nguồn servo 5-6 V.")
    rig.say("    Đứng cạnh công tắc nguồn: lần đầu mỗi khớp đi thẳng tới HOME ở tốc độ tối đa.")
    results, still = {}, 0
    for joint in ORDER:
        name, home = NAMES[joint], HOME[joint]
        if not rig.run(f"\n  Servo {joint} ({name}) sẽ tới {home}°, nhích {JOG_DEG[joint]}° rồi quay lại."):
            results[name] = "bỏ qua"
            continue
        rig.servo(joint, home)
        time.sleep(1.5)
        rig.servo(joint, home + JOG_DEG[joint])
        time.sleep(0.7)
        rig.servo(joint, home)
        answer = rig.saw(f"Bạn thấy {name} thế nào?",
                         {"1": "chạy đúng", "2": "không nhúc nhích", "3": "khớp KHÁC chạy", "4": "rung hoặc kẹt"})
        results[name] = {None: "đã gửi lệnh, cần người xác nhận", "1": "ĐẠT", "2": "LỖI: không nhúc nhích",
                         "3": "LỖI: khớp khác chạy", "4": "LỖI: rung hoặc kẹt"}[answer]
        if answer in ("3", "4"):
            raise Abort(f"{name}: {results[name]}. NGẮT NGUỒN SERVO.", results)
        still = still + 1 if answer == "2" else 0
        if still == 2:
            diag = rig.query("ARM:DIAG", "ARM:DIAG:")
            raise Abort("Hai servo liền không chạy dù mạch đã phát xung. Đo điện áp V+ và GND trên PCA9685 "
                        f"(cần 5-6 V), kiểm tra chiều cắm giắc servo. {diag}", results)
    return results


def test_rotate(rig):
    """Chỉ thử servo 4 theo bảng kênh đang có trong firmware."""
    home = HOME[4]
    if not rig.run(f"\n[1] XOAY KẸP (kênh 4) sẽ tới {home}°, nhích {JOG_DEG[4]}° rồi quay lại."):
        return {"Xoay kẹp": "bỏ qua"}
    rig.servo(4, home)
    rig.servo(4, home + JOG_DEG[4])
    time.sleep(0.7)
    rig.servo(4, home)
    if rig.saw("Đầu kẹp có xoay không?", {"1": "có xoay", "2": "không nhúc nhích"}) == "1":
        return {"Xoay kẹp": "ĐẠT"}
    return {"Xoay kẹp": "LỖI: không nhúc nhích"}


def release(rig):
    rig.query("ARM:RELEASE", "ARM:RELEASED")
    if fields(rig.query("ARM:DIAG", "ARM:DIAG:").removeprefix("ARM:"))["outputs"] != "000000":
        raise Abort("Mạch servo chưa nhả hết xung. Giữ nguồn servo TẮT.")


def jog(rig, joint):
    """Tới HOME rồi nhích hai lần: khớp có thể đã ở sẵn HOME nên phải nhích mới thấy nó có chạy hay không."""
    rig.servo(joint, HOME[joint])
    time.sleep(1.5)
    for angle in (HOME[joint] + JOG_DEG[joint], HOME[joint]) * 2:
        rig.servo(joint, angle)
        time.sleep(0.7)
    rig.query("PING", "PONG")


def test_belt(rig):
    rig.say("\n[2] BĂNG TẢI VÀ ENCODER. Lấy hết vật trên băng, BẬT nguồn động cơ.")
    if not rig.run(f"  Băng tải sẽ chạy chậm {BELT_SECONDS} giây rồi tự dừng."):
        return {"Băng tải": "bỏ qua", "Encoder": "bỏ qua"}
    top, raw = 0.0, encoder_edges(rig)
    try:
        rig.query("LINK:PING", "LINK:PONG")  # ESP32 tự dừng băng nếu mất liên lạc
        rig.query("BELT:DIR:FWD", "LOG:BELT_DIR")
        rig.query(f"BELT:DUTY:{BELT_DUTY}", "BELT_STATUS:")
        rig.query("BELT:START", "BELT_STATUS:")
        end = time.monotonic() + BELT_SECONDS
        while time.monotonic() < end:
            rig.query("LINK:PING", "LINK:PONG", stall_ok=True)
            top = max(top, float(fields(rig.query("BELT:STATUS", "BELT_STATUS:", stall_ok=True))["rpm"]))
            time.sleep(0.1)
    finally:
        rig.send("BELT:STOP")
    time.sleep(0.5)
    after = encoder_edges(rig)
    edges = [b - a for a, b in zip(raw, after)] if raw and after else None
    if edges:
        rig.say(f"    Encoder: dây A {edges[0]} cạnh, dây B {edges[1]} cạnh, tổng đếm {edges[2]}, pha {edges[3]}/{edges[4]}, cao nhất {top:.1f} RPM")
    answer = rig.saw("Bạn thấy băng tải thế nào?", {"1": "chạy đúng chiều", "2": "chạy ngược chiều", "3": "không chạy"})
    belt = {None: "đã gửi lệnh, cần người xác nhận", "1": "ĐẠT", "2": "LỖI: ngược chiều", "3": "LỖI: không chạy"}[answer]
    if top >= MIN_BELT_RPM:
        encoder = f"ĐẠT: cao nhất {top:.1f} RPM"
    elif answer == "3":
        encoder = "chưa thử được vì băng tải không chạy"
    else:
        encoder = f"LỖI: chỉ {top:.1f} RPM"
        if edges:
            low, high = sorted(edges[:2])
            if high < 20:
                encoder += ", cả hai dây gần như không có xung: kiểm tra nguồn 3V3/GND của encoder"
            elif low < high / 4:
                encoder += f", dây {'A (vàng, GPIO5)' if edges[0] < edges[1] else 'B (trắng, GPIO6)'} mất xung"
            elif min(edges[3:]) > 0.2 * sum(edges[3:]):
                encoder += ", A và B có xung nhưng không lệch pha đúng: kiểm tra nhiễu, GND và dây encoder"
            elif abs(edges[2]) < (low + high) / 2:
                encoder += ", hai dây tốt nhưng firmware cộng xung sai"
    return {"Băng tải": belt, "Encoder": encoder}


def test_sensor(rig):
    rig.say("\n[3] CẢM BIẾN. Để TRỐNG trước cảm biến lúc bắt đầu, rồi đặt vật sáng màu cách 1-3 cm và lấy ra, lặp lại.")
    if not rig.run("  Script sẽ đọc cảm biến trong 20 giây và in ra mỗi lần tín hiệu đổi."):
        return "bỏ qua"
    if fields(rig.query("SENSOR:STATUS", "SENSOR_LEVEL:"))["level"] == "LOW":
        if rig.saw("Cảm biến đang báo CÓ vật. Phía trước có vật không?", {"1": "có vật", "2": "đang trống"}) == "2":
            return "LỖI: báo có vật khi trống. Vặn biến trở giảm độ nhạy tới khi đèn báo đổi"
    last, changes, end = None, 0, time.monotonic() + 20
    while time.monotonic() < end and changes < 4:
        level = fields(rig.query("SENSOR:STATUS", "SENSOR_LEVEL:"))["level"]
        if level != last:
            changes += last is not None
            rig.say(f"    {level}: {'CÓ vật' if level == 'LOW' else 'trống'}")
            last = level
        time.sleep(0.05)
    return f"ĐẠT: đổi {changes} lần" if changes else f"LỖI: luôn {last}. Vặn biến trở trên module cho đèn báo đổi khi có vật"


def sensor_levels(rig):
    data = fields(rig.query("SENSOR:STATUS", "SENSOR_LEVEL:"))
    if "gpio2" not in data:
        raise Abort("Firmware trong mạch chưa đọc cảm biến thứ hai. Nạp lại rồi chạy tiếp.")
    return {data["gpio"]: data["level"], data["gpio2"]: data["level2"]}


def find_sensors(rig):
    """Che từng cảm biến để biết nó nằm ở chân nào. Không có chuyển động."""
    rig.say("\n[1] HAI CẢM BIẾN. Không có gì chuyển động. Để TRỐNG trước cả hai cảm biến.")
    results, found = {}, {}
    for place in ("A (cạnh hộp nguồn và ống nhựa trắng)", "B (cạnh cột gỗ gắn camera)"):
        label = f"Cảm biến {place}"
        if not rig.run(f"\n  Sau khi nhấn ENTER, CHỈ đưa vật vào trước cảm biến {place} "
                       "rồi lấy ra, lặp lại trong 15 giây. Nhìn đèn nhỏ trên cảm biến đó."):
            results[label] = "bỏ qua"
            continue
        start = last = sensor_levels(rig)
        rig.say("    Lúc bắt đầu: " + ", ".join(f"GPIO{pin}={level}" for pin, level in start.items()))
        changes, end = dict.fromkeys(start, 0), time.monotonic() + 15
        while time.monotonic() < end and max(changes.values()) < 4:
            now = sensor_levels(rig)
            for pin in now:
                if now[pin] != last[pin]:
                    changes[pin] += 1
                    rig.say(f"    GPIO{pin}: {'CÓ vật' if now[pin] == 'LOW' else 'trống'}")
            last = now
            time.sleep(0.05)
        pins = [pin for pin, count in changes.items() if count]
        if len(pins) == 1:
            found[place] = pins[0]
            results[label] = f"GPIO{pins[0]}, đổi {changes[pins[0]]} lần"
        elif pins:
            results[label] = "LỖI: cả hai chân cùng đổi. Che từng cảm biến một rồi thử lại"
        else:
            results[label] = ("LỖI: không chân nào đổi. Xem đèn trên cảm biến: đèn không đổi thì chỉnh khoảng cách "
                              "hoặc kiểm tra nguồn cảm biến, đèn đổi thì kiểm tra dây tín hiệu")
    if len(found) == 2 and len(set(found.values())) == 1:
        results["Đối chiếu"] = "LỖI: hai vị trí cùng báo một chân. Thử lại từng cảm biến"
    return results


def test_home(rig):
    """Cấp xung lần lượt từng khớp để sáu servo không cùng kéo dòng một lúc."""
    rig.say("\nKIỂM TRA GIẮC khi nguồn servo TẮT. Servo 4 (xoay kẹp) dùng KÊNH 7, kênh 6 và kênh 4 để trống.")
    rig.say("  - Khuỷu ở kênh 2, cổ tay ở kênh 3, kẹp ở kênh 5. Ấn chặt từng giắc.")
    rig.say("  - Dây nâu vào trụ đen ở mép ngoài, đỏ vào trụ đỏ, cam/vàng vào trụ vàng.")
    if not rig.run("Giắc đã đúng chỗ, nguồn servo đang TẮT, tay được đỡ. Bước này xóa xung cũ, không có gì chạy."):
        return {"HOME": "bỏ qua"}
    release(rig)
    channels = ",".join(map(str, CHANNELS))
    rig.query(f"SETMAP:{channels}", "LOG:MAP_UPDATED")  # cho mạch còn chạy firmware cũ; không đổi gì nếu đã nạp bản mới
    if rig.query("GETMAP", "MAP:") != f"MAP:{channels}":
        raise Abort("ESP32 chưa nhận bảng kênh mới. Giữ nguồn servo TẮT.")
    rig.say("VỀ HOME TỪNG KHỚP. Dọn trống xung quanh, dời camera ra xa đầu kẹp.")
    rig.say(f"  {HOLD_UPRIGHT}")
    rig.say("  Nếu tay đang gập, khớp sẽ bật mạnh và phần đầu có thể lật ra sau.")
    if not rig.run("  Giữ tay thẳng đứng rồi BẬT nguồn servo. Tay vẫn mềm vì chưa có xung. Nhấn ENTER khi đã bật."):
        return {"HOME": "bỏ qua"}
    time.sleep(1)
    rig.query("PING", "PONG")
    results = {}
    for joint in ORDER:
        name = NAMES[joint]
        if joint > 1:
            rig.say("\n    VAI CHƯA CÓ LỰC: buông ra là cả tay đổ. Phải đỡ liên tục tới khi xong cả Vai và Đế.")
        if not rig.run(f"Servo {joint} ({name}) sẽ đi nhanh tới {HOME[joint]}°, nhích {JOG_DEG[joint]}° hai lần "
                       "rồi giữ lực.\n    Giữ cả tay THẲNG ĐỨNG trước khi nhấn ENTER, ngón tay tránh xa kẹp và khe khớp."):
            raise Abort("Đã bỏ qua một khớp nên dừng bài thử.", results)
        try:
            jog(rig, joint)
        except Abort as error:
            raise Abort(error.args[0], {**results, name: f"LỖI: {error.args[0]}"})
        answer = rig.saw(f"Vẫn đỡ tay, chỉ xét riêng khớp này. {name} thế nào?", {"1": "có nhích và giữ vững", "2": "không nhúc nhích hoặc mềm",
                                             "3": "rung mạnh", "4": "kẹt hoặc chạm vật khác"})
        if answer == "2" and joint == 4:
            # Khớp xoay kẹp mềm không cản trở việc thử các khớp sau.
            results[name] = "LỖI: không chạy ở cả kênh 4 và kênh 7, nghi servo 4 hoặc dây nối của nó"
            continue
        if answer != "1":
            reason = {"2": "không nhúc nhích hoặc mềm", "3": "rung mạnh", "4": "kẹt hoặc chạm"}[answer]
            raise Abort(f"{name}: {reason}. NGẮT NGUỒN SERVO.", {**results, name: f"LỖI: {reason}"})
        results[name] = "ĐẠT"
    answer = rig.saw("Thả tay đỡ từ từ. Cả cánh tay thế nào?",
                     {"1": "đứng vững", "2": "sụt xuống", "3": "rung mạnh"})
    results["Cả tay ở HOME"] = {"1": "ĐẠT", "2": "LỖI: sụt xuống", "3": "LỖI: rung mạnh"}[answer]
    if answer != "1":
        rig.say("    Đỡ tay rồi NGẮT NGUỒN SERVO.")
    rig.query("ARM:DIAG", "ARM:DIAG:")
    return results


def measure_speed(rig, percent, gains):
    """Chạy 7 giây có PID; trả về các mẫu RPM của 4 giây cuối."""
    samples, start = [], time.monotonic()
    try:
        rig.query("LINK:PING", "LINK:PONG")
        rig.query("BELT:PID:{},{},0".format(*gains), "LOG:PID_UPDATED")
        rig.query(f"BELT:SPEED:{percent}", "BELT_STATUS:")
        rig.query("BELT:START", "BELT_STATUS:")
        while time.monotonic() - start < 7:
            rig.query("LINK:PING", "LINK:PONG", stall_ok=True)
            value = float(fields(rig.query("BELT:STATUS", "BELT_STATUS:", stall_ok=True))["rpm"])
            if time.monotonic() - start > 3:
                samples.append(value)
            time.sleep(0.1)
    finally:
        rig.send("BELT:STOP")
    time.sleep(1)
    return samples


def test_speed(rig):
    """Thử từng bộ hệ số, dừng ở bộ đầu tiên đạt cả hai mức tốc độ."""
    if not rig.run("\n  GIỮ TỐC ĐỘ: băng chạy và dừng 2 đến 6 lần, mỗi lần 7 giây, khoảng 26 và 60 RPM."):
        return "bỏ qua"
    for gains in PID_GAINS:
        good = True
        for percent in PID_SPEEDS:
            target = percent * 0.85
            samples = measure_speed(rig, percent, gains)
            mean = sum(samples) / len(samples)
            spread = max(samples) - min(samples)
            ok = abs(mean - target) <= 0.15 * target and spread <= 0.5 * target
            rig.say(f"    Kp={gains[0]} Ki={gains[1]}: mục tiêu {target:.0f}, trung bình {mean:.1f}, "
                    f"dao động {min(samples):.1f}-{max(samples):.1f} RPM -> {'đạt' if ok else 'chưa đạt'}")
            good = good and ok
        if good:
            return f"ĐẠT với Kp={gains[0]}, Ki={gains[1]}"
    return "LỖI: chưa bộ hệ số nào đạt, xem log"


def main():
    sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", nargs="?", default="COM6")
    parser.add_argument("--check", action="store_true", help="chỉ đọc trạng thái, không chuyển động")
    parser.add_argument("--auto", action="store_true", help="chạy một mạch, không hỏi từng bước")
    parser.add_argument("--retest", action="store_true", help="chỉ thử servo 4 và băng tải")
    parser.add_argument("--belt", action="store_true", help="chỉ thử băng tải, encoder và giữ tốc độ")
    parser.add_argument("--sensors", action="store_true", help="xác định chân của hai cảm biến")
    parser.add_argument("--home", action="store_true", help="đưa từng khớp về HOME")
    args = parser.parse_args()
    if (args.retest or args.sensors or args.home) and args.auto:
        parser.error("--retest, --sensors và --home cần người trả lời, không dùng cùng --auto")

    out = Path(__file__).resolve().parents[1] / "output"
    out.mkdir(exist_ok=True)
    path = out / time.strftime("bringup_%Y%m%d_%H%M%S.log")
    results, failed = {}, False
    with path.open("w", encoding="utf8") as log:
        try:
            rig = Rig(args.port, log, args.auto)
        except serial.SerialException as error:
            print(f"Không mở được {args.port}: {error}\nĐóng test_server hoặc Serial Monitor rồi chạy lại.")
            return 1
        try:
            check(rig)
            if args.home:
                results.update(test_home(rig))
            elif args.sensors:
                results.update(find_sensors(rig))
            elif args.belt:
                results.update(test_belt(rig))
                if results["Encoder"].startswith("ĐẠT"):
                    results["Giữ tốc độ"] = test_speed(rig)
                results["Cảm biến"] = test_sensor(rig)
            elif args.retest:
                results.update(test_rotate(rig))
                results.update(test_belt(rig))
            elif not args.check:
                results.update(test_servos(rig))
                results.update(test_belt(rig))
                results["Cảm biến"] = test_sensor(rig)
        except (Abort, KeyboardInterrupt, EOFError, serial.SerialException) as error:
            failed = True
            if len(error.args) > 1:
                results.update(error.args[1])
            rig.say(f"\nĐÃ DỪNG: {error.args[0] if error.args else 'Ctrl+C'}")
            rig.say("Servo vẫn giữ góc cuối. Nếu tay kẹt hoặc rung, ngắt nguồn servo.")
        finally:
            try:
                if not args.check:
                    rig.send("STOP")
                    time.sleep(0.2)
                rig.ser.close()
            except serial.SerialException:
                pass
        if results:
            rig.say("\n===== KẾT QUẢ =====")
            for name, result in results.items():
                rig.say(f"{name}: {result}")
    print(f"\nĐã lưu: {path}")
    return 1 if failed or any("LỖI" in r for r in results.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
