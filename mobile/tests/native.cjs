// Exercise the packaged UI with a simulated Capacitor bridge to the disposable station.
const assert = require("node:assert/strict");
const path = require("node:path");

module.exports = async function checkNative(browser, device, origin, temp) {
  const context = await browser.newContext({...device, ignoreHTTPSErrors:true});
  const page = await context.newPage();
  page.setDefaultTimeout(11000);
  const errors = [], writes = [];
  let offline = false;
  page.on("pageerror", error => errors.push(String(error)));
  await page.route("https://app.local/**", route => {
    const name = new URL(route.request().url()).pathname.slice(1) || "index.html";
    if (!["app.js","index.html","monitor.css","icon-192.png","icon-512.png"].includes(name)) return route.abort();
    return route.fulfill({path: path.join("mobile/dist",name)});
  });
  await page.exposeFunction("nativeHttp", async req => {
    assert.equal(new URL(req.url).origin, origin);
    if (offline) throw Error("offline");
    if (req.method !== "GET") writes.push(new URL(req.url).pathname);
    const response = await context.request.fetch(req.url,{method:req.method,headers:req.headers,
      data:req.dataType === "file" ? Buffer.from(req.data,"base64") : req.data,maxRedirects:0});
    const data = response.headers()["content-type"]?.includes("image/jpeg") ?
      (await response.body()).toString("base64") : await response.json();
    return { data, status:response.status() };
  });
  await page.addInitScript(() => {
    window.androidBridge = {};
    window.Capacitor = {
      PluginHeaders: [
        {name:"CapacitorHttp",methods:[{name:"request",rtype:"promise"}]},
        {name:"App",methods:[{name:"addListener",rtype:"callback"}]},
        {name:"LocalNotifications",methods:[{name:"requestPermissions",rtype:"promise"}]},
      ],
      nativePromise: (name,method,req) => name === "CapacitorHttp" ? window.nativeHttp(req) : Promise.resolve({display:"granted"}),
      nativeCallback: () => "1",
    };
  });
  try {
    await page.goto("https://app.local/");
    assert.ok(await page.isDisabled("#stationName"));
    await page.fill("#stationUrl", "http://127.0.0.1:8099");
    await page.click("#connect");
    await page.waitForSelector("#pairResult.error:has-text('HTTPS')");
    await page.setInputFiles("#qrFile", path.join(temp,"pair.png"));
    await page.waitForSelector("#pairResult.ok");
    assert.equal(await page.inputValue("#stationUrl"),origin);
    await page.click("#connect");
    async function signIn(name) {
      await page.fill("#username",name);
      await page.fill("#password","test-password-only");
      await page.click("#credentials button");
      await page.waitForSelector("#report");
    }
    await signIn("operator");
    assert.equal(await page.textContent("#total"),"12");
    const shares = await page.locator(".zones button").evaluateAll(tiles =>
      tiles.map(tile => parseFloat(tile.style.getPropertyValue("--share"))));
    assert.deepEqual(shares.map(percent => Math.round(percent * 12 / 100)), [3, 3, 4, 2]);
    await page.click("#theme");
    await page.click("#accountToggle");
    await page.click("#alerts");
    await page.waitForSelector("#alerts:has-text('Tắt')");
    await page.click("#accountToggle");
    await page.click("#watchTab");
    await page.waitForSelector("#watchFrame");
    await page.waitForFunction(() => document.getElementById("watchFrame").naturalWidth > 0);
    assert.match(await page.textContent("#watchLatest"), /^2601/);
    await page.screenshot({path: path.join(temp, "watch.png")});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    await page.click("#watchZoom");
    await page.screenshot({path: path.join(temp, "watch-full.png")});
    await page.click("#watchZoom");
    await page.click("[data-camera='1']");
    await page.waitForSelector("#watchNote:not(:empty)");
    assert.equal(await page.isVisible("#watchFrame"),false);
    await page.click("[data-camera='0']");
    await page.waitForSelector("#watchFrame");
    offline = true;
    await page.waitForSelector("#lost");
    assert.equal(await page.isVisible("#watchFrame"),false);
    offline = false;
    await page.waitForSelector("#watchFrame");
    assert.deepEqual(writes, ["/mobile/login"]);
    await page.click("#homeTab");
    await page.click("#operate");
    await page.waitForSelector("#frame");
    await page.waitForFunction(() => document.getElementById("frame").naturalWidth > 0);
    assert.equal(await page.isVisible("#consoleLink"),false);
    await page.click("#stopNow");
    await page.waitForSelector("#stopResult:has-text('Đã gửi')");
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    offline = true;
    await page.waitForSelector("#lost");
    assert.equal(await page.isVisible("#operations"), false);
    offline = false;
    await page.waitForSelector("#report");
    assert.equal(writes.filter(x => x === "/api/system/estop").length,1);
    await page.click("#errorTab");
    await page.locator("#records button").first().click();
    await page.waitForSelector("#photo");
    await page.click("#logout");
    await page.reload();
    await signIn("viewer");
    assert.equal(await page.isVisible("#operate"),false);
    await page.click("#watchTab");
    await page.waitForFunction(() => document.getElementById("watchFrame").naturalWidth > 0);
    assert.equal(await page.textContent("#watchMode"),"Đang quét");
    await page.click("#logout");
    await signIn("owner");
    await page.click("#operate");
    await page.waitForSelector("#consoleLink");
    await page.click("#exitControl");
    await page.click("#logout");
    await page.waitForSelector("#login");
    await page.click("#stationName");
    await page.waitForSelector("#pairing");
    assert.equal(await page.evaluate(() => localStorage.getItem("station")),null);
    assert.deepEqual(errors,[]);
  } catch (error) {
    console.error(errors, (await page.locator("body").innerText()).slice(0,280));
    throw error;
  } finally { await context.close(); }
};
