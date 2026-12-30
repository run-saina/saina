import { build } from 'esbuild'
import { copyFile, mkdir } from 'node:fs/promises'
await mkdir('dist', { recursive: true })
for (const name of ['index.html', 'mark.svg', 'app.webmanifest'])
  await copyFile('frontend/' + name, 'dist/' + name)
await build({
  entryPoints: ['frontend/app.tsx'],
  outdir: 'dist',
  bundle: true,
  minify: true,
  splitting: true,
  format: 'esm',
  target: 'es2022',
  chunkNames: 'chunk-[hash]',
  legalComments: 'linked',
  loader: { '.woff2': 'file' },
  define: { 'process.env.NODE_ENV': '"production"' },
})
