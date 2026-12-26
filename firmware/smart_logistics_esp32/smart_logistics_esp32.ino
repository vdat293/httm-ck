/*
 * smart_logistics_esp32.ino
 * Firmware chính thức cho Hệ thống Phân loại Bưu kiện Thông minh (ESP32-S3)
 *
 * Phần cứng (mô hình kẹp đen, theo So_do_chan_dau_noi_ARM.docx):
 *   - PCA9685 @ 0x40 (I2C: SDA=GPIO 8, SCL=GPIO 9) -> 6 servo, kênh 0..5 (vai: servo số 35 kg):
 *       ID 0: Base, 1: Shoulder, 2: Elbow, 3: Wrist,
 *       ID 4: Tool Rotate (nhận góc xoay OBB từ Camera/YOLO), 5: Gripper
 *   - BTS7960 (H-bridge, PWM 5 kHz, 8-bit) điều khiển động cơ băng tải JGB37-545:
 *       RPWM -> GPIO 2 (FWD), LPWM -> GPIO 4 (REV), R_EN/L_EN -> 5V
 *   - Encoder Hall JGB37-545 (11 PPR * 1:30 = 330 PPR):
 *       Channel A -> GPIO 5 (PCNT), Channel B -> GPIO 6 (PCNT)
 *   - Hai cảm biến tiệm cận (Active-LOW, debounce 80 ms):
 *       Cảm biến 1 -> GPIO 19, cảm biến 2 -> GPIO 20 (chỉ báo trạng thái)
 *
 * Giao tiếp UART với Python Backend (115200 baud, line-based '\n', RX buffer 1024 bytes):
 *   ESP32 -> Backend: READY, PONG, SENSOR:BLOCK, SENSOR:CLEAR, SENSOR2:BLOCK, SENSOR2:CLEAR, DETECT, DONE,
 *                     BELT_STATUS:rpm=...,duty=...,state=..., POS_CURRENT:..., LOG:..., ERROR:...
 *   Backend -> ESP32: PING, HOME, STOP, SERVO:<id>:<angle>, RUN:<step1>|<step2>|...,
 *                     NO_DETECT, RELEASE_OBJECT, BELT:START|STOP|DIR|SPEED|DUTY|PID|STATUS,
 *                     GETPOS, GETHOME, SETHOME, GETMAP, SETMAP, SETSPEED, SETPAUSE, SENSOR:STATUS
 *   Automatic sorting: SORT:POSE, SORT:ARM:<pose>, SORT:IR:<pose>, SORT:PING, SORT:HOLD, SORT:PICK:<steps>
 *   Closed loop: SORT:GUIDE:<id>:<steps>, SORT:OPEN:<id>:<pass>, SORT:DECIDE:<id>:<pass>:<op>
 *   Sort replies: SORT:POSE:<pose>, SORT:READY, SORT:DONE
 *   Manual arm: ARM:CAPS, ARM:POSE, ARM:DIAG, ARM:RELEASE, ARM:MOVE:<pose>
 */

#include <Arduino.h>
#include <Wire.h>
#include <Adafruit_PWMServoDriver.h>
#include "driver/pcnt.h"
#include "VisualGate.h"

// ==================== 1. CẤU HÌNH PHẦN CỨNG ====================
// Mô hình kẹp đen: SDA 8, SCL 9, kênh {0,1,2,3,5,4} (S4 xoay kẹp ở kênh 5, S5 đóng mở kẹp ở kênh 4).
// Mô hình kẹp trắng: SDA 10, SCL 11, kênh {0,1,8,3,4,5}.
#define SDA_PIN              8
#define SCL_PIN              9
#define PCA_ADDR             0x40
#define SERVO_CHANNELS       {0, 1, 2, 3, 5, 4}

// Góc HOME: {Base, Shoulder, Elbow, Wrist, Tool Rotate, Gripper}.
// Lấy từ firmware cũ của mô hình kẹp đen.
// Khi HOME_DEFINED = 0, lệnh HOME bị từ chối cho tới khi nhận SETHOME.
#define HOME_DEFINED         1
#define HOME_ANGLES          {77, 77, 100, 78, 90, 90}

// 0: khởi động xong không phát xung mới, servo chờ lệnh.
// 1: tự đưa tay về HOME khi khởi động (cần HOME_DEFINED = 1).
#define HOME_ON_BOOT         0
#if HOME_ON_BOOT && !HOME_DEFINED
#error "HOME_ON_BOOT cần HOME_DEFINED = 1 và HOME_ANGLES đã kiểm tra"
#endif

// BTS7960 (Arduino ESP32 core 3.x pin-based LEDC API)
#define BTS_RPWM_PIN      2
#define BTS_LPWM_PIN      4
#define BTS_PWM_FREQ_HZ   5000
#define BTS_PWM_RES_BITS  8
#define BTS_PWM_MAX       255
#define BTS_PWM_FWD_FULL  240

// Hall Encoder JGB37-545 (11 PPR motor * 1:30 gearbox = 330 PPR trục ra)
// PCNT dùng quadrature 4x (cả 2 kênh A/B, cạnh lên & xuống) => 330 * 4 = 1320 xung/vòng
#define ENC_A_PIN          5
#define ENC_B_PIN          6
#define ENC_PPR_SHAFT      330
#define ENC_COUNTS_PER_REV (ENC_PPR_SHAFT * 4)
#define PCNT_UNIT_ENC      PCNT_UNIT_0
#define PCNT_CHAN_A        PCNT_CHANNEL_0
#define PCNT_CHAN_B        PCNT_CHANNEL_1

// Lực nền cho bộ giữ tốc độ, ước lượng từ lần thử ngày 2026-12-10 (duty 60 cho khoảng 27 RPM).
#define BELT_DUTY_OFFSET   30.0f  // lực để thắng ma sát
#define BELT_DUTY_PER_RPM  1.1f
#define BELT_START_DUTY    60.0f  // lực tối thiểu khi băng chưa quay

// Bảo vệ cầu H & phát hiện kẹt băng tải
#define BTS_DIR_DEADTIME_MS   200
#define BTS_STALL_TIMEOUT_MS  1500
#define BTS_STALL_MIN_DUTY    50
#define BTS_STALL_MAX_RPM     5.0f

// GPIO19/20 là USB D-/D+ khi dùng cổng native. Chỉ dùng hai chân này với cổng USB-to-UART.
#if ARDUINO_USB_CDC_ON_BOOT
#define SENSOR_PIN          18
#define SENSOR2_PIN         -1  // không dùng
#else
#define SENSOR_PIN          19
#define SENSOR2_PIN         20
#endif
#define SENSOR_ACTIVE_LEVEL LOW

// ==================== 2. CẤU HÌNH SERVO & CHUYỂN ĐỘNG ====================
#define SERVO_COUNT       6
#define SERVO_FREQ        50
#define PCA_OSCILLATOR_HZ 27000000UL
// Độ rộng xung ứng với 0° và 180° của từng khớp.
// Vai là servo 35 kg: giữ 1000..2000 us, chỉ mở rộng sau khi kiểm tra giới hạn cơ khí.
// Đổi bảng này làm cùng một góc lệnh ra vị trí khác, nên phải dạy lại tư thế của khớp đó.
const uint16_t SERVO_MIN_US[SERVO_COUNT] = {470, 1000, 470, 470, 470, 470};
const uint16_t SERVO_MAX_US[SERVO_COUNT] = {2400, 2000, 2400, 2400, 2400, 2400};
#define MAX_STEPS         30
const size_t MAX_UART_LINE = 800;

Adafruit_PWMServoDriver pwm = Adafruit_PWMServoDriver(PCA_ADDR);
bool pwmConfigured = false;
bool pwmWriteFailed = false;
bool pwmBusReady = false;

uint16_t homeAngles[SERVO_COUNT]    = HOME_ANGLES;
bool     homeSet                    = HOME_DEFINED;
// Servo không báo vị trí về. Hai mảng này chỉ đúng với khớp có outputOn = true.
uint16_t currentAngles[SERVO_COUNT] = {90, 90, 90, 90, 90, 90};
float    actualAngles[SERVO_COUNT]  = {90, 90, 90, 90, 90, 90};
bool     outputOn[SERVO_COUNT]      = {};
uint8_t  pcaChannel[SERVO_COUNT]    = SERVO_CHANNELS;
uint16_t homeDelayMs = 0;

uint8_t  smoothSteps    = 22;
uint8_t  smoothDelayMs  = 15;
uint16_t stepPauseMs    = 120;

const float JOINT_MAX_SPEED_DPS[SERVO_COUNT] = {
  80.0f, 45.0f, 45.0f, 70.0f, 100.0f, 55.0f
};
const uint16_t MIN_SCURVE_MOVE_MS = 220;
const uint16_t MAX_SCURVE_MOVE_MS = 2000;

// ==================== 3. TRẠNG THÁI HỆ THỐNG & BĂNG TẢI ====================
enum SystemState {
  STATE_IDLE,       // Băng tải đang chạy, chờ bưu kiện
  STATE_DETECTING,  // Đã dừng băng tải & gửi DETECT, chờ Backend trả lệnh RUN
  STATE_RUNNING     // Đang thực thi chuỗi gắp-thả RUN
};

enum BeltState {
  BELT_STOPPED,
  BELT_RUN_FWD,
  BELT_RUN_REV
};

struct BeltController {
  BeltState state       = BELT_STOPPED;
  bool      dirFwd      = true;
  bool      usePID      = true;
  float     targetRPM   = 60.0f;
  float     measuredRPM = 0.0f;
  uint8_t   targetDuty  = 180;
  uint8_t   currentDuty = 0;

  // Hệ số PID giữ tốc độ băng tải ổn định
  float kp = 0.15f;
  float ki = 0.4f;
  float kd = 0.0f;
  float pidIntegral  = 0.0f;
  float pidPrevError = 0.0f;

  // Encoder PCNT
  int16_t lastPcntValue = 0;
  int32_t encoderAccum  = 0;

  // Bảo vệ đổi chiều & phát hiện kẹt (stall)
  bool          stalled         = false;
  bool          stallReported   = false;
  unsigned long stallCheckMs    = 0;
  unsigned long lastDirChangeMs = 0;

  unsigned long lastRpmMs  = 0;
  unsigned long lastPidMs  = 0;
  unsigned long lastRampMs = 0;
};

SystemState    sysState = STATE_IDLE;
BeltController belt;

// Cảm biến LM393 debounce & thời gian giữ tối thiểu
const unsigned long SENSOR_DEBOUNCE_MS = 80;
const unsigned long BELT_HOLD_MIN_MS   = 2000;
const unsigned long DETECT_TIMEOUT_MS  = 30000;

int           sensorSample             = HIGH;
int           sensorStable             = HIGH;
bool          noDetectPending          = false;
bool          detectTimeoutReported    = false;
unsigned long sensorChangedMs          = 0;
int           sensor2Sample            = HIGH;
int           sensor2Stable            = HIGH;
unsigned long sensor2ChangedMs         = 0;
unsigned long sensorTriggerMs          = 0;
unsigned long detectSentMs             = 0;

// Chuỗi bước đang chạy
uint16_t runningSequence[MAX_STEPS][SERVO_COUNT];
uint8_t  stepJoints[MAX_STEPS];  // bit i = 1: bước này được phép cấp xung lần đầu cho khớp i
uint8_t  runningStepCount = 0;
uint8_t  currentStepIndex = 0;
bool     scriptRunning    = false;
enum MotionKind { MOTION_RUN, MOTION_ARM, MOTION_HOME, MOTION_SERVO };
MotionKind motionKind = MOTION_RUN;
VisualGate visualGate;
bool     sortArmed        = false;
bool     sortUsesIR       = false;
const unsigned long SORT_IR_DEBOUNCE_MS = 20;
unsigned long sortHeartbeatMs = 0;
const unsigned long SORT_LINK_TIMEOUT_MS = 4500;
bool hostHeartbeatEnabled = false;
unsigned long hostHeartbeatMs = 0;
const unsigned long HOST_LINK_TIMEOUT_MS = 4500;
String activeRunId, lastRunId, lastRunReply;

float    stepStart[SERVO_COUNT];
float    stepDiff[SERVO_COUNT];
uint8_t  stepSlices = 0;
uint8_t  stepSlice = 0;
unsigned long lastSliceMs = 0;
unsigned long stepEndMs = 0;

// Buffer UART non-blocking
String serialBuf = "";
bool discardSerialLine = false;

// ==================== 4. HÀM TIỆN ÍCH UART ====================
inline void sendMsg(const String &msg)   { Serial.println(msg); }
inline void logMsg(const String &msg)    { Serial.println("LOG:" + msg); }
inline void errorMsg(const String &msg)  { Serial.println("ERROR:" + msg); }

void sendPosCurrent(const char *prefix = "POS_CURRENT:") {
  String s = prefix;
  for (uint8_t i = 0; i < SERVO_COUNT; i++) {
    if (i > 0) s += ",";
    s += String(currentAngles[i]);
  }
  sendMsg(s);
}

// ==================== 5. ĐIỀU KHIỂN SERVO (S-CURVE) ====================
uint32_t angleToPulseUs(int angle, uint8_t servoId) {
  angle = constrain(angle, 0, 180);
  return (uint32_t)map(angle, 0, 180, SERVO_MIN_US[servoId], SERVO_MAX_US[servoId]);
}

uint16_t angleToPulse(int angle, uint8_t servoId) {
  const uint32_t pulseUs = angleToPulseUs(angle, servoId);
  const float periodUs = 1000000.0f / SERVO_FREQ;
  return (uint16_t)roundf(pulseUs * 4096.0f / periodUs);
}

uint16_t angleToPulseFloat(float angle, uint8_t servoId) {
  angle = constrain(angle, 0.0f, 180.0f);
  const float pulseUs = (float)SERVO_MIN_US[servoId] +
                        (angle / 180.0f) * (float)(SERVO_MAX_US[servoId] - SERVO_MIN_US[servoId]);
  const float periodUs = 1000000.0f / SERVO_FREQ;
  return (uint16_t)roundf(pulseUs * 4096.0f / periodUs);
}

inline bool armPwmReady() {
  return pwmConfigured;
}

// Chỉ biết tư thế cả tay khi cả sáu khớp đã được cấp xung.
bool poseKnown() {
  for (uint8_t i = 0; i < SERVO_COUNT; i++) {
    if (!outputOn[i]) return false;
  }
  return true;
}

inline float sCurve(float t) {
  return t * t * t * (t * (6.0f * t - 15.0f) + 10.0f);
}

bool writeServoPosition(uint8_t servoNum, float position) {
  uint16_t angle = (uint16_t)(position + 0.5f);
  if (!pwmConfigured || pwm.setPWM(pcaChannel[servoNum], 0, angleToPulseFloat(position, servoNum)) != 0) {
    pwmWriteFailed = true;
    errorMsg("ARM_PWM_WRITE");
    return false;
  }
  pwmWriteFailed = false;
  outputOn[servoNum] = true;
  actualAngles[servoNum] = position;
  currentAngles[servoNum] = angle;
  return true;
}

// Tắt xung cả sáu khớp. Tay mất lực nếu nguồn servo đang bật.
bool releaseServos() {
  for (uint8_t i = 0; i < SERVO_COUNT; i++) {
    if (!pwmConfigured || pwm.setPWM(pcaChannel[i], 0, 4096) != 0) {
      pwmWriteFailed = true;
      errorMsg("ARM_PWM_WRITE");
      return false;
    }
    outputOn[i] = false;
  }
  pwmWriteFailed = false;
  return true;
}

bool readPcaRegisters(uint8_t first, uint8_t *data, size_t count) {
  if (!pwmBusReady) return false;
  Wire.beginTransmission(PCA_ADDR);
  Wire.write(first);
  if (Wire.endTransmission(true) != 0) return false;
  if (Wire.requestFrom((uint8_t)PCA_ADDR, count) != count) return false;
  for (size_t i = 0; i < count; i++) data[i] = Wire.read();
  return true;
}

bool pwmClockConfigured(uint8_t mode, uint8_t prescale) {
  const uint8_t expected = (uint8_t)roundf(PCA_OSCILLATOR_HZ / (4096.0f * SERVO_FREQ)) - 1;
  return (mode & (MODE1_SLEEP | MODE1_AI)) == MODE1_AI && prescale == expected;
}

bool readChannelTicks(uint8_t channel, uint16_t &on, uint16_t &off) {
  uint8_t ticks[4];
  if (!readPcaRegisters(PCA9685_LED0_ON_L + 4 * channel, ticks, sizeof(ticks))) return false;
  on = ticks[0] | ((uint16_t)ticks[1] << 8);
  off = ticks[2] | ((uint16_t)ticks[3] << 8);
  return true;
}

// PCA9685 giữ xung khi chỉ ESP32 khởi động lại. Đọc lại góc đang giữ để lệnh sau không làm tay giật.
// Sau khi cấp nguồn mới, các kênh đều tắt nên mọi khớp ở trạng thái chưa cấp xung.
void restoreHeldPose() {
  for (uint8_t i = 0; i < SERVO_COUNT; i++) {
    uint16_t on = 0, off = 0;
    if (!readChannelTicks(pcaChannel[i], on, off) || on != 0) continue;
    if (off < angleToPulse(0, i) || off > angleToPulse(180, i)) continue;
    uint16_t best = 0;
    for (uint16_t angle = 1; angle <= 180; angle++) {
      if (abs((int)angleToPulse(angle, i) - (int)off) < abs((int)angleToPulse(best, i) - (int)off)) best = angle;
    }
    currentAngles[i] = best;
    actualAngles[i] = best;
    outputOn[i] = true;
  }
}

void sendArmDiagnostic() {
  uint8_t mode = 0, prescale = 0;
  int txErr = -1;
  String found = "";
  if (pwmBusReady) {
    Wire.beginTransmission(PCA_ADDR);
    txErr = Wire.endTransmission(true);
    for (uint8_t addr = 0x03; addr <= 0x77; addr++) {
      Wire.beginTransmission(addr);
      if (Wire.endTransmission(true) == 0) {
        if (found.length() > 0) found += ";";
        char hexBuf[6];
        snprintf(hexBuf, sizeof(hexBuf), "0x%02X", addr);
        found += hexBuf;
      }
    }
  }
  if (found.length() == 0) found = "NONE";
  const bool modeRead = readPcaRegisters(PCA9685_MODE1, &mode, 1);
  const bool clockRead = modeRead && readPcaRegisters(PCA9685_PRESCALE, &prescale, 1);
  const bool clockMatches = clockRead && pwmClockConfigured(mode, prescale);
  String result = "ARM:DIAG:addr=0x40,bus=" + String(pwmBusReady ? "READY" : "FAILED") +
                  ",tx_err=" + String(txErr) +
                  ",scan=" + found +
                  ",i2c=" + String(modeRead ? "ACK" : "NO_READ") +
                  ",mode1=" + String(modeRead ? (int)mode : -1) +
                  ",prescale=" + String(clockRead ? (int)prescale : -1) +
                  ",clock_matches=" + String(clockMatches ? 1 : 0) +
                  ",configured=" + String(pwmConfigured ? 1 : 0) +
                  ",write_failed=" + String(pwmWriteFailed ? 1 : 0);
  if (clockMatches) {
    uint8_t matching = 0;
    for (uint8_t i = 0; i < SERVO_COUNT; i++) {
      uint16_t on = 0, off = 0;
      if (outputOn[i] && readChannelTicks(pcaChannel[i], on, off) &&
          on == 0 && off == angleToPulse(currentAngles[i], i)) matching++;
    }
    result += ",channels_matching=" + String(matching) + "/" + String(SERVO_COUNT);
  }
  result += ",outputs=";
  for (uint8_t i = 0; i < SERVO_COUNT; i++) result += outputOn[i] ? "1" : "0";
  result += ",home_set=" + String(homeSet ? 1 : 0);
  sendMsg(result);
}

uint8_t synchronizedSCurveSteps(const float diff[SERVO_COUNT]) {
  float requiredMs = MIN_SCURVE_MOVE_MS;
  for (uint8_t i = 0; i < SERVO_COUNT; i++) {
    float jointMs = fabsf(diff[i]) * 1000.0f / JOINT_MAX_SPEED_DPS[i];
    if (jointMs > requiredMs) requiredMs = jointMs;
  }
  requiredMs = constrain(requiredMs, (float)MIN_SCURVE_MOVE_MS, (float)MAX_SCURVE_MOVE_MS);
  uint8_t speedSteps = (uint8_t)ceilf(requiredMs / smoothDelayMs);
  uint8_t minSteps = constrain(smoothSteps, (uint8_t)8, (uint8_t)90);
  return constrain(max(speedSteps, minSteps), (uint8_t)8, (uint8_t)90);
}

// ==================== 6. ĐIỀU KHIỂN BĂNG TẢI (BTS7960 + PCNT + PID) ====================
static inline void beltWritePWM(uint8_t rpwmDuty, uint8_t lpwmDuty) {
  ledcWrite(BTS_RPWM_PIN, rpwmDuty);
  ledcWrite(BTS_LPWM_PIN, lpwmDuty);
}

void setupBeltPWM() {
  ledcAttach(BTS_RPWM_PIN, BTS_PWM_FREQ_HZ, BTS_PWM_RES_BITS);
  ledcAttach(BTS_LPWM_PIN, BTS_PWM_FREQ_HZ, BTS_PWM_RES_BITS);
  beltWritePWM(0, 0);
}

// Đếm riêng cạnh của từng dây encoder để chẩn đoán. PCNT cộng trừ hai kênh,
// nên khi một dây mất xung thì tổng quanh quẩn gần 0 dù động cơ đang quay.
volatile uint32_t encEdgesA = 0;
volatile uint32_t encEdgesB = 0;
// Mức của B tại mỗi cạnh lên của A: lệch pha đúng thì gần như luôn về một phía.
volatile uint32_t encBHigh = 0;
volatile uint32_t encBLow = 0;
void IRAM_ATTR onEncA() {
  encEdgesA = encEdgesA + 1;
  if (!digitalRead(ENC_A_PIN)) return;
  if (digitalRead(ENC_B_PIN)) encBHigh = encBHigh + 1;
  else encBLow = encBLow + 1;
}
void IRAM_ATTR onEncB() { encEdgesB = encEdgesB + 1; }

void setupBeltEncoder() {
  pcnt_config_t cfgA = {
    .pulse_gpio_num = ENC_A_PIN,
    .ctrl_gpio_num  = ENC_B_PIN,
    .lctrl_mode     = PCNT_MODE_REVERSE,
    .hctrl_mode     = PCNT_MODE_KEEP,
    .pos_mode       = PCNT_COUNT_INC,
    .neg_mode       = PCNT_COUNT_DEC,
    .counter_h_lim  = 32767,
    .counter_l_lim  = -32768,
    .unit           = PCNT_UNIT_ENC,
    .channel        = PCNT_CHAN_A,
  };
  pcnt_unit_config(&cfgA);

  pcnt_config_t cfgB = {
    .pulse_gpio_num = ENC_B_PIN,
    .ctrl_gpio_num  = ENC_A_PIN,
    .lctrl_mode     = PCNT_MODE_REVERSE,
    .hctrl_mode     = PCNT_MODE_KEEP,
    // Ngược với kênh A. Nếu đặt giống nhau, hai kênh triệt tiêu và tổng luôn gần 0.
    .pos_mode       = PCNT_COUNT_DEC,
    .neg_mode       = PCNT_COUNT_INC,
    .counter_h_lim  = 32767,
    .counter_l_lim  = -32768,
    .unit           = PCNT_UNIT_ENC,
    .channel        = PCNT_CHAN_B,
  };
  pcnt_unit_config(&cfgB);

  pcnt_counter_pause(PCNT_UNIT_ENC);
  pcnt_counter_clear(PCNT_UNIT_ENC);
  pcnt_counter_resume(PCNT_UNIT_ENC);
  belt.lastPcntValue = 0;
  belt.encoderAccum = 0;
  attachInterrupt(ENC_A_PIN, onEncA, CHANGE);
  attachInterrupt(ENC_B_PIN, onEncB, CHANGE);
}

String beltStatusString() {
  const char *st = (belt.state == BELT_STOPPED) ? "STOPPED" : "RUNNING";
  const char *dir = belt.dirFwd ? "FWD" : "REV";
  return "BELT_STATUS:rpm=" + String(belt.measuredRPM, 1) +
         ",duty=" + String(belt.currentDuty) +
         ",state=" + String(st) +
         ",dir=" + String(dir) +
         ",target_rpm=" + String(belt.targetRPM, 1) +
         ",stalled=" + String(belt.stalled ? "1" : "0");
}

uint8_t beltBaseDuty() {
  if (belt.targetRPM <= 0.0f) return 0;
  return (uint8_t)constrain(BELT_DUTY_OFFSET + BELT_DUTY_PER_RPM * belt.targetRPM, 0.0f, (float)BTS_PWM_FWD_FULL);
}

void startBelt() {
  if (belt.usePID) belt.targetDuty = beltBaseDuty();
  belt.state = belt.dirFwd ? BELT_RUN_FWD : BELT_RUN_REV;
  belt.pidIntegral = 0.0f;
  belt.pidPrevError = 0.0f;
  belt.stalled = false;
  belt.stallReported = false;
  belt.stallCheckMs = 0;
  belt.lastPidMs = millis();
  belt.lastRampMs = millis();
}

void stopBelt() {
  belt.state = BELT_STOPPED;
  belt.currentDuty = 0;
  belt.measuredRPM = 0.0f;
  belt.pidIntegral = 0.0f;
  belt.pidPrevError = 0.0f;
  belt.stalled = false;
  belt.stallReported = false;
  belt.stallCheckMs = 0;
  beltWritePWM(0, 0);
}

void updateBelt() {
  unsigned long now = millis();

  // 1. Đọc encoder và tính RPM mỗi 200 ms
  if (now - belt.lastRpmMs >= 200) {
    int16_t raw = 0;
    pcnt_get_counter_value(PCNT_UNIT_ENC, &raw);
    int32_t delta = (int32_t)raw - (int32_t)belt.lastPcntValue;
    // PCNT về 0 khi chạm +32767 hoặc -32768, không quay vòng sang đầu kia.
    if (delta < -16384) delta += 32767;
    else if (delta > 16384) delta -= 32768;
    belt.lastPcntValue = raw;
    belt.encoderAccum += delta;

    float dtSec = (now - belt.lastRpmMs) / 1000.0f;
    belt.measuredRPM = (dtSec > 0.0f) ? (fabsf((float)delta) / (float)ENC_COUNTS_PER_REV) * (60.0f / dtSec) : 0.0f;
    belt.lastRpmMs = now;
  }

  if (belt.state == BELT_STOPPED) {
    beltWritePWM(0, 0);
    return;
  }

  // 2. Cập nhật PID mỗi 100 ms nếu bật PID
  if (belt.usePID && (now - belt.lastPidMs >= 100)) {
    float dt = (now - belt.lastPidMs) / 1000.0f;
    float err = belt.targetRPM - belt.measuredRPM;
    belt.pidIntegral = constrain(belt.pidIntegral + err * dt, -80.0f, 80.0f);
    float deriv = (dt > 0.0f) ? (err - belt.pidPrevError) / dt : 0.0f;
    belt.pidPrevError = err;

    float baseDuty = beltBaseDuty();
    float outDuty = baseDuty + belt.kp * err + belt.ki * belt.pidIntegral + belt.kd * deriv;
    // Encoder chưa báo quay: giữ lực nền, không để PID đẩy lên tối đa vì số đo sai.
    if (belt.measuredRPM < BTS_STALL_MAX_RPM) {
      belt.pidIntegral = 0.0f;
      outDuty = baseDuty > 0.0f ? max(baseDuty, BELT_START_DUTY) : 0.0f;
    }
    belt.targetDuty = (uint8_t)constrain((int)roundf(outDuty), 0, BTS_PWM_FWD_FULL);
    belt.lastPidMs = now;
  }

  // 3. Ramp mượt PWM mỗi 20 ms để tránh giật hộp trên băng tải
  if (now - belt.lastRampMs >= 20) {
    if (belt.currentDuty < belt.targetDuty) {
      belt.currentDuty = min((int)belt.targetDuty, (int)belt.currentDuty + 12);
    } else if (belt.currentDuty > belt.targetDuty) {
      belt.currentDuty = max((int)belt.targetDuty, (int)belt.currentDuty - 15);
    }
    if (belt.state == BELT_RUN_FWD) {
      beltWritePWM(belt.currentDuty, 0);
    } else {
      beltWritePWM(0, belt.currentDuty);
    }
    belt.lastRampMs = now;
  }

  // 4. Phát hiện kẹt băng tải (stall): duty đủ lớn nhưng RPM ~ 0 kéo dài
  if (belt.currentDuty >= BTS_STALL_MIN_DUTY && belt.measuredRPM < BTS_STALL_MAX_RPM) {
    if (belt.stallCheckMs == 0) {
      belt.stallCheckMs = now;
    } else if (now - belt.stallCheckMs >= BTS_STALL_TIMEOUT_MS) {
      belt.stalled = true;
      if (!belt.stallReported) {
        belt.stallReported = true;
        errorMsg("BELT_STALL");
      }
    }
  } else {
    belt.stalled = false;
    belt.stallReported = false;
    belt.stallCheckMs = 0;
  }
}

// ==================== 7. THỰC THI KỊCH BẢN GẮP-THẢ (RUN) ====================
bool parseAngle(String token, uint16_t &angle) {
  token.trim();
  if (token.length() == 0 || token.length() > 3) return false;
  for (unsigned int i = 0; i < token.length(); i++) {
    if (token[i] < '0' || token[i] > '9') return false;
  }
  int value = token.toInt();
  if (value > 180) return false;
  angle = (uint16_t)value;
  return true;
}

bool parsePose(const String &text, uint16_t pose[SERVO_COUNT]) {
  int start = 0;
  for (uint8_t i = 0; i < SERVO_COUNT; i++) {
    int comma = text.indexOf(',', start);
    if ((i == SERVO_COUNT - 1) != (comma == -1)) return false;
    if (!parseAngle(comma == -1 ? text.substring(start) : text.substring(start, comma), pose[i])) return false;
    start = comma + 1;
  }
  return true;
}

unsigned long motionPause() {
  if (motionKind == MOTION_RUN) return stepPauseMs;
  if (motionKind == MOTION_HOME) return homeDelayMs;
  return 0;
}

// joints: các khớp được phép cấp xung lần đầu (RUN, ARM:MOVE chỉ chạy khi cả sáu khớp đã có xung).
void beginSequence(uint8_t count, MotionKind kind, uint8_t joints = 0) {
  stopBelt();
  for (uint8_t i = 0; i < count; i++) stepJoints[i] = joints;
  motionKind = kind;
  runningStepCount = count;
  currentStepIndex = 0;
  stepSlices = 0;
  stepEndMs = millis() - motionPause();
  scriptRunning = true;
  noDetectPending = false;
  sysState = STATE_RUNNING;
}

// Khi còn khớp chưa cấp xung, đi lần lượt từng khớp để sáu servo không cùng giật một lúc.
void startHome() {
  const bool oneByOne = homeDelayMs || !poseKnown();
  const uint8_t count = oneByOne ? SERVO_COUNT : 1;
  for (uint8_t i = 0; i < count; i++) {
    for (uint8_t j = 0; j < SERVO_COUNT; j++) {
      runningSequence[i][j] = count == 1 || j <= i ? homeAngles[j] : currentAngles[j];
    }
  }
  beginSequence(count, MOTION_HOME);
  if (oneByOne) {
    for (uint8_t i = 0; i < count; i++) stepJoints[i] = 1 << i;
  }
}

bool parseRunCommand(const String &payload, bool calibrated = false) {
  if (!armPwmReady()) {
    errorMsg("ARM_PWM_NOT_READY");
    return false;
  }
  if (!poseKnown()) {
    errorMsg("ARM_POSE_UNKNOWN");
    return false;
  }
  uint8_t count = 0;
  int start = 0;
  while (true) {
    int bar = payload.indexOf('|', start);
    if (count == MAX_STEPS || !parsePose(
        (bar == -1) ? payload.substring(start) : payload.substring(start, bar),
        runningSequence[count])) {
      errorMsg("INVALID_RUN_STEP");
      return false;
    }
    count++;
    if (bar == -1) break;
    start = bar + 1;
  }
  if (calibrated) {
    if (count != 10 && !(sortUsesIR && count == 13)) {
      errorMsg("INVALID_SORT_STEPS");
      return false;
    }
    for (uint8_t i = 0; i < SERVO_COUNT; i++) {
      if (runningSequence[count - 1][i] != currentAngles[i]) {
        errorMsg("SORT_TRANSIT");
        return false;
      }
    }
  }
  beginSequence(count, MOTION_RUN);
  return true;
}

void finishTrackedRun(const char *reason) {
  if (activeRunId.isEmpty()) return;
  lastRunId = activeRunId;
  activeRunId = "";
  lastRunReply = reason ? "ERROR:" + lastRunId + ":" + reason : "DONE:" + lastRunId;
  sendMsg(lastRunReply);
}

void stopSystem() {
  visualGate.reset();
  scriptRunning = false;
  sortArmed = false;
  sortUsesIR = false;
  noDetectPending = false;
  stopBelt();
  sysState = STATE_IDLE;
  finishTrackedRun("STOPPED");
}

void executeNextStep() {
  if (!scriptRunning) return;
  unsigned long now = millis();

  if (visualGate.phase == VisualGate::WAITING) {
    if (visualGate.expired(now)) {
      stopSystem();
      errorMsg("VISION_TIMEOUT");
    }
    return;
  }
  if (visualGate.hold(currentStepIndex, now)) {
    sendMsg(String("SORT:OPEN:") + visualGate.id + ":" + String(visualGate.pass));
    sendPosCurrent("SORT:POSE:");
    return;
  }
  if (currentStepIndex == runningStepCount) {
    if (motionKind == MOTION_RUN && now - stepEndMs < motionPause()) return;
    if (visualGate.phase == VisualGate::RETURNING) {
      stopSystem();
      sendPosCurrent();
      errorMsg("VISION_REJECTED");
      return;
    }
    const bool guided = visualGate.phase == VisualGate::CLOSING;
    visualGate.reset();
    bool automatic = sortArmed;
    scriptRunning = false;
    sysState = STATE_IDLE;
    if (motionKind == MOTION_ARM) {
      sendPosCurrent("ARM:DONE:");
      return;
    }
    sendPosCurrent();
    if (motionKind == MOTION_HOME) {
      sendPosCurrent("HOME:DONE:");
      sendMsg("DONE");
      return;
    }
    if (motionKind == MOTION_SERVO) return;
    // Do not feed another parcel if the previous one is still on the beam.
    if (automatic && sortUsesIR &&
        (sensorStable == SENSOR_ACTIVE_LEVEL || digitalRead(SENSOR_PIN) == SENSOR_ACTIVE_LEVEL)) {
      stopSystem();
      errorMsg("IR_NOT_CLEAR");
      return;
    }
    if (guided) {
      // A fresh SORT:IR is required after review, even on success.
      stopSystem();
      sendMsg("SORT:DONE");
      return;
    }
    startBelt();
    if (activeRunId.isEmpty()) sendMsg(automatic ? "SORT:DONE" : "DONE");
    else finishTrackedRun(nullptr);
    return;
  }

  if (stepSlices == 0) {
    if (now - stepEndMs < motionPause()) return;
    bool hasMotion = false;
    for (uint8_t i = 0; i < SERVO_COUNT; i++) {
      // Lần cấp xung đầu: chưa biết vị trí thật nên ra thẳng góc đích, không nội suy từ góc giả định.
      if (!outputOn[i] && (stepJoints[currentStepIndex] & (1 << i))) {
        if (!writeServoPosition(i, runningSequence[currentStepIndex][i])) {
          stopSystem();
          return;
        }
        hasMotion = true;
      }
      stepStart[i] = actualAngles[i];
      stepDiff[i] = (float)runningSequence[currentStepIndex][i] - stepStart[i];
      if (fabsf(stepDiff[i]) >= 0.5f) hasMotion = true;
    }
    if (!hasMotion && motionKind != MOTION_RUN) {
      currentStepIndex++;
      stepEndMs = now;
      return;
    }
    stepSlices = synchronizedSCurveSteps(stepDiff);
    stepSlice = 0;
    lastSliceMs = now;
    return;
  }
  if (now - lastSliceMs < smoothDelayMs) return;
  lastSliceMs = now;
  float eased = sCurve((float)++stepSlice / (float)stepSlices);
  for (uint8_t i = 0; i < SERVO_COUNT; i++) {
    if (!outputOn[i]) continue;
    float angle = stepStart[i] + stepDiff[i] * eased;
    if (!writeServoPosition(i, angle)) {
      stopSystem();
      return;
    }
  }
  if (stepSlice == stepSlices) {
    if (visualGate.phase == VisualGate::CLOSING &&
        (currentStepIndex == 3 || currentStepIndex == 4 || currentStepIndex == 8)) {
      sendPosCurrent("SORT:POSE:");
    }
    currentStepIndex++;
    stepSlices = 0;
    stepEndMs = now;
  }
}

// ==================== 8. XỬ LÝ CẢM BIẾN LM393 ====================
void holdForSort(bool fromIR) {
  stopBelt();
  sensorTriggerMs = millis();
  detectSentMs = sensorTriggerMs;
  noDetectPending = false;
  detectTimeoutReported = false;
  sysState = STATE_DETECTING;
  sendMsg(fromIR ? "SORT:HELD_IR" : "SORT:HELD_CAMERA");
  sendMsg("DETECT");
}

// Cảm biến 2 chỉ báo sự kiện, không ảnh hưởng băng tải hay chu trình gắp.
void checkSensor2() {
  if (SENSOR2_PIN < 0) return;
  const unsigned long now = millis();
  const int level = digitalRead(SENSOR2_PIN);
  if (level != sensor2Sample) {
    sensor2Sample = level;
    sensor2ChangedMs = now;
  }
  if (sensor2Sample != sensor2Stable && now - sensor2ChangedMs >= SENSOR_DEBOUNCE_MS) {
    sensor2Stable = sensor2Sample;
    sendMsg(sensor2Stable == SENSOR_ACTIVE_LEVEL ? "SENSOR2:BLOCK" : "SENSOR2:CLEAR");
  }
}

void checkSensor() {
  unsigned long now = millis();
  const int level = digitalRead(SENSOR_PIN);
  if (level != sensorSample) {
    sensorSample = level;
    sensorChangedMs = now;
  }
  const unsigned long debounce = sortUsesIR ? SORT_IR_DEBOUNCE_MS : SENSOR_DEBOUNCE_MS;
  if (sensorSample != sensorStable && now - sensorChangedMs >= debounce) {
    sensorStable = sensorSample;
    if (sortArmed && sortUsesIR && sysState == STATE_IDLE && !scriptRunning &&
        sensorStable == SENSOR_ACTIVE_LEVEL) {
      holdForSort(true);
      now = millis();
    }
    sendMsg(sensorStable == SENSOR_ACTIVE_LEVEL ? "SENSOR:BLOCK" : "SENSOR:CLEAR");
  }

  // Xử lý NO_DETECT đang chờ hết thời gian giữ tối thiểu
  if (sysState == STATE_DETECTING && noDetectPending && (now - sensorTriggerMs >= BELT_HOLD_MIN_MS)) {
    noDetectPending = false;
    sysState = STATE_IDLE;
    startBelt();
    sendMsg(beltStatusString());
    return;
  }

  // Cảnh báo nếu Backend không phản hồi DETECT sau DETECT_TIMEOUT_MS
  if (sysState == STATE_DETECTING && !detectTimeoutReported && (now - detectSentMs >= DETECT_TIMEOUT_MS)) {
    detectTimeoutReported = true;
    if (sortArmed) stopSystem();
    errorMsg("DETECT_TIMEOUT");
  }

}

// ==================== 9. XỬ LÝ LỆNH UART ====================
void handleSerialCommand(String cmd) {
  cmd.trim();
  if (cmd.length() == 0) return;

  if (cmd == "PING") {
    sendMsg("PONG");
    return;
  }
  if (cmd == "PROTO?") {
    sendMsg("PROTO:2");
    return;
  }
  if (cmd == "LINK:PING") {
    hostHeartbeatMs = millis();
    hostHeartbeatEnabled = true;
    sendMsg("LINK:PONG");
    return;
  }

  if (cmd == "STOP") {
    stopSystem();
    logMsg("EMERGENCY_STOP");
    return;
  }

  if (cmd == "GETPOS" || cmd == "SORT:POSE") {
    sendPosCurrent(cmd == "GETPOS" ? "POS_CURRENT:" : "SORT:POSE:");
    return;
  }
  if (cmd == "BELT:STATUS") {
    sendMsg(beltStatusString());
    return;
  }
  if (cmd == "ENC:RAW") {
    sendMsg("ENC_RAW:a_edges=" + String(encEdgesA) + ",b_edges=" + String(encEdgesB) +
            ",a=" + String(digitalRead(ENC_A_PIN)) + ",b=" + String(digitalRead(ENC_B_PIN)) +
            ",count=" + String(belt.encoderAccum) +
            ",b_high=" + String(encBHigh) + ",b_low=" + String(encBLow));
    return;
  }
  if (cmd == "SENSOR:STATUS") {
    const int level = digitalRead(SENSOR_PIN);
    String reply = "SENSOR_LEVEL:gpio=" + String(SENSOR_PIN) +
                   ",level=" + String(level == LOW ? "LOW" : "HIGH") +
                   ",active=" + String(level == SENSOR_ACTIVE_LEVEL ? 1 : 0) +
                   ",role=infeed,ir_sort=1,visual_gate=1";
    if (SENSOR2_PIN >= 0) {
      const int level2 = digitalRead(SENSOR2_PIN);
      reply += ",gpio2=" + String(SENSOR2_PIN) +
               ",level2=" + String(level2 == LOW ? "LOW" : "HIGH") +
               ",active2=" + String(level2 == SENSOR_ACTIVE_LEVEL ? 1 : 0);
    }
    sendMsg(reply);
    return;
  }
  if (cmd == "ARM:CAPS") {
    sendMsg("ARM:CAPS:XYZ1:SMOOTH1");
    return;
  }
  if (cmd == "ARM:DIAG") {
    sendArmDiagnostic();
    return;
  }
  if (cmd == "ARM:POSE") {
    sendPosCurrent("ARM:POSE:");
    return;
  }
  if (cmd.startsWith("ARM:MOVE:")) {
    if (sortArmed || scriptRunning || sysState != STATE_IDLE || belt.state != BELT_STOPPED) {
      errorMsg("ARM_BUSY");
      return;
    }
    if (!armPwmReady()) {
      errorMsg("ARM_PWM_NOT_READY");
      return;
    }
    if (!poseKnown()) {
      errorMsg("ARM_POSE_UNKNOWN");
      return;
    }
    uint16_t target[SERVO_COUNT];
    if (!parsePose(cmd.substring(9), target)) {
      errorMsg("ARM_INVALID_POSE");
      return;
    }
    for (uint8_t i = 0; i < SERVO_COUNT; i++) {
      int travel = abs((int)target[i] - (int)currentAngles[i]);
      if (travel > (i < 4 ? 15 : 0)) {
        errorMsg("ARM_STEP_LIMIT");
        return;
      }
    }
    for (uint8_t i = 0; i < SERVO_COUNT; i++) runningSequence[0][i] = target[i];
    beginSequence(1, MOTION_ARM);
    return;
  }

  if (cmd.startsWith("ARM:SMOOTH:")) {
    if (sortArmed || scriptRunning || sysState != STATE_IDLE || belt.state != BELT_STOPPED) {
      errorMsg("ARM_BUSY");
      return;
    }
    if (!armPwmReady()) {
      errorMsg("ARM_PWM_NOT_READY");
      return;
    }
    if (!poseKnown()) {
      errorMsg("ARM_POSE_UNKNOWN");
      return;
    }
    String payload = cmd.substring(11);
    uint8_t count = 0;
    int start = 0;
    while (true) {
      int bar = payload.indexOf('|', start);
      if (count == MAX_STEPS || !parsePose(
          (bar == -1) ? payload.substring(start) : payload.substring(start, bar),
          runningSequence[count])) {
        errorMsg("ARM_INVALID_POSE");
        return;
      }
      count++;
      if (bar == -1) break;
      start = bar + 1;
    }
    beginSequence(count, MOTION_ARM);
    return;
  }

  if (cmd == "SORT:PING") {
    if (sortArmed) sortHeartbeatMs = millis();
    return;
  }
  if (cmd.startsWith("RUNID:")) {
    const int payloadStart = 6 + 32;
    if (cmd.length() <= payloadStart || cmd[payloadStart] != ':') {
      errorMsg("INVALID_RUN_ID");
      return;
    }
    String id = cmd.substring(6, payloadStart);
    for (unsigned int i = 0; i < id.length(); i++) {
      if (!isxdigit(id[i])) {
        errorMsg("INVALID_RUN_ID");
        return;
      }
    }
    if (id == activeRunId) {
      sendMsg("ACK:" + id);
    } else if (id == lastRunId) {
      if (lastRunReply.startsWith("DONE:")) sendMsg("ACK:" + id);
      sendMsg(lastRunReply);
    } else if (scriptRunning || sortArmed) {
      errorMsg(id + ":RUN_BUSY");
    } else if (parseRunCommand(cmd.substring(payloadStart + 1))) {
      activeRunId = id;
      hostHeartbeatMs = millis();
      hostHeartbeatEnabled = true;
      sendMsg("ACK:" + id);
    } else {
      errorMsg(id + ":RUN_REJECTED");
    }
    return;
  }
  if (scriptRunning && motionKind != MOTION_RUN) {
    errorMsg("ARM_BUSY");
    return;
  }
  if (cmd.startsWith("SORT:ARM:") || cmd.startsWith("SORT:IR:")) {
    const bool useIR = cmd.startsWith("SORT:IR:");
    if (sortArmed || sysState != STATE_IDLE || scriptRunning) {
      errorMsg("SORT_BUSY");
      return;
    }
    if (!armPwmReady()) {
      errorMsg("ARM_PWM_NOT_READY");
      return;
    }
    if (!poseKnown()) {
      errorMsg("ARM_POSE_UNKNOWN");
      return;
    }
    uint16_t transit[SERVO_COUNT];
    if (!parsePose(cmd.substring(useIR ? 8 : 9), transit)) {
      errorMsg("SORT_TRANSIT");
      return;
    }
    for (uint8_t i = 0; i < SERVO_COUNT; i++) {
      if (currentAngles[i] != transit[i]) {
        errorMsg("SORT_TRANSIT");
        return;
      }
    }
    sortArmed = true;
    sortUsesIR = useIR;
    sortHeartbeatMs = millis();
    const bool occupied = useIR &&
        (sensorStable == SENSOR_ACTIVE_LEVEL || digitalRead(SENSOR_PIN) == SENSOR_ACTIVE_LEVEL);
    if (!occupied) startBelt();
    sendMsg("SORT:READY");
    if (occupied) holdForSort(true);
    return;
  }
  if (cmd == "SORT:HOLD") {
    if (sortArmed && sysState == STATE_DETECTING) return;
    if (!sortArmed || sysState != STATE_IDLE || belt.state == BELT_STOPPED) {
      errorMsg("SORT_BUSY");
      return;
    }
    if (sortUsesIR) {
      errorMsg("SORT_BUSY");
      return;
    }
    holdForSort(false);
    return;
  }
  if (cmd.startsWith("SORT:GUIDE:")) {
    const int first = 11;
    if (!sortArmed || !sortUsesIR || sysState != STATE_DETECTING || scriptRunning ||
        belt.state != BELT_STOPPED || cmd.indexOf(':', first) != first + 32) {
      stopSystem();
      errorMsg("VISION_SEQUENCE");
      return;
    }
    String token = cmd.substring(first, first + 32);
    // No servo is written until executeNextStep(), after validation.
    if (!parseRunCommand(cmd.substring(first + 33), true) ||
        !visualGate.start(token.c_str(), runningSequence, runningStepCount)) {
      stopSystem();
      errorMsg("VISION_SEQUENCE");
    }
    return;
  }
  if (cmd.startsWith("SORT:DECIDE:")) {
    const int first = 12;
    String token = cmd.substring(first, first + 32);
    String op = cmd.substring(first + 35);
    VisualGate::Decision action = op == "CLOSE" ? VisualGate::CLOSE :
        op == "PLUS" ? VisualGate::PLUS : op == "MINUS" ? VisualGate::MINUS :
        op == "BACK" ? VisualGate::BACK : VisualGate::INVALID;
    bool occupied = sensorStable == SENSOR_ACTIVE_LEVEL && digitalRead(SENSOR_PIN) == SENSOR_ACTIVE_LEVEL;
    if (!scriptRunning || !sortArmed || !sortUsesIR || currentStepIndex != 3 ||
        belt.state != BELT_STOPPED || cmd.length() <= first + 35 ||
        cmd[first + 32] != ':' || cmd[first + 34] != ':' ||
        !visualGate.decide(token.c_str(), cmd[first + 33] - '0', action, millis(),
                           occupied, runningSequence)) {
      stopSystem();
      errorMsg("VISION_DECISION");
      return;
    }
    if (action != VisualGate::CLOSE) {
      beginSequence(action == VisualGate::BACK ? 3 : 13, MOTION_RUN);
    }
    return;
  }
  if (cmd.startsWith("SORT:PICK:")) {
    if (!sortArmed || sysState != STATE_DETECTING || scriptRunning || belt.state != BELT_STOPPED) {
      errorMsg("SORT_NO_HELD_OBJECT");
      return;
    }
    parseRunCommand(cmd.substring(10), true);
    return;
  }
  if (sortArmed) {
    errorMsg("SORT_BUSY");
    return;
  }
  if (scriptRunning && cmd != "BELT:STOP" && cmd != "CONVEYOR:OFF") {
    errorMsg("RUN_BUSY");
    return;
  }

  if (cmd == "ARM:RELEASE") {
    if (belt.state != BELT_STOPPED) {
      errorMsg("ARM_BUSY");
      return;
    }
    if (releaseServos()) sendMsg("ARM:RELEASED");
    return;
  }

  if (cmd == "HOME") {
    if (scriptRunning || belt.state != BELT_STOPPED) {
      errorMsg("ARM_BUSY");
      return;
    }
    if (!armPwmReady()) {
      errorMsg("ARM_PWM_NOT_READY");
      return;
    }
    if (!homeSet) {
      errorMsg("ARM_HOME_NOT_SET");
      return;
    }
    startHome();
    return;
  }

  if (cmd == "GETHOME") {
    if (!homeSet) {
      errorMsg("ARM_HOME_NOT_SET");
      return;
    }
    String s = "HOME:";
    for (uint8_t i = 0; i < SERVO_COUNT; i++) {
      if (i > 0) s += ",";
      s += String(homeAngles[i]);
    }
    sendMsg(s);
    return;
  }

  if (cmd.startsWith("SETHOME:")) {
    String p = cmd.substring(8);
    int bar = p.indexOf('|');
    String anglesStr = (bar == -1) ? p : p.substring(0, bar);
    if (bar != -1) {
      homeDelayMs = (uint16_t)constrain(p.substring(bar + 1).toInt(), 0, 1000);
    }
    int cStart = 0;
    uint8_t idx = 0;
    uint16_t tmp[SERVO_COUNT];
    while (idx < SERVO_COUNT && cStart < (int)anglesStr.length()) {
      int comma = anglesStr.indexOf(',', cStart);
      String tok = (comma == -1) ? anglesStr.substring(cStart) : anglesStr.substring(cStart, comma);
      tmp[idx++] = (uint16_t)constrain(tok.toInt(), 0, 180);
      if (comma == -1) break;
      cStart = comma + 1;
    }
    if (idx == SERVO_COUNT) {
      for (uint8_t i = 0; i < SERVO_COUNT; i++) homeAngles[i] = tmp[i];
      homeSet = true;
      logMsg("HOME_UPDATED");
      return;
    }
    errorMsg("INVALID_HOME");
    return;
  }

  if (cmd == "GETMAP") {
    String s = "MAP:";
    for (uint8_t i = 0; i < SERVO_COUNT; i++) {
      if (i > 0) s += ",";
      s += String(pcaChannel[i]);
    }
    sendMsg(s);
    return;
  }

  if (cmd.startsWith("SERVO:")) {
    if (scriptRunning || belt.state != BELT_STOPPED) {
      errorMsg("ARM_BUSY");
      return;
    }
    if (!armPwmReady()) {
      errorMsg("ARM_PWM_NOT_READY");
      return;
    }
    int c1 = cmd.indexOf(':', 6);
    if (c1 == 7 && cmd[6] >= '0' && cmd[6] < '0' + SERVO_COUNT) {
      uint16_t angle;
      if (parseAngle(cmd.substring(c1 + 1), angle)) {
        for (uint8_t i = 0; i < SERVO_COUNT; i++) runningSequence[0][i] = currentAngles[i];
        runningSequence[0][cmd[6] - '0'] = angle;
        beginSequence(1, MOTION_SERVO, 1 << (cmd[6] - '0'));
        return;
      }
    }
    errorMsg("INVALID_SERVO");
    return;
  }

  if (cmd.startsWith("RUN:")) {
    if (scriptRunning) {
      errorMsg("RUN_BUSY");
      return;
    }
    parseRunCommand(cmd.substring(4));
    return;
  }

  if (cmd == "NO_DETECT") {
    if (millis() - sensorTriggerMs < BELT_HOLD_MIN_MS) {
      noDetectPending = true;
    } else {
      sysState = STATE_IDLE;
      startBelt();
      sendMsg(beltStatusString());
    }
    return;
  }

  if (cmd == "RELEASE_OBJECT") {
    noDetectPending = false;
    sysState = STATE_IDLE;
    startBelt();
    sendMsg(beltStatusString());
    return;
  }

  if (cmd == "BELT:START" || cmd == "CONVEYOR:ON") {
    startBelt();
    sendMsg(beltStatusString());
    return;
  }

  if (cmd == "BELT:STOP" || cmd == "CONVEYOR:OFF") {
    if (scriptRunning && motionKind == MOTION_RUN) stopSystem();
    else stopBelt();
    sendMsg(beltStatusString());
    return;
  }

  if (cmd.startsWith("BELT:DIR:")) {
    String dir = cmd.substring(9);
    dir.toUpperCase();
    bool wantFwd = (dir == "FWD");
    if (dir != "FWD" && dir != "REV") {
      errorMsg("INVALID_DIR");
      return;
    }
    if (belt.dirFwd != wantFwd) {
      unsigned long now = millis();
      if (belt.state != BELT_STOPPED && (now - belt.lastDirChangeMs < BTS_DIR_DEADTIME_MS)) {
        errorMsg("BELT_DIR_DEADTIME");
        return;
      }
      // Ngắt PWM về 0 trước khi đảo chiều để bảo vệ cầu H BTS7960 và hộp số
      if (belt.state != BELT_STOPPED) {
        beltWritePWM(0, 0);
        belt.currentDuty = 0;
        delay(BTS_DIR_DEADTIME_MS);
        belt.state = wantFwd ? BELT_RUN_FWD : BELT_RUN_REV;
      }
      belt.dirFwd = wantFwd;
      belt.lastDirChangeMs = millis();
    }
    logMsg("BELT_DIR=" + dir);
    return;
  }

  if (cmd.startsWith("BELT:SPEED:")) {
    int pct = constrain(cmd.substring(11).toInt(), 0, 100);
    belt.usePID = true;
    belt.targetRPM = (float)pct * 0.85f;
    belt.targetDuty = beltBaseDuty();
    sendMsg(beltStatusString());
    return;
  }

  if (cmd.startsWith("BELT:DUTY:")) {
    int duty = constrain(cmd.substring(10).toInt(), 0, BTS_PWM_MAX);
    belt.usePID = false;
    belt.targetDuty = (uint8_t)duty;
    sendMsg(beltStatusString());
    return;
  }

  if (cmd.startsWith("BELT:PID:")) {
    String p = cmd.substring(9);
    int c1 = p.indexOf(',');
    int c2 = p.indexOf(',', c1 + 1);
    if (c1 > 0 && c2 > c1) {
      belt.kp = p.substring(0, c1).toFloat();
      belt.ki = p.substring(c1 + 1, c2).toFloat();
      belt.kd = p.substring(c2 + 1).toFloat();
      belt.usePID = true;
      logMsg("PID_UPDATED");
      return;
    }
    errorMsg("INVALID_PID");
    return;
  }

  if (cmd.startsWith("SETPAUSE:")) {
    stepPauseMs = (uint16_t)constrain(cmd.substring(9).toInt(), 0, 2000);
    logMsg("PAUSE_UPDATED");
    return;
  }

  if (cmd.startsWith("SETSPEED:")) {
    int c1 = cmd.indexOf(':', 9);
    if (c1 > 9) {
      smoothSteps = (uint8_t)constrain(cmd.substring(9, c1).toInt(), 8, 90);
      smoothDelayMs = (uint8_t)constrain(cmd.substring(c1 + 1).toInt(), 15, 30);
      logMsg("SPEED_UPDATED");
      return;
    }
    errorMsg("INVALID_SPEED");
    return;
  }

  if (cmd.startsWith("SETMAP:")) {
    // Đổi kênh khi servo đang có xung sẽ để kênh cũ phát tiếp.
    for (uint8_t i = 0; i < SERVO_COUNT; i++) {
      if (outputOn[i]) {
        errorMsg("ARM_BUSY");
        return;
      }
    }
    String p = cmd.substring(7);
    int cStart = 0;
    uint8_t idx = 0;
    uint8_t tmp[SERVO_COUNT];
    while (idx < SERVO_COUNT && cStart < (int)p.length()) {
      int comma = p.indexOf(',', cStart);
      String tok = (comma == -1) ? p.substring(cStart) : p.substring(cStart, comma);
      int ch = tok.toInt();
      if (ch < 0 || ch > 15) {
        errorMsg("INVALID_MAP");
        return;
      }
      tmp[idx++] = (uint8_t)ch;
      if (comma == -1) break;
      cStart = comma + 1;
    }
    if (idx == SERVO_COUNT) {
      for (uint8_t i = 0; i < SERVO_COUNT; i++) pcaChannel[i] = tmp[i];
      logMsg("MAP_UPDATED");
      return;
    }
    errorMsg("INVALID_MAP");
    return;
  }

  errorMsg("UNKNOWN_CMD:" + cmd);
}

// ==================== 10. SETUP & LOOP ====================
void setup() {
  Serial.setRxBufferSize(1024);
  Serial.begin(115200);
  delay(300);

  pwmBusReady = Wire.begin(SDA_PIN, SCL_PIN, 100000UL);
  pwm.begin();
  pwm.setOscillatorFrequency(PCA_OSCILLATOR_HZ);
  pwm.setPWMFreq(SERVO_FREQ);
  delay(100);
  uint8_t mode = 0, prescale = 0;
  pwmConfigured = pwmBusReady &&
                 readPcaRegisters(PCA9685_MODE1, &mode, 1) &&
                 readPcaRegisters(PCA9685_PRESCALE, &prescale, 1) &&
                 pwmClockConfigured(mode, prescale);
  if (pwmConfigured) restoreHeldPose();
  if (!armPwmReady()) {
    errorMsg("ARM_PWM_NOT_READY");
  }

  setupBeltPWM();
  setupBeltEncoder();
  pinMode(SENSOR_PIN, INPUT_PULLUP);
  if (SENSOR2_PIN >= 0) pinMode(SENSOR2_PIN, INPUT_PULLUP);

  // Chờ lệnh bật để băng tải không tự chạy lại sau khi ESP32 reset.
  belt.lastRpmMs = millis();
  belt.lastPidMs = millis();
  belt.lastRampMs = millis();
  stopBelt();

  sendMsg("READY");
#if HOME_ON_BOOT
  if (armPwmReady()) startHome();
#endif
}

void loop() {
  unsigned long readStart = millis();
  while (Serial.available() && (millis() - readStart) < 50) {
    char c = (char)Serial.read();
    if (c == '\n') {
      if (!discardSerialLine) handleSerialCommand(serialBuf);
      serialBuf = "";
      discardSerialLine = false;
    } else if (c != '\r' && !discardSerialLine) {
      serialBuf += c;
      if (serialBuf.length() > MAX_UART_LINE) {
        errorMsg("CMD_TOO_LONG");
        serialBuf = "";
        discardSerialLine = true;
      }
    }
  }

  if (sortArmed && millis() - sortHeartbeatMs >= SORT_LINK_TIMEOUT_MS) {
    stopSystem();
    errorMsg("SORT_LINK_LOST");
  }
  if (hostHeartbeatEnabled && millis() - hostHeartbeatMs >= HOST_LINK_TIMEOUT_MS) {
    hostHeartbeatEnabled = false;
    stopSystem();
    errorMsg("LINK_LOST");
  }
  executeNextStep();
  checkSensor();
  checkSensor2();
  updateBelt();
}
