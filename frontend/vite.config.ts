import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'
import { localPreviewBackend } from './local-preview-backend'

export default defineConfig(({ command, mode }) => {
  const previewEnv = command === 'serve' ? loadEnv(mode, __dirname, 'WYYARD_LOCAL_API_') : {}
  const localProxy = previewEnv.WYYARD_LOCAL_API_PROXY_TARGET
  const apiProxyTarget = localProxy || process.env.VITE_API_PROXY_TARGET || 'http://localhost:8000'
  const previewPython = previewEnv.WYYARD_LOCAL_API_PYTHON

  return {
    plugins: [
      react(),
      tailwindcss(),
      ...(previewPython && localProxy === 'http://127.0.0.1:8007'
        ? [localPreviewBackend(previewPython, path.resolve(__dirname, '../backend'))] : []),
    ],
    resolve: {
      alias: {
        '@': path.resolve(__dirname, './src'),
      },
    },
    server: {
      allowedHosts: ['www.wyteahouse.cn'],
      proxy: {
        '/api': apiProxyTarget,
      },
    },
  }
})
