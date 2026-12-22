/// <reference types="vitest" />
import { defineConfig, type ProxyOptions } from "vite";
import react from "@vitejs/plugin-react";

// The dev server proxies /api to the backend so the browser sees one origin (CORS stays disabled).
// `vite preview` (used by `npm run lan` for phone access, docs/phone-access.md) inherits the same proxy.
// The backend (Uvicorn) trusts X-Forwarded-For from 127.0.0.1, where this proxy connects from. A client's own
// forwarding headers are therefore dropped: otherwise a phone on the LAN could pick a new address for each sign-in
// attempt and never reach the lockout (D59, tests/e2e/test_lan_proxy.py).
const CLIENT_FORWARDING_HEADERS = ["x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-forwarded-port",
  "x-real-ip", "forwarded"];
const proxy: Record<string, ProxyOptions> = {
  "/api": {
    target: process.env.BACKEND_URL ?? "http://127.0.0.1:8000",
    changeOrigin: false,
    xfwd: false,
    configure: (server) => {
      server.on("proxyReq", (req) => CLIENT_FORWARDING_HEADERS.forEach((h) => req.removeHeader(h)));
    },
  },
};

// The same response headers nginx adds in the Docker image (frontend/nginx.conf).
const headers = {
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "no-referrer",
};

export default defineConfig({
  plugins: [react()],
  server: { port: 3000, proxy, headers },
  preview: { port: 3000, proxy, headers },
  test: { environment: "jsdom", setupFiles: ["./src/setupTests.ts"], globals: true },
});
