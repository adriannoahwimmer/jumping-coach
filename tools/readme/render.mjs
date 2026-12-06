// Renders hero.html and demo.html to docs/img/hero.jpg and docs/img/demo.jpg (README pictures). Needs Chrome and puppeteer-core (npm i puppeteer-core).
import path from "node:path"; import { fileURLToPath, pathToFileURL } from "node:url"; import puppeteer from "puppeteer-core";
const here = path.dirname(fileURLToPath(import.meta.url));
const CHROME = process.env.CHROME_PATH || "C:/Program Files/Google/Chrome/Application/chrome.exe";
const b = await puppeteer.launch({ executablePath: CHROME, args: ["--allow-file-access-from-files"] });
for (const [file, out] of [["hero.html", "hero.jpg"], ["demo.html", "demo.jpg"]]) {
  const p = await b.newPage(); await p.setViewport({ width: 1280, height: 640, deviceScaleFactor: 2 });
  await p.goto(pathToFileURL(path.join(here, file)).href, { waitUntil: "networkidle0" });
  await p.evaluate(() => document.fonts.ready);
  await p.screenshot({ path: path.join(here, "..", "..", "docs", "img", out), type: "jpeg", quality: 86 }); await p.close(); console.log("saved", out);
}
await b.close();
