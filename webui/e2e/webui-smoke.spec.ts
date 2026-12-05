import { expect, test } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { installApiMock, SMOKE_TITLE, SMOKE_WORK_ID, type MockState } from "./apiMock";

const FIXTURE = fileURLToPath(new URL("./fixtures/smoke-book.txt", import.meta.url));

test("import -> liste/pipeline -> export, sans backend ni appel LLM", async ({ page }) => {
  const state: MockState = { exportStarted: false, unexpected: [] };
  await installApiMock(page, state);

  // 1. Import d'un fichier synthétique déterministe.
  await page.goto("/import");
  await expect(page.getByRole("heading", { level: 1, name: /Add a book|Import/ })).toBeVisible();
  await page.locator('input[type="file"]').setInputFiles(FIXTURE);
  await page.getByRole("button", { name: /Import the book/ }).click();

  await expect(page.getByRole("heading", { name: /Import report/ })).toBeVisible();
  await expect(page.getByText("2 chapters imported from a synthetic fixture.")).toBeVisible();
  await expect(page.getByText("chapters: 2")).toBeVisible();

  // 2. L'œuvre est visible dans la liste puis dans la vue pipeline.
  await page.getByRole("link", { name: /My books|Dashboard/ }).click();
  await expect(page).toHaveURL(/\/$/);
  const workLink = page.getByRole("link", { name: SMOKE_TITLE });
  await expect(workLink).toBeVisible();
  await workLink.click();

  await expect(page).toHaveURL(new RegExp(`/works/${SMOKE_WORK_ID}$`));
  await expect(page.getByRole("heading", { level: 1, name: SMOKE_TITLE })).toBeVisible();
  await expect(
    page.getByRole("navigation", { name: "Work sections" }).getByRole("link", { name: /Steps|Pipeline/ }),
  ).toBeVisible();

  // 3. Déclenchement de l'export puis téléchargement de l'artefact.
  await page
    .getByRole("navigation", { name: "Work sections" })
    .getByRole("link", { name: /Export/ })
    .click();
  await expect(page).toHaveURL(new RegExp(`/works/${SMOKE_WORK_ID}/export$`));
  await page.getByRole("button", { name: /Run the export/ }).click();

  await expect(page.getByText(/Export started/)).toBeVisible();
  const downloadLink = page.getByRole("link", { name: /Download the EPUB/ });
  await expect(downloadLink).toBeVisible();

  const downloadPromise = page.waitForEvent("download");
  await downloadLink.click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe("smoke-work.epub");

  // Aucun endpoint non mocké : le test n'a jamais contacté de service réel.
  expect(state.unexpected).toEqual([]);
});
