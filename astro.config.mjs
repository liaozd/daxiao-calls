import { defineConfig } from 'astro/config';
import tailwindcss from '@tailwindcss/vite';

// 纯静态站：数据构建期读入，运行时零外部请求（见 openspec specs/calls-site）
export default defineConfig({
  vite: {
    plugins: [tailwindcss()],
  },
});
