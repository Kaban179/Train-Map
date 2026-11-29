import { defineConfig } from "vite";
export default defineConfig({
  build: { manifest: true },
  server: {
    proxy: Object.fromEntries(
      ["/api", "/styles", "/geometry"].map((path) => [
        path,
        "http://127.0.0.1:8000",
      ]),
    ),
  },
});
