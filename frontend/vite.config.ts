import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { fileURLToPath } from 'node:url'

const r = (p: string) => fileURLToPath(new URL(p, import.meta.url))

export default defineConfig({
  base: './',
  plugins: [react()],
  build: { rollupOptions: {
    input: { main: r('./index.html'), smoke: r('./smoke.html'), salad: r('./salad.html') },
    // Stable vendor chunks: React and the three.js core change far less often than app code,
    // so they stay cached between deploys. three/examples stays with whichever page uses it.
    output: { codeSplitting: { groups: [
      { name: 'react', test: /node_modules[\\/](react|react-dom|scheduler)[\\/]/ },
      { name: 'three', test: /node_modules[\\/]three[\\/]build[\\/]/ },
    ] } },
  } },
})
