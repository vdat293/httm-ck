// Run from the project root with Playwright, WebKit and Chrome installed.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { mkdtempSync, readFileSync } = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const { chromium, webkit, devices } = require("playwright");
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

async function check(engine, device, index) {
  const temp = mkdtempSync(path.join(os.tmpdir(),"httm-mobile-"));
  const port = 18591 + index;
  const origin = "https://127.0.0.1:" + port;
  const server = spawn(process.env.TEST_PYTHON || "python3.11.exe",
    ["-B","-m","mobile.tests.mock_station",temp,String(port)],{stdio:"inherit",windowsHide:true});
  let browser;
  try {
    browser = await engine.launch(engine === chromium ? {channel:"chrome"} : {});
    const context = await browser.newContext({...devices[device],ignoreHTTPSErrors:true});
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on("pageerror", e => errors.push(String(e)));
    const checkWidth = async () => assert.ok(await page.evaluate(() =>
      document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    for (let n=0; n<100; n++) {
      if (server.exitCode !== null) throw Error("Mock station exited");
      try {
        if ((await context.request.get(origin+"/mobile/")).ok()) break;
      } catch {}
      await wait(250);
    }
    await page.goto(origin+"/mobile/");
    await require("./native.cjs")(browser, devices[device], origin, temp);
    const login = async username => {
      await page.fill("#username",username);
      await page.fill("#password","test-password-only");
      await page.click("#credentials button");
      await page.waitForSelector("#report");
    };
    await login("operator");
    await page.click("#accountToggle");
    assert.equal(await page.isVisible("#adminForm"),false);
    await page.click("#accountToggle");
    await page.click("#operate");
    await page.waitForSelector(".profile:has-text('Quản lý')");
    assert.equal(await page.locator(".station nav a").count(),1);
    assert.equal(await page.isVisible("#exportBtn"),false);
    await page.click("#stop");
    await page.waitForSelector("#estopMsg:has-text('Đã gửi')");
    await checkWidth();
    await page.click("a.profile");
    await page.waitForURL(origin+"/account");
    await page.waitForSelector(".account table");
    await page.goto(origin+"/mobile/");
    await page.waitForSelector("#report");
    assert.equal(await page.textContent("#total"),"12");
    assert.deepEqual(await page.locator(".zones b").allTextContents(),["3","3","4","2"]);
    await checkWidth();
    await page.click("#watchTab");
    await page.waitForSelector("#watchFrame");
    await page.waitForFunction(() => document.getElementById("watchFrame").naturalWidth > 0);
    assert.match(await page.textContent("#watchLatest"), /^2601/);
    await checkWidth();
    await page.click("#homeTab");
    await page.click("[data-zone=ERROR]");
    assert.equal(await page.locator("#recent li").count(),2);
    await context.setOffline(true);
    await page.waitForSelector("#report",{state:"hidden"});
    await context.setOffline(false);
    await page.waitForSelector("#report");
    await page.evaluate(()=>window.dispatchEvent(new Event("pagehide")));
    assert.equal(await page.isVisible("#report"),false);
    await page.evaluate(()=>window.dispatchEvent(new Event("pageshow")));
    await page.waitForSelector("#report");
    await page.click("#errorTab");
    await page.waitForSelector("#records button");
    await checkWidth();
    await page.locator("#records button").first().click();
    await page.waitForSelector("#photo");
    await page.waitForFunction(()=>document.getElementById("photo").naturalWidth>0);
    await checkWidth();
    if (engine === chromium) {
      await page.evaluate(async data => {
        const image = new Image();
        image.src = "data:image/png;base64," + data;
        await image.decode();
        const canvas = document.createElement("canvas");
        canvas.width = image.width;
        canvas.height = image.height;
        navigator.mediaDevices.getUserMedia = async () => {
          const stream = canvas.captureStream(10);
          const interval = setInterval(() => {
            if (!stream.active) clearInterval(interval);
            else canvas.getContext("2d").drawImage(image, 0, 0);
          },80);
          return stream;
        };
      }, readFileSync("qr/260101.png","base64"));
      await page.click("#openCamera");
      await page.waitForFunction(()=>document.querySelector("#video").readyState>=2);
      await page.click("#capture");
      await page.waitForFunction(()=>document.getElementById("zone").value==="BAC");
      assert.equal(await page.inputValue("#code"),"260101");
      assert.equal(await page.isVisible("#finder"),false);
    }
    await page.setInputFiles("#file","qr/260104.png");
    await page.waitForFunction(()=>document.getElementById("zone").value==="TRUNG");
    assert.equal(await page.inputValue("#code"),"260104");
    await page.click("#save");
    await page.waitForSelector("#audit h3");
    await page.click("#historyTab");
    await page.fill("#query","260104");
    await page.click("#filters .primary");
    await page.waitForFunction(()=>document.querySelectorAll("#records li").length===2);
    await page.click("#errorTab");
    await page.locator("#records button").first().click();
    await page.selectOption("#zone","NAM");
    await page.click("#save");
    await page.waitForSelector("#audit h3");
    await page.click("#logout");
    await login("viewer");
    assert.equal(await page.isVisible("#operate"),false);
    await page.click("#historyTab");
    await page.locator("#records button").first().click();
    await page.waitForSelector("#facts");
    assert.equal(await page.isVisible("#photo"),false);
    assert.equal(await page.isVisible("#resolution"),false);
    await page.click("#accountToggle");
    await page.fill("#oldSecret","test-password-only");
    await page.fill("#newSecret","new-test-password");
    await page.fill("#confirmSecret","new-test-password");
    await page.click("#passwordForm button");
    await page.waitForSelector("#credentials");
    await login("owner");
    await page.click("#accountToggle");
    await page.waitForSelector("#adminForm");
    assert.equal(await page.locator("#directory option").count(),4);
    await checkWidth();
    await page.selectOption("#directory","viewer");
    await page.selectOption("#role","disabled");
    page.once("dialog", dialog => dialog.accept());
    await page.click("#adminForm button");
    await page.waitForSelector("#accountResult:has-text('Đã cập nhật')");
    assert.match(await page.textContent("#directory option[value=viewer]"),/Đã khóa/);
    await page.click("#operate");
    await page.waitForSelector("#exportBtn");
    assert.equal(await page.locator(".station nav a").count(),6);
    await checkWidth();
    await page.click("a.profile");
    await page.waitForURL(origin+"/account");
    await page.click(".account aside form button");
    await page.waitForURL(origin+"/login");
    await page.goto(origin+"/mobile/");
    await page.waitForSelector("#credentials");
    await page.reload();
    await page.waitForSelector("#credentials");
    assert.deepEqual(errors,[]);
    console.log(device,"OK");
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
}
(async()=>{
  for(const [index, [engine,device]] of [[chromium,"Pixel 7"],[webkit,"iPhone 13"]].entries()) {
    try { await check(engine,device,index); }
    catch(error) {console.error(device,error);process.exitCode=1;}
  }
})();
