// Capture screenshots of the running terminal by driving the golden path in a real browser.
// Usage (from frontend/, which has Playwright installed):
//   node e2e/capture-screenshots.mjs http://127.0.0.1:5173 ../docs/screenshots
// The stack must be running on a FRESH database (the script expects exactly one proposal).
// Everything on screen is the offline simulation: synthetic data only.
import { chromium } from '@playwright/test';

const base = process.argv[2] ?? 'http://127.0.0.1:5173';
const out = process.argv[3] ?? '../docs/screenshots';

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1440, height: 960 }, deviceScaleFactor: 1 });
const shot = async (name) => {
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${out}/${name}.png`, fullPage: false });
  console.log(`saved ${name}.png`);
};
const open = async (name) => {
  await page.getByRole('navigation', { name: 'Modules' }).getByRole('link', { name }).click();
  await page.getByRole('heading', { level: 1, name }).waitFor();
};
const identity = async (userId) => {
  await page.getByLabel('Switch demo identity').selectOption(userId);
  await page.waitForTimeout(500);
};

await page.goto(base);
await shot('01-sign-in');
await page.getByRole('button', { name: /Demo Trader \(proposer\)/ }).click();
await page.getByRole('heading', { level: 1, name: 'Market Overview' }).waitFor();
await shot('02-market-overview');
await open('AI Copilot');
await page.getByRole('button', { name: 'Start copilot workflow' }).click();
await page.getByTestId('workflow-state').filter({ hasText: 'AWAITING_APPROVAL' }).waitFor({ timeout: 120000 });
await shot('03-ai-copilot');
await identity('demo.approver');
await open('Compliance Centre');
await page.getByRole('table', { name: /Awaiting approval \(1\)/ }).getByRole('link', { name: /^prop-/ }).click();
await page.getByRole('heading', { level: 1, name: 'Proposal review' }).waitFor();
await shot('04-proposal-review');
await page.getByRole('button', { name: /Approve exact terms/ }).click();
await page.getByRole('alertdialog', { name: 'Confirm approval of the exact terms' })
  .getByRole('button', { name: 'Approve this hash' }).click();
await page.getByText('Decision recorded: APPROVE.').waitFor({ timeout: 60000 });
await open('Trading Terminal');
await page.getByRole('table', { name: /Paper orders \(1\)/ }).getByRole('row').nth(1)
  .getByRole('button', { name: /^Open order ord-/ }).click();
await page.getByRole('dialog', { name: /^Order ord-/ }).waitFor();
await shot('05-trading-terminal-order');
await page.keyboard.press('Escape');
await open('Portfolio Manager');
await shot('06-portfolio-manager');
await open('Risk Dashboard');
await shot('07-risk-dashboard');
await open('Execution Analytics');
await shot('08-execution-analytics');
await open('Audit Trail').catch(async () => { await page.goto(`${base}/audit`); });
await shot('09-audit-trail');
await browser.close();
