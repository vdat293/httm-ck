// Run with c++ -std=c++11 firmware/tests/visual_gate.cpp -o /tmp/test-gate && /tmp/test-gate
#include "../smart_logistics_esp32/VisualGate.h"
#include <cassert>

static const char token[] = "1234567890abcdef1234567890abcdef";
static uint16_t poses[13][6] = {
    {83,45,60,103,90,63}, {83,5,9,129,90,63}, {83,1,4,131,90,63},
    {83,1,4,131,90,96}, {83,5,9,129,90,96}, {83,45,60,103,90,96},
    {}, {}, {}, {}, {}, {}, {77,77,100,78,90,90}
};
int main() {
    VisualGate g;
    assert(!g.start("x", poses, 13));
    assert(!g.start(token, poses, 10));
    poses[2][5] = 96;
    assert(!g.start(token, poses, 13));
    poses[2][5] = 63;
    assert(g.start(token, poses, 13));
    assert(!g.hold(2, 100) && !g.decide(token, 0, g.CLOSE, 200, true, poses));
    assert(g.hold(3, 100) && !g.hold(3, 120));
    assert(!g.decide(token, 0, g.CLOSE, 200, true, poses));
    assert(!g.decide("stale", 0, g.CLOSE, 300, true, poses));
    assert(!g.decide(token, 0, g.CLOSE, 300, false, poses));
    assert(!g.decide(token, 0, g.INVALID, 300, true, poses));
    assert(!g.decide(token, 0, g.CLOSE, 3100, true, poses));
    g.reset();
    assert(!g.decide(token, 0, g.CLOSE, 400, true, poses));
    assert(g.start(token, poses, 13));
    assert(g.hold(3, 0xffffff00u));
    assert(g.expired(3000) && !g.expired(100));
    assert(g.decide(token, 0, g.MINUS, 100, true, poses));
    assert(poses[0][0] == 83 && poses[0][1] == 5 && poses[0][5] == 63);
    for (int i=1; i<=5; ++i) assert(poses[i][0]==82);
    assert(g.hold(3, 500));
    assert(!g.decide(token, 0, g.CLOSE, 700, true, poses));
    assert(!g.decide(token, 1, g.PLUS, 700, true, poses));
    assert(g.decide(token, 1, g.CLOSE, 700, true, poses));
    assert(!g.hold(3, 750) && g.phase == g.CLOSING);
    assert(!g.decide(token, 1, g.CLOSE, 800, true, poses));
    assert(!g.start(token, poses, 13));
    assert(!g.decide(token, 1, g.BACK, 1000, true, poses));
    g.phase = g.WAITING;
    assert(g.decide(token, 1, g.BACK, 1000, false, poses));
    assert(g.phase == g.RETURNING && !g.hold(3, 1100));
    assert(poses[0][5] == 63 && poses[1][5] == 63 && poses[1][0] == 82);
    assert(memcmp(poses[2], poses[12], sizeof(poses[2])) == 0);
}
