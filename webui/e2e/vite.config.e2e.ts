import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

/**
 * Configuration Vite dédiée au smoke test.
 *
 * Elle reprend le strict nécessaire de `webui/vite.config.ts` (React, Tailwind,
 * alias des bundles de langue) mais **sans proxy `/api`** : si un appel API
 * échappait aux mocks Playwright, il ne pourrait pas atteindre un backend réel.
 */
const localesDir = fileURLToPath(new URL("../../locales", import.meta.url));

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@locales": localesDir,
    },
  },
  server: {
    fs: {
      allow: [".."],
    },
  },
});
