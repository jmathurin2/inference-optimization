// HDDB dashboard static file server (Phase 1, plan Task 6a).
// ESM, serve-handler, no watcher, no runtime API — reads only what is mounted
// at PUBLIC_DIR (default /data: index.html + dashboard.json).
"use strict";
import http from "node:http";
import serveHandler from "serve-handler";

const PORT = Number(process.env.PORT || 8080);
const PUBLIC_DIR = process.env.PUBLIC_DIR || "/data";

const server = http.createServer((req, res) => {
  serveHandler(req, res, {
    public: PUBLIC_DIR,
    cleanUrls: false,
    directoryListing: false,
    rewrites: [{ source: "/", destination: "/index.html" }],
    headers: [
      {
        source: "**/*.json",
        headers: [{ key: "Cache-Control", value: "no-cache" }],
      },
      {
        // 2026-09-15 user feedback: every page load/refresh must show the
        // freshest snapshot. serve-handler sets a default max-age on static
        // files, so without this the browser can hold index.html (and its
        // embedded JS) for up to an hour. no-store => always revalidate.
        source: "**/*.html",
        headers: [{ key: "Cache-Control", value: "no-store" }],
      },
    ],
  });
});

server.listen(PORT, "0.0.0.0", () => {
  console.log(`dashboard static server listening on ${PORT}, public=${PUBLIC_DIR}`);
});