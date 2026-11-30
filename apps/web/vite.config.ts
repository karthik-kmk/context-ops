import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      "/api/v1": {
        target: "http://127.0.0.1:8000",
        // The backend validates the browser's original Origin header.
        changeOrigin: false,
      },
    },
    fs: {
      // Preserve Vite's default exclusions and serve fixtures only in the separate review server.
      deny: [
        ".env", ".env.*", "*.{crt,pem,key,p12,pfx,cer,der}",
        ".npmrc", ".yarnrc.yml", "**/.git/**", "**/tests/**",
      ],
    },
  },
});
