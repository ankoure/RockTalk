import react from '@vitejs/plugin-react';
import { defineConfig, loadEnv } from 'vite';

// In development the app talks to an API on this machine (uvicorn, :8000 by
// default): the dev server passes /api and /tiles through to it, so the
// browser sees one origin, as it will behind CloudFront (#183).
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, new URL('.', import.meta.url).pathname, '');
  const target = env.ROCKTALK_API_ORIGIN || 'http://localhost:8000';
  const proxy = { '/api': { target }, '/tiles': { target } };
  return {
    plugins: [react()],
    server: { port: 5173, strictPort: true, proxy },
    preview: { port: 4173, strictPort: true, proxy },
    build: { sourcemap: true },
  };
});
