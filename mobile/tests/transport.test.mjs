import test from "node:test";
import assert from "node:assert/strict";
import { stationOrigin, stationTransport } from "../src/transport.js";

test("only HTTPS station URLs with no credentials, query or fragment", () => {
  assert.equal(stationOrigin("https://192.168.1.5:8099/mobile/"), "https://192.168.1.5:8099");
  for (const input of ["bad", "http://station", "https://station/console", "https://name:pass@station",
    "https://station/?redirect=x", "https://station/#token", "file:///mobile/"]) {
    assert.throws(() => stationOrigin(input));
  }
});

test("credentials stay with this station, never follow redirects or survive logout", async () => {
  const calls = [];
  const client = stationTransport("https://station", { async request(req) {
    calls.push(req);
    return { status: 200, data: req.url.endsWith("/login") ? { token:"tmp", user:{role:"manager"} } : { ok:true } };
  }});
  await assert.rejects(client.request("/mobile/me"), {status:401});
  await client.request("/mobile/login", {method:"POST", body:'{"name":"test"}'});
  assert.equal(calls[0].disableRedirects, true);
  assert.deepEqual(calls[0].data, {name:"test"});
  await assert.rejects(client.request("https://other/api/line/status"));
  await client.request("/mobile/status");
  assert.equal(calls[1].headers.Authorization, "Bearer tmp");
  await client.request("/mobile/logout", {method:"POST"});
  await assert.rejects(client.request("/mobile/status"), {status:401});
  assert.equal(calls.length,3);
});

test("no automatic retry on command failure, no late login after clearing", async () => {
  let done, calls = 0;
  const client = stationTransport("https://station", { request() {
    calls++;
    return new Promise(resolve => { done = resolve; });
  }});
  const result = client.request("/mobile/login");
  client.clear();
  done({ status:200, data:{ token:"stale",user:{role:"admin"} } });
  await assert.rejects(result);
  await assert.rejects(client.request("/api/line/start"), {status:401});
  const current = client.request("/mobile/login");
  done({ status:200, data:{ token:"temp",user:{role:"manager"} } });
  await current;
  const command = client.request("/api/line/start",{method:"POST"});
  done({ status:409, data:{detail:"Chưa sẵn sàng"} });
  await assert.rejects(command, {status:409});
  assert.equal(calls,3);
});
