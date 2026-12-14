import { test, expect } from '@playwright/test';

test.describe('Checkout', () => {
  test('rejects expired code @tc: C4005', async ({ page }) => {
    await page.goto('/checkout');
  });

  test('accepts a valid code', async ({ page }) => {
    await page.goto('/checkout');
  });
});

test.describe('Promotions', () => {
  test('applies a percentage discount', async ({ page }) => {
    await page.goto('/promos');
  });
});

test.beforeEach(async ({ page }) => {
  await page.goto('/');
});
