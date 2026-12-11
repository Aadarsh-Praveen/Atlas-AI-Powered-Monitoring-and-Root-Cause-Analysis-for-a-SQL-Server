// Vitest, as in Next.js's testing guide (JavaScript variant): React's plugin, a browser-like
// DOM (jsdom). Files that only run on the server say `// @vitest-environment node` at the top.
// Vitest can't render async server components, so pages are checked by hand (Phase 8, Part C).
//
// envDir: tests/ (which has no .env file), so a test run never reads .env.local: Vite would
// otherwise load the .env files of this folder, and tests need none of those values.

import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  envDir: "tests",
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.{js,jsx}"],
  },
});
