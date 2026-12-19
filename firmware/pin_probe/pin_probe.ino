/*
 * pin_probe.ino - Sketch chẩn đoán đấu dây cho ESP32-S3 (không điều khiển servo/băng tải).
 *
 *  - Quét I2C chỉ trên hai cặp (SDA 8, SCL 9) và (SDA 10, SCL 11).
 *  - Nếu có thiết bị ở 0x40: chỉ ĐỌC thanh ghi PCA9685, không ghi cấu hình hay PWM.
 *  - Đọc GPIO 5, 6 (encoder), 19 và 20 (hai cảm biến) ở chế độ INPUT; lúc khởi động có thử pull-up/pull-down yếu.
 *  - Không cấu hình chân nào khác. GPIO 2, 4 (BTS7960) và 7 giữ trạng thái sau reset.
 */
#include <Arduino.h>
#include <Wire.h>

struct BusPair { uint8_t sda, scl; const char *name; };
const BusPair PAIRS[] = {{8, 9, "BLACK"}, {10, 11, "WHITE"}};

const uint8_t PINS[] = {5, 6, 19, 20};
const uint8_t PIN_COUNT = sizeof(PINS);
volatile uint32_t edges[PIN_COUNT];
uint32_t lastEdges[PIN_COUNT];
int lastLevel[PIN_COUNT];
uint32_t lastReadMs = 0, lastRateMs = 0, lastScanMs = 0;

void IRAM_ATTR onEdge(void *arg) { edges[(uint32_t)arg]++; }

bool readRegs(uint8_t reg, uint8_t *out, uint8_t n) {
  Wire.beginTransmission(0x40);
  Wire.write(reg);
  if (Wire.endTransmission(true) != 0) return false;
  if (Wire.requestFrom((uint8_t)0x40, n) != n) return false;
  for (uint8_t i = 0; i < n; i++) out[i] = Wire.read();
  return true;
}

void dumpPca() {
  uint8_t m[2], pre, b[4];  // đọc từng byte, không phụ thuộc bit auto-increment
  if (!readRegs(0x00, &m[0], 1) || !readRegs(0x01, &m[1], 1) || !readRegs(0xFE, &pre, 1)) {
    Serial.println("  PCA: register read failed");
    return;
  }
  Serial.printf("  PCA: MODE1=0x%02X MODE2=0x%02X PRESCALE=%u\n", m[0], m[1], pre);
  for (uint8_t ch = 0; ch < 16; ch++) {
    bool ok = true;
    for (uint8_t i = 0; i < 4; i++) ok = ok && readRegs(0x06 + 4 * ch + i, &b[i], 1);
    if (ok) Serial.printf("  PCA: ch%u on=%u off=%u fulloff=%u\n", ch,
                          b[0] | ((b[1] & 0x0F) << 8), b[2] | ((b[3] & 0x0F) << 8), (b[3] >> 4) & 1);
    else Serial.printf("  PCA: ch%u read failed\n", ch);
  }
}

void scanPair(const BusPair &p, bool dump) {
  pinMode(p.sda, INPUT);
  pinMode(p.scl, INPUT);
  delay(5);
  Serial.printf("I2C %s SDA=%u SCL=%u idle(no pull): sda=%d scl=%d\n", p.name, p.sda, p.scl,
                digitalRead(p.sda), digitalRead(p.scl));
  if (!Wire.begin(p.sda, p.scl, 100000UL)) {
    Serial.println("  Wire.begin failed");
    return;
  }
  Wire.setTimeOut(20);
  uint8_t found = 0;
  bool pca = false;
  for (uint8_t a = 0x03; a <= 0x77; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission(true) == 0) {
      Serial.printf("  ACK 0x%02X\n", a);
      found++;
      if (a == 0x40) pca = true;
    }
  }
  Serial.printf("  devices=%u pca9685_0x40=%d\n", found, pca);
  if (pca && dump) dumpPca();
  Wire.end();
  pinMode(p.sda, INPUT);
  pinMode(p.scl, INPUT);
}

// Kéo yếu lên/xuống (~45k) để phân biệt chân thả nổi với chân có mạch ngoài giữ mức.
// Không thử GPIO 2, 4 (BTS7960) và 36 (servo gạt): kéo mức ở đó có thể gây chuyển động.
void pullTest(uint8_t pin) {
  int high[2];
  const uint8_t modes[2] = {INPUT_PULLUP, INPUT_PULLDOWN};
  for (uint8_t m = 0; m < 2; m++) {
    pinMode(pin, modes[m]);
    delay(20);
    high[m] = 0;
    for (uint8_t i = 0; i < 100; i++) { high[m] += digitalRead(pin); delayMicroseconds(300); }
  }
  pinMode(pin, INPUT);
  const char *r = (high[0] > 95 && high[1] < 5) ? "FLOATING_OR_WEAK"
                : (high[0] > 95 && high[1] > 95) ? "HELD_HIGH"
                : (high[0] < 5 && high[1] < 5) ? "HELD_LOW" : "UNSTABLE";
  Serial.printf("PULL GPIO%u up=%d%% down=%d%% -> %s\n", pin, high[0], high[1], r);
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.printf("\nPIN_PROBE chip=%s rev=%u flash=%u psram=%u reset=%d\n", ESP.getChipModel(),
                ESP.getChipRevision(), ESP.getFlashChipSize(), ESP.getPsramSize(), esp_reset_reason());
  const uint8_t pullPins[] = {5, 6, 8, 9, 10, 11, 19, 20};
  for (uint8_t round = 0; round < 3; round++) {
    for (uint8_t pin : pullPins) pullTest(pin);
  }
  for (uint32_t i = 0; i < PIN_COUNT; i++) {
    pinMode(PINS[i], INPUT);
    lastLevel[i] = digitalRead(PINS[i]);
    Serial.printf("INIT GPIO%u=%d\n", PINS[i], lastLevel[i]);
    attachInterruptArg(PINS[i], onEdge, (void *)i, CHANGE);
  }
  for (const BusPair &p : PAIRS) scanPair(p, true);
  Serial.println("PROBE_READY");
}

void loop() {
  const uint32_t now = millis();
  if (now - lastReadMs >= 200) {
    lastReadMs = now;
    for (uint8_t i = 0; i < PIN_COUNT; i++) {
      const int v = digitalRead(PINS[i]);
      if (v != lastLevel[i]) Serial.printf("[%lu] GPIO%u %d->%d\n", (unsigned long)now, PINS[i], lastLevel[i], v);
      lastLevel[i] = v;
    }
  }
  if (now - lastRateMs >= 1000) {
    lastRateMs = now;
    for (uint8_t i = 0; i < PIN_COUNT; i++) {
      const uint32_t e = edges[i];
      if (e != lastEdges[i]) Serial.printf("[%lu] GPIO%u edges/s=%lu\n", (unsigned long)now, PINS[i], (unsigned long)(e - lastEdges[i]));
      lastEdges[i] = e;
    }
  }
  if (now - lastScanMs >= 15000) {  // quét lại để bắt trường hợp dây lỏng / cấp nguồn sau
    lastScanMs = now;
    Serial.printf("[%lu] RESCAN levels 5=%d 6=%d 19=%d 20=%d\n", (unsigned long)now, digitalRead(5), digitalRead(6), digitalRead(19), digitalRead(20));
    for (const BusPair &p : PAIRS) scanPair(p, false);
  }
}
