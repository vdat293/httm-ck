#pragma once
#include <stdint.h>
#include <string.h>

// Optional 13-step path for the black gripper. Index 2 is down and open.
// The host can release this barrier only for the current attempt and pass.
struct VisualGate {
  enum Phase { OFF, DESCENDING, WAITING, CLOSING, RETURNING };
  enum Decision { INVALID, CLOSE, MINUS, PLUS, BACK };
  Phase phase = OFF;
  char id[33] = {};
  uint8_t pass = 0;
  uint32_t since = 0;
  static constexpr uint32_t timeoutMs = 3000;

  void reset() { phase = OFF; id[0] = 0; pass = 0; }

  bool start(const char *token, const uint16_t path[][6], int count) {
    if (phase != OFF || count != 13 || strlen(token) != 32) return false;
    for (int i = 0; i < 32; ++i) {
      char c = token[i];
      if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
    }
    for (int i = 0; i < 6; ++i) {
      if (path[i][0] != path[2][0] || path[i][4] != 90 ||
          path[i][5] != (i < 3 ? 63 : 96)) return false;
    }
    for (int j = 0; j < 5; ++j) {
      if (path[2][j] != path[3][j] || path[1][j] != path[4][j] ||
          path[0][j] != path[5][j]) return false;
    }
    if (memcmp(path[1], path[2], 5 * sizeof(uint16_t)) == 0) return false;
    memcpy(id, token, sizeof id);
    pass = 0;
    phase = DESCENDING;
    return true;
  }

  bool hold(uint8_t step, uint32_t now) {
    if (phase != DESCENDING || step != 3) return false;
    phase = WAITING;
    since = now;
    return true;
  }

  bool expired(uint32_t now) const {
    return phase == WAITING && now - since >= timeoutMs;
  }

  // A trim first retracts with the fingers open, turns at the approach
  // height, then descends again. No lateral sweep at gripping height.
  bool decide(const char *token, uint8_t round, Decision action, uint32_t now,
              bool occupied, uint16_t path[][6]) {
    if (phase != WAITING || expired(now) || now - since < 120 ||
        round != pass || strcmp(id, token) != 0) return false;
    if (action == BACK) {
      memcpy(path[0], path[1], 6*sizeof(uint16_t));
      memcpy(path[1], path[5], 6*sizeof(uint16_t));
      path[1][5] = 63;
      memcpy(path[2], path[12], 6*sizeof(uint16_t));
      phase = RETURNING;
      return true;
    }
    if (!occupied) return false;
    if (action == CLOSE) {
      phase = CLOSING;
      return true;
    }
    if (pass != 0 || (action != MINUS && action != PLUS)) return false;
    int yaw = int(path[2][0]) + (action == PLUS ? 1 : -1);
    if (yaw < 0 || yaw > 180) return false;
    memcpy(path[0], path[1], 6*sizeof(uint16_t));
    for (int i = 1; i <= 5; ++i) path[i][0] = yaw;
    ++pass;
    phase = DESCENDING;
    return true;
  }
};
