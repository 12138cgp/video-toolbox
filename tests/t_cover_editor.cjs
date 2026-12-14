// Optional offline UI regression. Run with Node 22+ and an installed Chromium browser.
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { spawn } = require("node:child_process");
const { setTimeout: delay } = require("node:timers/promises");

async function until(check, label) {
    const deadline = Date.now() + 25000;
    while (Date.now() < deadline) {
        const result = await check();
        if (result) return result;
        await delay(80);
    }
    throw Error("Timed out: " + label);
}

async function run(browser) {
    const work = await fs.mkdtemp(path.join(os.tmpdir(), "cover-editor-"));
    const profile = path.join(work, "profile");
    const child = spawn(browser, ["--headless=new", "--disable-background-networking", "--no-first-run",
        "--no-default-browser-check", "--remote-debugging-port=0", "--user-data-dir=" + profile, "about:blank"],
        {stdio: "ignore", windowsHide:true});
    let socket, send;
    try {
        const port = await until(async () => {
            try { return (await fs.readFile(path.join(profile, "DevToolsActivePort"), "utf8")).split("\n")[0]; }
            catch (e) { if (e.code !== "ENOENT") throw e; }
        }, "browser startup");
        const pages = await (await fetch("http://127.0.0.1:" + port + "/json/list")).json();
        socket = new WebSocket(pages.find(page => page.type === "page").webSocketDebuggerUrl);
        await new Promise((ok, fail) => { socket.onopen = ok; socket.onerror = fail; });
        const pending = new Map(), errors = [], remote = [];
        let id = 0;
        socket.onmessage = event => {
            const m = JSON.parse(event.data);
            if (m.method === "Runtime.exceptionThrown") errors.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
            if (m.method === "Network.requestWillBeSent" && /^https?:/.test(m.params.request.url)) remote.push(m.params.request.url);
            const call = pending.get(m.id);
            if (call) { pending.delete(m.id); if (m.error) call.fail(Error(m.error.message)); else call.ok(m.result); }
        };
        send = (method, params = {}) => new Promise((ok, fail) => {
            pending.set(++id, {ok, fail}); socket.send(JSON.stringify({id, method, params}));
        });
        async function evaluate(expression) {
            const result = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
            if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
            return result.result.value;
        }
        await send("Runtime.enable"); await send("Network.enable");
        await send("Browser.setDownloadBehavior", {behavior:"allow", downloadPath: work});
        const file = path.resolve(__dirname, "../assets/cover-batch/index.html");
        await send("Page.navigate", {url: pathToFileURL(file).href});
        await until(() => evaluate("typeof runExport === 'function' && document.readyState === 'complete'"), "editor startup");
        assert.equal(await evaluate("$('cbGuide').hidden"), true);
        for (const [width, height] of [[1366, 768], [390, 844], [360, 640]]) {
            await send("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: 1, mobile: false});
            await send("Page.navigate", {url: pathToFileURL(file).href + "#guide"});
            await until(() => evaluate("!$('cbGuide').hidden"), "editor walkthrough opened");
            const before = await evaluate("JSON.stringify(cfg())");
            for (let i = 0; i < 10; i++) {
                const visible = await evaluate(`(async () => {
                    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    const panel = $("cbGuide").getBoundingClientRect();
                    const controls = [...document.querySelectorAll(".cb-guide-target")].filter(el => el.offsetHeight);
                    const accessible = controls.every(el => {
                        const r = el.getBoundingClientRect();
                        return r.top >= 0 && r.bottom <= innerHeight &&
                           (r.bottom <= panel.top || r.top >= panel.bottom || r.right <= panel.left || r.left >= panel.right);
                    });
                    return controls.length > 0 && accessible && panel.left >= 0 && panel.right <= innerWidth &&
                        panel.top >= 0 && panel.bottom <= innerHeight && !$("cbGuide").hidden;
                })()`);
                assert(visible, `Guide blocks controls at step ${i + 1}, ${width}x${height}`);
                await evaluate("$('cbGuideNext').click()");
            }
            assert.equal(await evaluate("JSON.stringify(cfg())"), before);
            assert(await evaluate("$('cbGuide').hidden && !document.querySelector('.cb-guide-target')"));
        }
        await send("Emulation.clearDeviceMetricsOverride");
        await evaluate("$('cbGuideStart').click(); $('cbGuideNext').click(); $('cbGuidePrev').click()");
        assert(await evaluate("$('cbDrop').classList.contains('cb-guide-target')"));
        await send("Input.dispatchKeyEvent", {type: "keyDown", key: "Escape", code: "Escape"});
        assert(await evaluate("$('cbGuide').hidden && !$('cbGuideStart').disabled"));
        await evaluate("$('cbGuideStart').click()");
        await evaluate(`(async () => {
            const canvas = document.createElement("canvas"); canvas.width=240; canvas.height=320;
            const ctx=canvas.getContext("2d"); ctx.fillStyle="#b08968"; ctx.fillRect(0,0,240,320);
            const blob = await new Promise(r => canvas.toBlob(r));
            const data = new DataTransfer();
            for (const n of ["LoveStoryEP07_1080p.png", "海岸第八集_v2.png"]) data.items.add(new File([blob], n, {type:"image/png"}));
            const input = document.querySelector("#cbFile"); input.files = data.files; input.dispatchEvent(new Event("change"));
        })()`);
        await until(() => evaluate("!document.querySelector('#cbExportAll').disabled"), "background imports");
        await evaluate("$('cbGuideExit').click()");
        assert(await evaluate("$('cbGuide').hidden && state.bgs.length === 2 && !$('cbExportAll').disabled"));
        await evaluate(`(() => {
            for (const [id,v] of Object.entries({cbPrefix:"第",cbSuffix:"集",cbNumStyle:"cn",cbByFilename:true,
                cbOverrideOn:true,cbOverrides:"8=大结局",cbFnameTpl:"{name}_{label}",cbTitle:"测试剧",
                cbScrimOn:true,cbFormat:"psd"})) {
                const el=document.getElementById(id); if(el.type==="checkbox")el.checked=v; else el.value=v;
                el.dispatchEvent(new Event("input",{bubbles:true})); el.dispatchEvent(new Event("change",{bubbles:true}));
            }
        })()`);
        await until(() => evaluate("!document.querySelector('#cbExportAll').disabled && document.querySelector('#cbEpPreview').textContent.includes('大结局')"), "numbering and preview");
        assert.match(await evaluate("document.querySelector('#cbCur').textContent"), /第七集/);
        await evaluate("document.querySelector('#cbExportAll').click()");
        const zip = await until(async () => (await fs.readdir(work)).find(n=>n.endsWith(".zip")), "ZIP download");
        const base64 = (await fs.readFile(path.join(work, zip))).toString("base64");
        const verified = await evaluate(`(async () => {
            const zip=await JSZip.loadAsync("${base64}", {base64:true});
            const names=Object.keys(zip.files).sort(), info=[];
            for(const name of names){
                const bytes=await zip.file(name).async("uint8array");
                const view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
                let offset=26;
                for(let i=0;i<2;i++) offset += 4+view.getUint32(offset);
                info.push([String.fromCharCode(...bytes.slice(0,4)), view.getUint32(14), view.getUint32(18),
                    Math.abs(view.getInt16(offset+8))]);
            }
            return {names, info};
        })()`);
        assert.deepEqual(verified.names, ["LoveStoryEP07_1080p_第七集.psd","海岸第八集_v2_大结局.psd"]);
        for(const entry of verified.info) assert.deepEqual(entry, ["8BPS",320,240,4]);
        await until(() => evaluate("!document.querySelector('#cbExportAll').disabled"), "PSD completion");
        // The same form can convert without labels. Duplicate template names must keep both outputs.
        await evaluate(`(() => {
            for (const [id,v] of Object.entries({cbNumberOn:false,cbTitle:"",cbFormat:"webp",cbFnameTpl:"同名"})) {
                const el=document.getElementById(id); if(el.type==="checkbox")el.checked=v; else el.value=v;
                el.dispatchEvent(new Event("input",{bubbles:true})); el.dispatchEvent(new Event("change",{bubbles:true}));
            }
        })()`);
        await until(() => evaluate("!document.querySelector('#cbExportAll').disabled && !document.querySelector('#cbNumberOn').checked"), "image conversion");
        await evaluate("document.querySelector('#cbExportAll').click()");
        const webpZip = await until(async () => (await fs.readdir(work)).find(n=>n.endsWith("_webp.zip")), "WebP download");
        const webpData = (await fs.readFile(path.join(work,webpZip))).toString("base64");
        const webps = await evaluate(`(async () => {
            const zip=await JSZip.loadAsync("${webpData}",{base64:true}), output={};
            for (const name of Object.keys(zip.files)) {
                const bytes=await zip.file(name).async("uint8array"); output[name]=String.fromCharCode(...bytes.slice(8,12));
            }
            return output;
        })()`);
        assert.deepEqual(webps, {"同名.webp":"WEBP","同名_2.webp":"WEBP"});
        await send("Page.reload");
        await until(() => evaluate("typeof loadFiles === 'function' && document.readyState === 'complete' && !state.bgs.length"), "fresh editor");
        assert.deepEqual(await evaluate("['海岸_03_4K.png','贴图_07_1920x1080_v3.jpg','预览_1080p.png','Scene04.png','LoveStoryEpisode5.png'].map(filenameEpisode)"),
                         [3,7,null,4,5]);
        const imported = await evaluate(`(async () => {
            const canvas = document.createElement("canvas"); canvas.width=150; canvas.height=240;
            const blob = await new Promise(resolve=>canvas.toBlob(resolve));
            let count = 0;
            const watcher = new MutationObserver(records=>{
                for (const record of records) count += record.addedNodes.length;
            });
            watcher.observe($("cbThumbs"), {childList:true});
            const names = Array.from({length:200}, (_,i)=>"CoastEP"+(i+1)+"_1080p.png");
            const files = names.map(name=>new File([blob], name, {type:"image/png"}));
            $("cbByFilename").checked=true;
            loadFiles(files.slice(0,95));
            loadFiles(files.slice(95));
            while(importPending) await new Promise(r=>setTimeout(r,10));
            watcher.disconnect();
            return {count, ordered:state.bgs.every((bg,i)=>bg.name===names[i] && bg.episode===i+1)};
        })()`);
        assert.deepEqual(imported,{count:200,ordered:true});
        await until(() => evaluate("!$('cbExportAll').disabled"), "bulk preview");
        await evaluate(`(async()=>{
            const blob=await (await fetch(state.bgs[0].url)).blob();
            loadFiles([new File([blob],"剧名EP01_720p.png",{type:"image/png"})]);
        })()`);
        await until(() => evaluate("$('cbNumberIssue').textContent.includes('重复') && $('cbExportAll').disabled"), "duplicate episode blocked");
        await evaluate(`(async()=>{
            $('cbThumbs').lastElementChild.querySelector("button").click();
            const blob=await (await fetch(state.bgs[0].url)).blob();
            loadFiles([new File([blob],"剧名EP15_第16集.png",{type:"image/png"})]);
        })()`);
        await until(() => evaluate("$('cbNumberIssue').textContent.includes('冲突') && $('cbExportAll').disabled"), "conflicting episode blocked");
        await evaluate("$('cbByFilename').click()");
        await until(() => evaluate("!$('cbExportAll').disabled && !$('cbNumberIssue').textContent"), "switch back to consecutive numbering");
        assert.deepEqual(errors, []); assert.deepEqual(remote, []);
        console.log("PASS offline editor: filename episode numbers, overrides, Chinese labels, layered PSD, WebP conversion and collision-safe ZIPs.");
    } finally {
        if (send && socket.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({id:99999,method:"Browser.close"})); socket.close();
        }
        await until(async () => child.exitCode !== null || child.signalCode !== null, "browser shutdown")
            .catch(() => child.kill());
        await fs.rm(work, {recursive:true,force:true,maxRetries:5,retryDelay:150});
    }
}
const candidates = [process.env.COVER_TEST_BROWSER,
    path.join(process.env.ProgramFiles || "", "Google/Chrome/Application/chrome.exe"),
    path.join(process.env["ProgramFiles(x86)"] || "", "Microsoft/Edge/Application/msedge.exe")];
const found = candidates.find(file => file && require("node:fs").existsSync(file));
if (!found) throw Error("Set COVER_TEST_BROWSER to a Chromium browser executable");
run(found).catch(error => { console.error(error); process.exitCode = 1; });
