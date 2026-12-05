import { expect, test } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { installApiMock, SMOKE_TITLE, SMOKE_WORK_ID, type MockState } from "./apiMock";

const FIXTURE = fileURLToPath(new URL("./fixtures/smoke-book.txt", import.meta.url));

test("import -> liste/pipeline -> export, sans backend ni appel LLM", async ({
  page,
  context,
}) => {
  // Aucune requête HTTP(S) hors du serveur de test ne peut partir : le test ne
  // doit jamais joindre un service réel, même par accident.
  await context.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    const local = url.hostname === "127.0.0.1" || url.hostname === "localhost";
    if ((url.protocol === "http:" || url.protocol === "https:") && !local) {
      await route.abort();
      return;
    }
    await route.continue();
  });

  const state: MockState = {
    ingestDone: false,
    ingestBody: "",
    exportStarted: false,
    unexpected: [],
  };
  await installApiMock(page, state);

  // 1. Import d'un fichier synthétique déterministe.
  await page.goto("/import");
  await expect(page.locator("main h1")).toBeVisible();
  await page.locator('input[type="file"]').setInputFiles(FIXTURE);

  // Seul bouton primaire de l'écran d'import.
  await page.locator("main button.bg-accent").click();

  // Le rapport d'import n'existe qu'après une ingestion terminée : son lien vers
  // l'œuvre est donc une assertion structurelle (indépendante des libellés).
  const openWork = page.locator(`main a[href="/works/${SMOKE_WORK_ID}"]`);
  await expect(openWork).toBeVisible();
  await expect(page.getByText("2 chapters imported from a synthetic fixture.")).toBeVisible();
  expect(state.ingestBody).toContain('name="file"');
  expect(state.ingestBody).toContain('filename="smoke-book.txt"');

  // 2. L'œuvre apparaît dans la liste (vide avant l'import), puis dans la vue
  //    pipeline. Navigation par URL pour ne pas dépendre du libellé du menu.
  await page.goto("/");
  const workLink = page.locator(`main a[href="/works/${SMOKE_WORK_ID}"]`);
  await expect(workLink).toBeVisible();
  await workLink.click();

  await expect(page).toHaveURL(new RegExp(`/works/${SMOKE_WORK_ID}$`));
  await expect(page.locator("main h1")).toHaveText(SMOKE_TITLE);
  await expect(page.locator(`nav a[href="/works/${SMOKE_WORK_ID}"]`)).toBeVisible();
  await expect(page.locator(`nav a[href="/works/${SMOKE_WORK_ID}/export"]`)).toBeVisible();

  // 3. Export : navigation directe vers la route (chargement complet), pour ne
  //    pas dépendre de la transition DOM entre la vue pipeline et l'export.
  await page.goto(`/works/${SMOKE_WORK_ID}/export`);
  await expect(page.locator("main button.bg-accent")).toHaveCount(1);

  const artifactLink = page.locator('main a[href="/api/artifacts/smoke-work.epub"]');
  await expect(artifactLink).toHaveCount(0);

  // Seul bouton primaire de l'écran d'export.
  await page.locator("main button.bg-accent").click();
  await expect(artifactLink).toBeVisible();
  expect(state.exportStarted).toBe(true);

  const downloadPromise = page.waitForEvent("download");
  await artifactLink.first().click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe("smoke-work.epub");

  // Aucun endpoint non mocké : le test n'a jamais contacté de service réel.
  expect(state.unexpected).toEqual([]);
});
