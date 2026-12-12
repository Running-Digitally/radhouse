// Render the sharing card from the same wordmark, type and scenery as the page.
import { chromium } from 'playwright';
import { fileURLToPath } from 'node:url';

const browser = await chromium.launch({ channel: process.env.RADHOUSE_BROWSER_CHANNEL || 'chrome' });
try {
  const page = await browser.newPage({ viewport: { width: 1200, height: 630 }, reducedMotion: 'reduce' });
  await page.goto(process.env.RADHOUSE_BROWSER_ORIGIN || 'http://127.0.0.1:8931');
  await page.evaluate(async () => {
    for (const node of document.querySelectorAll('.site-header nav, .scene-controls, .actions')) {
      node.hidden = true;
    }
    document.querySelector('.opening-copy p').textContent = 'An open-source workspace for Hermes Agent on a machine you control.';
    await document.fonts.ready;
    await Promise.all([...document.querySelectorAll('.landscape img, header img')].map(img => img.decode()));
  });
  await page.screenshot({
    path: fileURLToPath(new URL('../public/og-card.png', import.meta.url)), animations: 'disabled'
  });
} finally {
  await browser.close();
}
