import { expect, test } from '@playwright/test';

const canvaRecording = {
  title: 'Synthetic Canva inspection only',
  steps: [
    { type: 'setViewport', width: 1000, height: 700 },
    { type: 'navigate', url: 'https://www.canva.com/' },
    { type: 'click', target: 'main', selectors: [['aria/Your projects']] },
    { type: 'click', target: 'main' },
    { type: 'click', target: 'main', selectors: [['text/New folder']] },
    { type: 'change', target: 'main', selectors: [['aria/Name']], value: 'private folder name' },
  ],
};

async function upload(page: import('@playwright/test').Page, recording: unknown = canvaRecording) {
  await page.goto('/');
  await page.getByRole('button', { name: 'Continue to Upload' }).click();
  await page.getByLabel('Choose Recorder JSON').setInputFiles({
    name: 'canva-inspection.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(recording)),
  });
  await expect(page.getByRole('heading', { name: 'Canva recording loaded' })).toBeVisible();
  await page.getByRole('button', { name: 'Continue to Review' }).click();
  await page.getByRole('button', { name: 'Start Review' }).click();
}

test('the carousel renders automatic simulated BEFORE/AFTER frames and retains source traceability', async ({ page }) => {
  await upload(page);
  await expect(page.getByRole('heading', { name: 'See the tutorial one step at a time.' })).toBeVisible();
  await expect(page.getByText('6 recorded actions')).toBeVisible();
  await expect(page.getByText(/SIMULATED SCREENS/)).toBeVisible();
  await expect(page.getByRole('img', { name: /Simulated before preview, not a real Canva screenshot/ })).toBeVisible();
  await expect(page.getByRole('img', { name: /Simulated after preview, not a real Canva screenshot/ })).toBeVisible();
  await expect(page.getByText('Illustrative callout')).toBeVisible();
  await expect(page.getByText('private folder name')).toHaveCount(0);
  await page.locator('.canva-action-details summary').click();
  await expect(page.getByText(/fingerprint/i).first()).toBeVisible();
  await expect(page.getByRole('button', { name: 'Generate Prompts' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Create GitHub Handoff' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Finish grouped review' }).click();
  await expect(page.getByText(/Prompts and Ready are BLOCKED/i)).toBeVisible();
});

test('previous, next and jump controls navigate grouped steps without classifying every Recorder event', async ({ page }) => {
  await upload(page);
  const heading = page.locator('.canva-carousel-slide h3');
  const initial = await heading.textContent();
  await page.getByRole('button', { name: 'Previous group' }).click();
  await expect(heading).not.toHaveText(initial ?? '');
  await expect(page.getByRole('button', { name: 'Previous group' })).toBeDisabled();
  await page.getByRole('button', { name: 'Next group' }).click();
  await expect(heading).toHaveText(initial ?? '');
  await page.getByLabel('Jump to group').selectOption('0');
  await expect(page.getByRole('button', { name: 'Previous group' })).toBeDisabled();
});

test('uncertain groups require a teacher decision, not an automatic approval', async ({ page }) => {
  const uncertainRecording = {
    ...canvaRecording,
    steps: [{ type: 'navigate', url: 'https://www.canva.com/' }, ...Array.from({ length: 16 }, () => ({ type: 'click', target: 'main' }))],
  };
  await upload(page, uncertainRecording);
  const finish = page.getByRole('button', { name: 'Finish grouped review' });
  await expect(finish).toBeDisabled();
  const options = page.getByLabel('Jump to group').locator('option');
  const count = await options.count();
  for (let i = 0; i < count; i++) {
    await page.getByLabel('Jump to group').selectOption(String(i));
    if (await page.getByText('Needs teacher review').isVisible().catch(() => false)) {
      await page.getByRole('button', { name: 'Not instructional' }).click();
    }
  }
  await expect(finish).toBeEnabled();
});

test('off-origin Canva Recorder navigation still fails closed', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Continue to Upload' }).click();
  await page.getByLabel('Choose Recorder JSON').setInputFiles({
    name: 'bad-canva.json', mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify({ ...canvaRecording, steps: [...canvaRecording.steps, { type: 'navigate', url: 'https://example.org/' }] })),
  });
  await expect(page.getByRole('heading', { name: 'Picture Perfect stopped safely.' })).toBeVisible();
  await expect(page.getByText(/navigates outside the approved Canva origin/i)).toBeVisible();
});
