import test from "node:test";
import assert from "node:assert/strict";
import { setupControl } from "../src/control.js";

for (const [role, query] of [["admin", "slot=0&mode=box&lift_qr=fallback"], ["manager", "slot=0&mode=pick"]]) {
  test(role + " starts the same configuration checked by readiness", async t => {
    const elements = {};
    const el = id => elements[id] ??= { removeAttribute() {} };
    el("lens").value = "0";
    el("pickMode").value = "box";
    el("pickOptions").hidden = role !== "admin";
    const calls = [];
    globalThis.document = {
      body: { classList: { add() {}, remove() {} } }, getElementById: el, hidden: false,
    };
    globalThis.window = { scrollTo() {} };
    globalThis.confirm = () => true;
    const close = setupControl({
      async request(path) {
        calls.push(path);
        if (path.endsWith("/status")) return { online: true, belt: "STOPPED", cameras: [{active: true}] };
        return { ready: true };
      },
      async image() { return "mock"; },
    }, () => {});
    t.after(() => {
      close();
      delete globalThis.document;
      delete globalThis.window;
      delete globalThis.confirm;
    });
    el("operate").onclick();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(el("auto").disabled, false);
    await el("auto").onclick();
    assert.deepEqual(calls, ["/api/line/status", "/api/line/readiness?" + query, "/api/line/start?" + query]);
  });
}
