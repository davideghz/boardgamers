// Renders the YouTube channel banner (2560x1440) from banner.html into out/:
// youtube-banner.png to upload, youtube-banner-guide.png with the safe area every device shows.
import { chromium } from 'playwright';
import { mkdirSync } from 'node:fs';

const dir = new URL('./', import.meta.url).pathname;
const out = new URL('../out/', import.meta.url).pathname;
mkdirSync(out, { recursive: true });
const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 2560, height: 1440 } });
for (const [query, file] of [['', 'youtube-banner.png'], ['?debug', 'youtube-banner-guide.png']]) {
  await page.goto('file://' + dir + 'banner.html' + query);
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(500);
  await page.screenshot({ path: out + file });
}
await browser.close();
console.log('Rendered', out + 'youtube-banner.png');
