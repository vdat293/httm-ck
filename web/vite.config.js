import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";
import { Agent } from "node:https";
import { X509Certificate } from "node:crypto";

const port = Number(process.env.TEST_SERVER_PORT || 8099);
function developmentServer() {
  const directory = "../backend/storage/mobile-private/";
  const ca = new X509Certificate(readFileSync(directory + "station-ca.cer")).toString();
  const target = "https://127.0.0.1:" + port;
  const agent = new Agent({ ca });
  return {
    host: "127.0.0.1",
    https: { cert: readFileSync(directory + "station.pem"), key: readFileSync(directory + "station.key") },
    hmr: false,
    proxy: {
      "/mobile": { target, agent },
      "/api": { target, agent },
      "/ws": { target, agent, ws: true },
    },
  };
}

export default defineConfig(({ command }) => ({
  plugins: [react()],
  build: { manifest: true },
  server: command === "serve" ? developmentServer() : undefined,
}));
