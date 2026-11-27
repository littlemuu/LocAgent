/* Optional offline screenshots. Chrome DevTools uses process pipes, no listening port. */
"use strict";
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {spawn} = require("node:child_process");
const {pathToFileURL} = require("node:url");

const [runs, sid, destination] = process.argv.slice(2);
if (!destination) throw new Error("Usage: node screenshot_resume.cjs RUNS SESSION_ID OUTPUT_DIR");
const evidence = JSON.parse(fs.readFileSync(path.join(runs, sid, "verification.json")));
const profile = fs.mkdtempSync(path.join(os.tmpdir(), "locagent-resume-browser-"));
const chrome = process.env.CHROME_BIN || (process.platform === "darwin" ?
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" : "google-chrome");
const browser = spawn(chrome, ["--headless","--disable-background-networking","--disable-sync",
  "--disable-extensions","--disable-component-update","--host-resolver-rules=MAP * ~NOTFOUND",
  "--no-first-run","--hide-scrollbars","--remote-debugging-pipe","--user-data-dir="+profile],
  {stdio:["ignore","ignore","ignore","pipe","pipe"]});
let sequence = 0, buffer = "";
const waiting = new Map();
browser.stdio[4].setEncoding("utf8");
browser.stdio[4].on("data", chunk => {
  buffer += chunk;
  let end;
  while ((end = buffer.indexOf("\0")) !== -1) {
    const message = JSON.parse(buffer.slice(0,end));
    buffer = buffer.slice(end+1);
    if (waiting.has(message.id)) {
      waiting.get(message.id)(message);
      waiting.delete(message.id);
    }
  }
});
function send(method, params={}, sessionId) {
  return new Promise((resolve,reject) => {
    const id = ++sequence;
    waiting.set(id, m => m.error ? reject(new Error(m.error.message)) : resolve(m.result));
    browser.stdio[3].write(JSON.stringify({id, method, params, sessionId})+"\0");
  });
}
const timer = setTimeout(() => { browser.kill(); process.exit(1); },45000);
browser.on("close", () => fs.rmSync(profile, {recursive:true,force:true}));
(async () => {
  fs.mkdirSync(destination,{recursive:true});
  const {targetId} = await send("Target.createTarget",{url:"about:blank"});
  const {sessionId} = await send("Target.attachToTarget",{targetId,flatten:true});
  const call = (m,p) => send(m,p,sessionId);
  async function evaluate(expression) {
    const result = await call("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true});
    if (result.exceptionDetails) throw new Error("Viewer evaluation failed");
    return result.result.value;
  }
  async function navigate(file, expected) {
    const url = pathToFileURL(path.resolve(file)).href+"#session/"+encodeURIComponent(sid)+"/"+evidence.interrupted_step;
    await call("Page.navigate",{url});
    for (let n=0;n<100;n++) {
      if (await evaluate("location.href==="+JSON.stringify(url)+" && ("+expected+")")) return;
      await new Promise(resolve=>setTimeout(resolve,80));
    }
    throw new Error("Expected recovery evidence is missing from viewer");
  }
  async function capture(filename) {
    await evaluate("document.fonts.ready.then(()=>true)");
    const {data} = await call("Page.captureScreenshot",{format:"png"});
    fs.writeFileSync(path.join(destination,filename),Buffer.from(data,"base64"));
  }
  await call("Emulation.setDeviceMetricsOverride",{width:1440,height:1040,deviceScaleFactor:1,mobile:false});
  await navigate(path.join(runs,sid,"interrupted.html"),"document.querySelector('.roundtitle')?.textContent.includes('SIGINT')");
  await capture("interrupt.png");
  await navigate(path.join(runs,"session-viewer","index.html"),"document.querySelector('.recovery')?.textContent.includes("+JSON.stringify(evidence.reused_receipt_id)+")");
  await capture("resume.png");
  await evaluate("document.querySelector('.change-list details').open=true;document.querySelector('.roundtitle').scrollIntoView();true");
  if (!await evaluate("document.querySelectorAll('.change-list details[open] .before-after pre').length===2")) throw new Error("Original/replacement pair missing");
  await capture("compression.png");
  console.log("Saved interrupt.png, resume.png and compression.png");
})().catch(error => { console.error(error.message); process.exitCode=1; }).finally(() => {
  clearTimeout(timer); browser.kill();
});
