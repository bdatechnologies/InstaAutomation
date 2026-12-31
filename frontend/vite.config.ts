import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { loadingShell } from './shell';

export default defineConfig({
  plugins: [react(), tailwindcss(), loadingShell()],
  server: {
    proxy: {
      '/api': 'http://localhost:8000',
      '/widget/doodles': 'http://localhost:8000',
      '/ws': {
        target: 'ws://localhost:8000',
        ws: true,
      },
    },
  },
});
