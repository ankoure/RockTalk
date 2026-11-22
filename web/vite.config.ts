import react from '@vitejs/plugin-react';
import { defineConfig, loadEnv } from 'vite';

import { REQUIRED_SETTINGS } from './src/config';

// In development the app talks to an API on this machine (uvicorn, :8000 by
// default): the dev server passes /api and /tiles through to it, so the
// browser sees one origin, as it does behind CloudFront (#183).
export default defineConfig(({ command, mode }) => {
  const env = loadEnv(mode, new URL('.', import.meta.url).pathname, '');
  // A production build without login settings would be a site nobody can
  // sign in to. web/deploy.sh gets them from Parameter Store.
  const missing = REQUIRED_SETTINGS.filter((k) => !env[k]?.trim());
  if (command === 'build' && mode === 'production' && missing.length) {
    throw new Error(`missing ${missing.join(', ')}: see web/.env.example`);
  }
  const target = env.ROCKTALK_API_ORIGIN || 'http://localhost:8000';
  // changeOrigin: the live site (CloudFront) wants its own Host.
  const proxy = { '/api': { target, changeOrigin: true }, '/tiles': { target, changeOrigin: true } };
  return {
    plugins: [react()],
    server: { port: 5173, strictPort: true, proxy },
    preview: { port: 4173, strictPort: true, proxy },
    build: { sourcemap: true },
  };
});
