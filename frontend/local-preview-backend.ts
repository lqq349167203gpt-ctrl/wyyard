import { spawn, type ChildProcess } from "node:child_process"
import { setTimeout } from "node:timers/promises"
import type { Plugin } from "vite"

const launchPreviewApi = `
from urllib.parse import urlparse

import uvicorn
from app.config.settings import settings

if urlparse(settings.database_url).hostname not in {"localhost", "127.0.0.1", "::1"}:
    raise SystemExit("本地预览后端需要本机 PostgreSQL")

uvicorn.run("app.main:app", host="127.0.0.1", port=8007, reload=True, reload_dirs=["app"])
`

export function localPreviewBackend(python: string, backendDirectory: string): Plugin {
  const healthUrl = "http://127.0.0.1:8007/api/health"
  return {
    name: "wyyard-local-preview-backend",
    configureServer(server) {
      if (server.config.server.port !== 5186) return

      let child: ChildProcess | undefined
      let starting: Promise<boolean> | undefined
      let ready = false
      let closed = false
      const isHealthy = () => fetch(healthUrl, { signal: AbortSignal.timeout(750) })
        .then(response => response.ok, () => false)

      async function ensureBackend() {
        if (await isHealthy()) return true
        if (closed) return false
        if (!child) {
          const backend = spawn(python, ["-B", "-c", launchPreviewApi], {
            cwd: backendDirectory,
            stdio: ["ignore", "ignore", "inherit"],
          })
          child = backend
          const clearBackend = () => {
            if (child !== backend) return
            child = undefined
            ready = false
          }
          backend.once("exit", clearBackend)
          backend.once("error", error => {
            server.config.logger.error(`本地统计后端启动失败：${error.message}`)
            clearBackend()
          })
        }
        const deadline = Date.now() + 12_000
        while (child && !closed && Date.now() < deadline) {
          if (await isHealthy()) return true
          await setTimeout(250)
        }
        return false
      }

      // 首个代理请求等待后端就绪。后端退出后，下次请求会重新启动它。
      server.middlewares.use("/api", (_request, response, next) => {
        if (child && ready) return next()
        starting ??= ensureBackend().finally(() => { starting = undefined })
        void starting.then(healthy => {
          if (healthy) {
            ready = true
            next()
          } else {
            response.statusCode = 503
            response.setHeader("Content-Type", "application/json; charset=utf-8")
            response.end(JSON.stringify({ detail: "本地统计后端启动失败，请查看预览终端。" }))
          }
        }, next)
      })
      server.httpServer?.once("close", () => {
        closed = true
        child?.kill("SIGTERM")
      })
    },
  }
}
