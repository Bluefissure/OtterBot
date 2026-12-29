import { createHash, hash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { defineConfig } from 'vite'

const proxy = { '/api': 'http://127.0.0.1:8001' }

export default defineConfig({
  plugins: [{
    name: 'otterbot-service-worker',
    apply: 'build',
    generateBundle: {
      // Vite rewrites dynamic imports during generateBundle. Hash the final bytes.
      order: 'post',
      handler(_, bundle) {
        const worker = readFileSync(new URL('./public/sw.js', import.meta.url), 'utf8')
        const notifications = readFileSync(new URL('./public/hunt-notify.js', import.meta.url))
        const digest = createHash('sha256').update(worker).update(notifications)
        const assets: Record<string, string> = {}
        for (const file of Object.keys(bundle).sort()) {
          const output = bundle[file]
          if (file === 'index.html' && output.type === 'asset') digest.update(output.source)
          if (!/^assets\/[\w.-]+-[\w-]{8}\.(js|css)$/.test(file)) continue
          const bytes = output.type === 'chunk' ? output.code : output.source
          assets[`/${file}`] = `sha256-${hash('sha256', bytes, 'base64')}`
        }
        const version = digest.update(JSON.stringify(assets)).digest('hex').slice(0, 16)
        this.emitFile({
          type: 'asset',
          fileName: 'sw.js',
          source: worker.replace('/*__OTTER_BUILD__*/ null', JSON.stringify({ version, assets })),
        })
      },
    },
  }],
  server: { proxy },
  preview: { proxy },
})
