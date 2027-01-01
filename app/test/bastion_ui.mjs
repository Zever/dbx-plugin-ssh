// Run after pnpm install in frontend, with playwright-core and Chrome available.
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";
import { createServer } from "../../frontend/node_modules/vite/dist/node/index.js";

const frontend = fileURLToPath(new URL("../../frontend/", import.meta.url));
process.chdir(frontend);
const server = await createServer({ root: frontend, server: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
let browser;
try {
  await server.listen();
  const url = server.resolvedUrls.local[0];
  browser = await chromium.launch({ channel: "chrome", headless: true });
  for (const scenario of ["open", "attach", "home", "normal"]) {
    const page = await browser.newPage({ viewport: { width: 1500, height: 900 } });
    page.setDefaultTimeout(12000);
    page.on("response", r => { if (r.status() >= 400) console.error(r.status(),r.url().slice(0,140)); });
    page.on("pageerror", e => console.error(e.message.slice(0, 200)));
    await page.addInitScript((scenario) => {
      window.calls = [];
      Object.defineProperty(window, "dbxPlugin", {
        configurable: true,
        set(api) {
          const subscribe = api.onEvent;
          const listeners = new Set();
          window.closedWorkbench = false;
          api.closeWorkbench = () => { window.closedWorkbench = true; };
          api.onEvent = handler => {
            listeners.add(handler);
            return subscribe.call(api, handler);
          };
          window.closeRemoteShell = () => {
            for (const handler of listeners) handler({ method: "ssh/session/state", params: {
              sessionId: "visual-session", state: "disconnected", reason: "remote-exit",
            } });
          };
          const invoke = api.invoke;
          api.invoke = async function (method, params, opts) {
            window.calls.push([method, params?.path || ""]);
            const result = await invoke.call(this, method, params, opts);
            if (["ssh/session/open", "ssh/session/attach"].includes(method) && scenario !== "normal") {
              return { ...result, bastionMode: true, bastionSftpDirectory: scenario === "home" ? "" : "/site files", directoryTrackingSupported: false };
            }
            return result;
          };
          Object.defineProperty(window, "dbxPlugin", { value: api, configurable: true, writable: true });
        },
      });
    }, scenario);
    const fresh = scenario === "attach" ? "" : "&fresh=1";
    await page.goto(url + "mock.html?render=dom&rw=1" + fresh, {waitUntil:"commit", timeout:30000});
    await page.waitForFunction(() => window.calls.some(([name]) => ["ssh/session/attach", "ssh/session/open"].includes(name)), undefined, {timeout:48000});
    await page.waitForTimeout(950);
    // The bookmarks and transfer queue are local metadata, not SFTP traffic.
    const calls = () => page.evaluate(() => window.calls.filter(([m]) => /^(sftp\/(home|list|stat|read|diskUsage)|ssh\/(exec$|metrics$|terminal\/directoryTracking|session\/(open|attach)))/.test(m)));
    const startup = await calls();
    console.log(scenario, JSON.stringify(startup).slice(0, 360));
    // The upstream split picker must survive the adjacent monitor visibility guard.
    const monitor = page.locator('button[title="Server monitor"]');
    assert.equal(await monitor.count(), scenario === "normal" ? 1 : 0);
    const split = page.locator('button[title="Split panes"]:visible').first();
    await split.click();
    await page.locator(".split-menu-popover:visible").waitFor();
    await page.keyboard.press("Escape");
    await page.locator(".split-menu-popover:visible").waitFor({ state: "hidden" });
    // Renaming is local to the tab. Only ordinary sessions may reuse a login.
    await page.locator('button[title="Sessions"]:visible').first().click();
    const menu = page.locator(".session-menu-popover:visible");
    await menu.getByRole("button", { name: "Rename session", exact: true }).waitFor();
    for (const name of ["Duplicate session (reuse login)", "Command session (reuse login)"]) {
      assert.equal(await menu.getByRole("button", { name, exact: true }).count(), scenario === "normal" ? 1 : 0);
    }
    await page.keyboard.press("Escape");
    await menu.waitFor({ state: "hidden" });
    if (scenario === "normal") {
      assert(startup.some(([method]) => method === "sftp/list"));
      assert(startup.some(([method]) => method === "ssh/exec"));
    } else {
      assert.deepEqual(startup.map(c => c[0]), [scenario === "attach" ? "ssh/session/attach" : "ssh/session/open"]);
      const button = page.locator('button[title="Open SFTP panel"]:visible').first();
      await button.click();
      await page.waitForFunction(() => window.calls.some(([name]) => name === "sftp/list"));
      await page.waitForTimeout(350);
      const requests = await calls();
      const listings = requests.filter(([m]) => m === "sftp/list");
      assert.equal(listings[0][1], scenario === "home" ? "/home/demo" : "/site files");
      assert(!requests.some(([m]) => ["ssh/exec", "sftp/diskUsage", "ssh/metrics"].includes(m)));
    }
    await page.evaluate(() => window.closeRemoteShell());
    assert.equal(await page.evaluate(() => window.closedWorkbench), scenario === "normal", "bastion tab must stay visible after EOF");
    await page.close();
  }
  console.log("DBX workbench bastion/ordinary sessions OK");
} finally {
  await browser?.close();
  await server.close();
}
