// Records a tutorial: how to create a festival on Board Gamers, on the local demo data.
// Usage: see README.md (the dev server on :8000 with the demo personas; cleanup.py first).
import { chromium } from 'playwright';
import { execFileSync } from 'node:child_process';
import { mkdirSync, readdirSync, renameSync, rmSync } from 'node:fs';

const BASE = 'http://localhost:8000';
const OUT = new URL('../out/', import.meta.url).pathname;
const RAW = OUT + 'raw/';
const W = 1280, H = 720;
const FESTIVAL = 'Natale in Gioco';

rmSync(RAW, { recursive: true, force: true });
mkdirSync(RAW, { recursive: true });

// Cursor, captions and no debug toolbar, kept across page loads through sessionStorage
const overlay = () => {
  const install = () => {
    const style = document.createElement('style');
    style.textContent = `
      #djDebug{display:none!important}
      #rec-cursor{position:fixed;z-index:2147483647;width:22px;height:22px;margin:-4px 0 0 -3px;pointer-events:none;
        background:url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'><path d='M4 2l16 11-7 1 4 8-3 1-4-8-5 5z' fill='black' stroke='white' stroke-width='1.5' stroke-linejoin='round'/></svg>") no-repeat;
        transition:transform .12s}
      #rec-cursor.down{transform:scale(.8)}
      #rec-ripple{position:fixed;z-index:2147483646;width:36px;height:36px;margin:-18px 0 0 -18px;border-radius:50%;
        background:rgba(37,99,235,.35);pointer-events:none;opacity:0}
      #rec-ripple.on{animation:rec-ripple .45s ease-out}
      @keyframes rec-ripple{from{opacity:1;transform:scale(.3)}to{opacity:0;transform:scale(1.6)}}
      #rec-caption{position:fixed;z-index:2147483645;left:50%;bottom:28px;transform:translateX(-50%);max-width:80%;
        padding:12px 22px;border-radius:14px;background:rgba(15,23,42,.88);color:#fff;font:600 20px/1.35 Inter,system-ui,sans-serif;
        text-align:center;box-shadow:0 8px 24px rgba(0,0,0,.25);pointer-events:none;transition:opacity .3s}
      #rec-caption:empty{opacity:0}`;
    document.head.append(style);
    const cursor = Object.assign(document.createElement('div'), { id: 'rec-cursor' });
    const ripple = Object.assign(document.createElement('div'), { id: 'rec-ripple' });
    const caption = Object.assign(document.createElement('div'), { id: 'rec-caption' });
    const [x, y] = JSON.parse(sessionStorage.getItem('rec-pos') || '[640,360]');
    cursor.style.left = x + 'px'; cursor.style.top = y + 'px';
    caption.textContent = sessionStorage.getItem('rec-caption') || '';
    document.body.append(ripple, cursor, caption);
    document.addEventListener('mousemove', (e) => {
      cursor.style.left = e.clientX + 'px'; cursor.style.top = e.clientY + 'px';
      sessionStorage.setItem('rec-pos', JSON.stringify([e.clientX, e.clientY]));
    }, true);
    document.addEventListener('mousedown', (e) => {
      cursor.classList.add('down');
      ripple.style.left = e.clientX + 'px'; ripple.style.top = e.clientY + 'px';
      ripple.classList.remove('on'); void ripple.offsetWidth; ripple.classList.add('on');
    }, true);
    document.addEventListener('mouseup', () => cursor.classList.remove('down'), true);
    window.__caption = (text) => { caption.textContent = text; sessionStorage.setItem('rec-caption', text); };
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install);
  else install();
};

const browser = await chromium.launch();

// Sign in as the demo manager outside the recording
const setup = await browser.newContext({ viewport: { width: W, height: H }, locale: 'it-IT' });
const login = await setup.newPage();
await login.goto(BASE + '/dev/personas/');
await login.locator('form:has(input[name=persona][value=manager]) button').click();
await login.waitForLoadState();
// The «Hey!» banner on the home: closed once, before recording
await login.getByRole('region', { name: /Hey!/ }).getByRole('button', { name: 'Chiudi' }).click().catch(() => {});
const state = await setup.storageState();
await setup.close();

const ctx = await browser.newContext({
  viewport: { width: W, height: H }, locale: 'it-IT', storageState: state,
  recordVideo: { dir: RAW, size: { width: W, height: H } },
});
await ctx.addInitScript(overlay);
const page = await ctx.newPage();
page.setDefaultTimeout(15000);

const pause = (ms) => page.waitForTimeout(ms);
const caption = async (text, ms = 0) => {
  for (let i = 0; i < 5; i++) {
    try { await page.evaluate((t) => window.__caption?.(t), text); break; } catch { await pause(300); }
  }
  if (ms) await pause(ms);
};
let pos = { x: W / 2, y: H / 2 };
const moveTo = async (locator, { left = false } = {}) => {
  await locator.scrollIntoViewIfNeeded();
  await pause(250);
  const box = await locator.boundingBox();
  const target = { x: box.x + (left ? 28 : Math.min(box.width / 2, 120)), y: box.y + box.height / 2 };
  const steps = Math.max(12, Math.round(Math.hypot(target.x - pos.x, target.y - pos.y) / 18));
  await page.mouse.move(target.x, target.y, { steps });
  pos = target;
  await pause(250);
};
const click = async (locator, after = 700, opts = {}) => {
  await moveTo(locator, opts);
  await page.mouse.down(); await pause(90); await page.mouse.up();
  await pause(after);
};
const type = async (locator, text, delay = 45) => {
  await click(locator, 200);
  await page.keyboard.type(text, { delay });
  await pause(400);
};
const clickNav = async (locator, after = 500, opts = {}) => {
  const load = page.waitForEvent('load');
  await click(locator, 0, opts);
  await load;
  await pause(after);
};
const loaded = async () => { await page.waitForLoadState(); await pause(400); };
const scrollBy = async (dy) => { await page.mouse.wheel(0, dy); await pause(700); };

// 1. Home → «Crea» → «Manifestazione»
await page.goto(BASE + '/');
await loaded();
await caption('Come creare una manifestazione su Board Gamers', 2800);
await caption('Dal menu «Crea» scegli «Manifestazione»');
await click(page.getByRole('button', { name: 'Crea' }).first(), 1000);
await clickNav(page.getByRole('link', { name: /Manifestazione/ }).first());

// 2. The festival's data
await caption('Dai un nome alla manifestazione e scegline il tipo');
await type(page.getByRole('textbox', { name: 'Nome' }), FESTIVAL);
await moveTo(page.getByRole('combobox', { name: 'Tipo' }));
await pause(600);
await caption('La descrizione è obbligatoria per poterla pubblicare');
await type(page.getByRole('textbox', { name: 'Descrizione' }),
  'Due giornate di giochi da tavolo prima di Natale: tavoli aperti a tutti, ludoteca e tornei con le associazioni di Milano.', 22);
await pause(600);
await caption('Copertina, sito, social e contatti sono facoltativi', 1500);
await scrollBy(420);
await caption('Scegli se le persone possono dire in quali giornate vengono', 2600);
await scrollBy(400);
await caption('Indica dove si svolge: un’associazione registrata o un altro luogo');
await click(page.getByRole('radio', { name: 'Associazione registrata su Board Gamers' }));
await click(page.getByRole('button', { name: "Cerca un'associazione" }), 900);
await type(page.getByRole('textbox', { name: 'Cerca per nome o città…' }), 'Negozio', 90);
await pause(900);
await click(page.locator('dialog[open]').getByRole('button', { name: /Negozio Demo/ }), 1000);
await caption('Crea la manifestazione: per ora è una bozza, visibile solo a te');
await clickNav(page.getByRole('button', { name: 'Crea manifestazione' }));

// 3. The management panel: what is missing to publish
await caption('Il pannello di gestione ti dice cosa manca per pubblicarla', 3000);
await moveTo(page.getByRole('region', { name: 'Bozza' }).getByRole('listitem').first());
await pause(1500);

// 4. The dates, with their hours
await caption('Aggiungi le giornate, con gli orari di apertura e chiusura');
await clickNav(page.getByRole('link', { name: /^Date / }));
const addDay = async (ddmmyyyy, from, to) => {
  const form = page.getByRole('region', { name: 'Aggiungi data' });
  await click(form.getByRole('textbox', { name: 'Data' }), 200, { left: true });
  await page.keyboard.type(ddmmyyyy, { delay: 90 });
  await pause(400);
  const opening = form.getByRole('textbox', { name: 'Orario di apertura' });
  await click(opening, 200, { left: true }); await page.keyboard.type(from, { delay: 90 });
  const closing = form.getByRole('textbox', { name: 'Orario di chiusura' });
  await click(closing, 200, { left: true }); await page.keyboard.type(to, { delay: 90 });
  await pause(500);
  await clickNav(form.getByRole('button', { name: 'Aggiungi data' }));
};
await addDay('21122026', '1500', '2300');
await addDay('22122026', '1000', '2300');
await caption('Gli orari di ogni giornata si possono cambiare anche dopo', 2200);
await clickNav(page.getByRole('link', { name: 'Torna a Gestione' }));

// 5. The locations' events
await caption('Collega gli eventi delle associazioni che partecipano');
await clickNav(page.getByRole('link', { name: /Eventi collegati/ }));
await caption('Finché è in bozza puoi collegare solo gli eventi che gestisci; dopo, puoi invitare quelli delle altre associazioni', 1500);
await click(page.getByRole('button', { name: 'Seleziona un evento' }), 900);
await type(page.getByRole('textbox', { name: 'Cerca per evento o associazione…' }), 'Giornata', 90);
await pause(900);
await click(page.locator('dialog[open]').getByRole('button', { name: /Giornata Demo con ludoteca/ }), 900);
await clickNav(page.getByRole('button', { name: 'Collega o invita' }));
await caption('L’evento ora fa parte della manifestazione', 2400);
await clickNav(page.getByRole('link', { name: 'Torna a Gestione' }));

// 6. Publish
await caption('Ora c’è tutto: pubblica la manifestazione');
await clickNav(page.getByRole('button', { name: 'Pubblica manifestazione' }));
await caption('Pubblicata! Ora è visibile a tutti', 2200);
await clickNav(page.getByRole('link', { name: `Torna a ${FESTIVAL}` }));
await caption('Ecco la pagina pubblica della tua manifestazione', 2500);
await scrollBy(450);
await pause(1500);
await scrollBy(-450);
await caption('', 1200);

const video = page.video();
await ctx.close();
await browser.close();
const raw = await video.path();
renameSync(raw, OUT + 'festival.webm');
readdirSync(RAW).length || rmSync(RAW, { recursive: true });
console.log('Recorded', OUT + 'festival.webm');

// Recorded at 1280x720 (Playwright's frames are in CSS pixels): 1080p H.264 for YouTube, when ffmpeg is there
try {
  execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-i', OUT + 'festival.webm', '-vf', 'scale=1920:1080:flags=lanczos',
    '-c:v', 'libx264', '-preset', 'slow', '-crf', '18', '-pix_fmt', 'yuv420p', '-movflags', '+faststart',
    OUT + 'festival.mp4'], { stdio: 'inherit' });
  console.log('Converted', OUT + 'festival.mp4');
} catch {
  console.log('ffmpeg not found: festival.webm only');
}
