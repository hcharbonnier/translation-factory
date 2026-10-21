import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Les bundles d'interface vivent à la racine du dépôt (`locales/`) : le backend
// les lit pour traduire une langue supplémentaire, le front les importe pour
// l'affichage (l'anglais est donc disponible sans appel réseau).
const localesDir = fileURLToPath(new URL("../locales", import.meta.url));

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@locales": localesDir,
    },
  },
  server: {
    proxy: { "/api": "http://127.0.0.1:8000" },
    fs: {
      // le bundle d'interface est hors de `webui/` : on l'autorise en dev.
      allow: [".."],
    },
  },
});
