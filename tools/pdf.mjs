// Print an HTML file to a Letter-size PDF with the preinstalled Chromium.
// usage: node tools/pdf.mjs in.html out.pdf
import { createRequire } from "module";
import { pathToFileURL } from "url";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [, , input, output] = process.argv;
const browser = await chromium.launch();
const page = await browser.newPage();
await page.goto(pathToFileURL(input).href, { waitUntil: "load" });
await page.pdf({ path: output, format: "Letter", printBackground: true,
                 margin: { top: "0.38in", bottom: "0.38in", left: "0.5in", right: "0.5in" } });
await browser.close();
