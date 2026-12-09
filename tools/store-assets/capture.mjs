// Renders the Odoo Apps store images. Runs in the pinned Playwright image, started by run.sh:
//
//     node capture.mjs art                       icon and cover, from icon.html and cover.html
//     node capture.mjs form <path> <file>        an Odoo page, logged in as admin, into <file>
//
// Everything is written to /out.

import { createRequire } from 'node:module';

const { chromium } = createRequire('/node/')('playwright-core');
const [mode, path, file] = process.argv.slice(2);
const browser = await chromium.launch();

async function render(html, width, height, scale, name) {
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: scale });
  await page.goto(`file:///assets/${html}`);
  await page.evaluate(() => document.fonts.ready);
  for (const weight of html === 'cover.html' ? [600, 400] : [600]) {
    if (!(await page.evaluate((w) => document.fonts.check(`${w} 16px Fraunces`), weight))) {
      throw new Error(`Fraunces ${weight} did not load`);
    }
  }
  await page.screenshot({ path: `/out/${name}` });
  await page.close();
}

if (mode === 'art') {
  await render('icon.html', 128, 128, 2, 'icon.png');
  await render('cover.html', 1120, 560, 1, 'cover.png');
} else if (mode === 'form') {
  // Granted: otherwise Odoo's messaging menu counts its "turn on notifications" prompt as unread.
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 1,
    permissions: ['notifications'],
  });
  const page = await context.newPage();
  await page.goto('http://localhost:8069/web/login');
  await page.fill('input[name="login"]', 'admin');
  await page.fill('input[name="password"]', 'admin');
  await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
  await page.goto(`http://localhost:8069${path}`);
  await page.waitForSelector('.o_form_view .o_field_widget');
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(1500); // Odoo's bus keeps a request open: networkidle never comes.
  await page.mouse.move(0, 899);
  // Down to just below the form, not the empty page under it.
  const sheet = await page.locator('.o_form_sheet').boundingBox();
  const height = Math.min(900, Math.ceil(sheet.y + sheet.height + 24));
  await page.screenshot({ path: `/out/${file}`, clip: { x: 0, y: 0, width: 1440, height } });
} else {
  throw new Error(`unknown mode ${mode}`);
}

await browser.close();
