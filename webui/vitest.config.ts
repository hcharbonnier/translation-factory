import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

const localesDir = fileURLToPath(new URL("../locales", import.meta.url));

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@locales": localesDir,
    },
  },
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.tsx"],
    setupFiles: ["./tests/setup.ts"],
  },
});
