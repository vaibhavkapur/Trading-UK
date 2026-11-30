import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';

/**
 * One end-to-end pass through the golden path on the real backend (fresh database):
 * trader starts the copilot workflow -> approver reviews and approves the exact hash ->
 * the filled paper order is in the blotter -> TCA -> risk admin activates the kill switch ->
 * a new ticket is policy-rejected -> the audit chain verifies as valid.
 */

async function switchIdentity(page: Page, userId: string, displayName: string) {
  await page.getByLabel('Switch demo identity').selectOption(userId);
  await expect(page.getByTestId('identity-name')).toHaveText(displayName);
}

async function openModule(page: Page, name: string) {
  await page.getByRole('navigation', { name: 'Modules' }).getByRole('link', { name }).click();
  await expect(page.getByRole('heading', { level: 1, name })).toBeVisible();
  await expect(page.getByTestId('simulation-flag')).toContainText('OFFLINE SIMULATION — synthetic data');
}

test('golden path: research -> approval -> paper fill -> TCA -> kill switch -> rejection -> audit', async ({ page }) => {
  const problems: string[] = [];
  page.on('pageerror', (error) => problems.push(`pageerror: ${error.message}`));
  page.on('console', (message) => {
    if (message.type() === 'error') problems.push(`console: ${message.text()}`);
  });

  // --- sign in as the trader -----------------------------------------------------------------
  await page.goto('/');
  await expect(page.getByTestId('simulation-flag')).toContainText('OFFLINE SIMULATION — synthetic data');
  await expect(page.getByRole('button', { name: /AI Copilot \(read-only tools\)/ })).toBeDisabled();
  await page.getByRole('button', { name: /Demo Trader \(proposer\)/ }).click();
  await expect(page.getByTestId('identity-name')).toHaveText('Demo Trader (proposer)');
  await expect(page.getByTestId('kill-switch-status')).toContainText('INACTIVE');

  // --- start the copilot workflow -------------------------------------------------------------
  await openModule(page, 'AI Copilot');
  await expect(page.getByText('The copilot proposes; it cannot execute.')).toBeVisible();
  await page.getByRole('button', { name: 'Start copilot workflow' }).click();
  await expect(page.getByTestId('workflow-state')).toHaveText(/AWAITING_APPROVAL/, { timeout: 90_000 });
  await expect(page.getByTestId('copilot-proposal-status')).toHaveText(/AWAITING_APPROVAL/);
  await expect(page.getByRole('table', { name: /Research plan/ })).toBeVisible();
  await expect(page.getByRole('article', { name: 'RebalanceProposal output' })).toBeVisible();
  expect(Number(await page.getByTestId('tool-calls').innerText())).toBeGreaterThan(0);
  // a trader cannot approve their own proposal: the review screen offers no decision controls
  await page.getByTestId('review-link').click();
  await expect(page.getByTestId('proposal-hash')).toHaveText(/^[0-9a-f]{64}$/);
  await expect(page.getByRole('button', { name: /Approve exact terms/ })).toHaveCount(0);

  // --- the approver reviews and approves the exact hash -----------------------------------------
  await switchIdentity(page, 'demo.approver', 'Demo Approver');
  await openModule(page, 'Compliance Centre');
  const queue = page.getByRole('table', { name: /Awaiting approval \(1\)/ });
  await queue.getByRole('link', { name: /^prop-/ }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Proposal review' })).toBeVisible();
  await expect(page.getByTestId('proposal-status')).toHaveText(/AWAITING_APPROVAL/);
  const displayedHash = (await page.getByTestId('proposal-hash').innerText()).trim();
  expect(displayedHash).toMatch(/^[0-9a-f]{64}$/);
  await expect(page.getByRole('table', { name: /Order legs \(exact terms\)/ })).toContainText('GBX');
  await expect(page.getByRole('table', { name: /Policy findings/ }).first()).toContainText('PASS');
  await expect(page.getByText('ADVISORY ONLY')).toBeVisible();

  await page.getByLabel(/Approval note/).fill('e2e: reviewed exact terms');
  await page.getByRole('button', { name: /Approve exact terms/ }).click();
  const confirm = page.getByRole('alertdialog', { name: 'Confirm approval of the exact terms' });
  await expect(confirm).toContainText(displayedHash);
  const [request] = await Promise.all([
    page.waitForRequest((r) => r.method() === 'POST' && /\/v1\/proposals\/[^/]+\/approvals$/.test(new URL(r.url()).pathname)),
    confirm.getByRole('button', { name: 'Approve this hash' }).click(),
  ]);
  expect(request.postDataJSON()).toMatchObject({ decision: 'APPROVE', proposal_hash: displayedHash });
  await expect(page.getByText('Decision recorded: APPROVE.')).toBeVisible();
  await expect(page.getByTestId('proposal-status')).toHaveText(/EXECUTION_ACCEPTED/);

  // --- the filled paper order is in the blotter --------------------------------------------------
  await openModule(page, 'Trading Terminal');
  const blotter = page.getByRole('table', { name: /Paper orders \(1\)/ });
  const orderRow = blotter.getByRole('row').nth(1);
  await expect(orderRow).toContainText('FILLED');
  await expect(orderRow).toContainText('GBX');
  await orderRow.getByRole('button', { name: /^Open order ord-/ }).click();
  const drawer = page.getByRole('dialog', { name: /^Order ord-/ });
  await expect(drawer.getByTestId('order-status')).toHaveText(/FILLED/);
  await expect(drawer.getByTestId('remaining-quantity')).toHaveText('0');
  const lifecycle = drawer.getByRole('table', { name: 'Execution reports' });
  await expect(lifecycle).toContainText('PARTIAL_FILL');
  await expect(lifecycle).toContainText('FILL');
  expect(await drawer.getByRole('table', { name: 'Fills', exact: true }).getByRole('row').count()).toBeGreaterThan(1);

  // --- TCA for that order ---------------------------------------------------------------------------
  await drawer.getByRole('link', { name: /^tca-ord-/ }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Execution Analytics' })).toBeVisible();
  const tca = page.getByTestId('tca-report');
  await expect(tca.getByTestId('tca-arrival')).toContainText('GBX');
  await expect(tca.getByTestId('tca-shortfall')).toContainText('bps');
  await expect(tca.getByTestId('tca-total-cost')).toContainText('GBP');
  await expect(tca).toContainText('positive = cost to the portfolio');

  // --- the risk administrator activates the kill switch ------------------------------------------------
  await switchIdentity(page, 'demo.riskadmin', 'Demo Risk Administrator');
  await openModule(page, 'Compliance Centre');
  await expect(page.getByTestId('kill-state')).toHaveText(/INACTIVE/);
  await page.getByRole('button', { name: /Activate kill switch/ }).click();
  await expect(page.getByText('A reason of at least 3 characters is required.')).toBeVisible();
  await page.getByLabel(/Reason \(required/).fill('e2e drill: halt new submissions');
  await page.getByRole('button', { name: /Activate kill switch/ }).click();
  await page.getByRole('alertdialog', { name: 'Activate the kill switch?' }).getByRole('button', { name: 'Confirm activate' }).click();
  await expect(page.getByTestId('kill-state')).toHaveText(/^\W*ACTIVE$/);
  await expect(page.getByTestId('kill-switch-status')).toContainText('ACTIVE — submissions blocked');

  // --- a new ticket from the trader is policy-rejected ---------------------------------------------------
  await switchIdentity(page, 'demo.trader', 'Demo Trader (proposer)');
  await openModule(page, 'Trading Terminal');
  const ticket = page.getByRole('form', { name: 'Manual order ticket' });
  await ticket.getByLabel('Instrument').selectOption('EQ.AZN.XLON');
  await ticket.getByLabel(/Quantity/).fill('100');
  await ticket.getByRole('button', { name: 'Create proposal for approval' }).click();
  const result = page.getByTestId('ticket-result');
  await expect(result.getByTestId('ticket-status')).toHaveText(/POLICY_REJECTED/);
  await expect(result).toContainText('KILL_SWITCH_ACTIVE');
  // no new order was created
  await expect(page.getByRole('table', { name: /Paper orders \(1\)/ })).toBeVisible();

  // --- the audit chain verifies ------------------------------------------------------------------------------
  await openModule(page, 'Audit Trail');
  await expect(page.getByTestId('chain-valid')).toHaveText(/^\W*VALID$/);
  expect(Number(await page.getByTestId('chain-records').innerText())).toBeGreaterThan(10);
  const events = page.getByRole('table', { name: 'Audit events' });
  await expect(events).toContainText('kill_switch.activate');
  await expect(events).toContainText('proposal.approval');
  await expect(page.getByText(/tamper-evident, not tamper-proof/)).toBeVisible();

  // --- the risk administrator resumes ---------------------------------------------------------------------------
  await switchIdentity(page, 'demo.riskadmin', 'Demo Risk Administrator');
  await openModule(page, 'Compliance Centre');
  await page.getByLabel(/Reason \(required/).fill('e2e drill complete');
  await page.getByRole('button', { name: /Resume \(deactivate kill switch\)/ }).click();
  await page.getByRole('alertdialog', { name: 'Deactivate the kill switch?' }).getByRole('button', { name: 'Confirm deactivate' }).click();
  await expect(page.getByTestId('kill-state')).toHaveText(/INACTIVE/);
  await expect(page.getByTestId('kill-switch-status')).toContainText('INACTIVE');

  expect(problems, `browser console must stay clean:\n${problems.join('\n')}`).toEqual([]);
});
