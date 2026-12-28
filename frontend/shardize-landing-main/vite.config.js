import process from 'node:process'
import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  // Not prefixed with VITE_, so these never end up in the browser bundle.
  const env = loadEnv(mode, process.cwd(), 'DEV_HTTPS_')

  const https = env.DEV_HTTPS_CERT
    ? { cert: env.DEV_HTTPS_CERT, key: env.DEV_HTTPS_KEY }
    : undefined

  return {
    plugins: [react()],
    server: { https },
    preview: { https },
  }
})
