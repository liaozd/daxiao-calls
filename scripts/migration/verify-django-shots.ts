/**
 * Django 页面 CDP 截图（unify-django-app task 5.11）。
 *
 * 对运行中的 Django 服务器（127.0.0.1:4180，e2e 数据库已灌入合成数据集）截取
 * 四类页面在 1440×900 与 390×844、reduce 与 no-preference 下的截图，存入
 * docs/migration-reference/django/，供与 Astro 参考截图并排对照。
 */
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '../..');
const OUT = path.join(ROOT, 'docs/migration-reference/django');
const PORT = 4180;
const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900, mobile: false },
  { name: 'mobile', width: 390, height: 844, mobile: true },
];
const MOTIONS = ['reduce', 'no-preference'];

function get(url): Promise<{ status: number; body: string }> {
  return new Promise((resolve, reject) => {
    http.get(url, (res) => {
      let body = '';
      res.on('data', (c) => (body += c));
      res.on('end', () => resolve({ status: res.statusCode ?? 0, body }));
    }).on('error', reject);
  });
}

interface Cdp {
  send(method: string, params?: Record<string, unknown>, sessionId?: string): Promise<Record<string, unknown>>;
  close(): void;
}

function connect(wsUrl: string): Promise<Cdp> {
  const ws = new WebSocket(wsUrl);
  let nextId = 1;
  const pending = new Map<number, { resolve: (v: Record<string, unknown>) => void; reject: (e: Error) => void }>();
  ws.onmessage = (event) => {
    const msg = JSON.parse(String(event.data));
    if (msg.id != null && pending.has(msg.id)) {
      const entry = pending.get(msg.id)!;
      pending.delete(msg.id);
      if (msg.error) entry.reject(new Error(String(msg.error.message)));
      else entry.resolve(msg.result ?? {});
    }
  };
  return new Promise((resolve, reject) => {
    ws.onopen = () =>
      resolve({
        send: (method, params = {}, sessionId) =>
          new Promise((res, rej) => {
            const id = nextId++;
            pending.set(id, { resolve: res, reject: rej });
            ws.send(JSON.stringify(sessionId ? { id, method, params, sessionId } : { id, method, params }));
          }),
        close: () => ws.close(),
      });
    ws.onerror = () => reject(new Error('CDP WebSocket 连接失败'));
  });
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function main(): Promise<void> {
  fs.mkdirSync(OUT, { recursive: true });
  const home = await get(`http://127.0.0.1:${PORT}/`);
  const slimMatch = /<script id="calls-slim" type="application\/json">([\s\S]*?)<\/script>/.exec(home.body);
  const slim = slimMatch ? JSON.parse(slimMatch[1]) : [];
  const firstCard = slim.find((entry) => entry.pub)?.i;
  const pages = ['/', '/report/', '/report/2024/', ...(firstCard ? [`/cards/${firstCard}/`] : [])];

  const profile = fs.mkdtempSync('/tmp/daxiao-dj-chrome-');
  const chrome = spawn(
    CHROME,
    ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run', 'about:blank'],
    { stdio: 'pipe' },
  );
  const wsEndpoint = await new Promise<string>((resolve, reject) => {
    let buffer = '';
    const timer = setTimeout(() => reject(new Error('Chrome 未输出 DevTools 端点')), 15000);
    chrome.stderr!.on('data', (chunk: Buffer) => {
      buffer += chunk.toString();
      const match = /ws:\/\/[^\s]+/.exec(buffer);
      if (match) {
        clearTimeout(timer);
        resolve(match[0]);
      }
    });
  });
  const cdp = await connect(wsEndpoint);

  let shot = 0;
  for (const page of pages) {
    for (const viewport of VIEWPORTS) {
      for (const motion of MOTIONS) {
        const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
        const { sessionId } = await cdp.send('Target.attachToTarget', { targetId, flatten: true });
        const s = sessionId as string;
        await cdp.send('Page.enable', {}, s);
        await cdp.send(
          'Emulation.setDeviceMetricsOverride',
          { width: viewport.width, height: viewport.height, deviceScaleFactor: 1, mobile: viewport.mobile },
          s,
        );
        await cdp.send(
          'Emulation.setEmulatedMedia',
          { features: [{ name: 'prefers-reduced-motion', value: motion === 'reduce' ? 'reduce' : 'no-preference' }] },
          s,
        );
        await cdp.send('Page.navigate', { url: `http://127.0.0.1:${PORT}${page}` }, s);
        await sleep(motion === 'reduce' ? 700 : 2400);
        const { data } = (await cdp.send('Page.captureScreenshot', { format: 'png' }, s)) as { data: string };
        const name = page === '/' ? 'index' : page.replace(/^\//, '').replace(/\/$/, '').replace(/\//g, '-');
        fs.writeFileSync(path.join(OUT, `${name}-${viewport.name}-${motion}.png`), Buffer.from(data, 'base64'));
        shot += 1;
        await cdp.send('Target.closeTarget', { targetId });
      }
    }
  }

  cdp.close();
  chrome.kill();
  console.log(`[verify-django-shots] ${shot} screenshots → ${OUT}`);
}

main().catch((e) => {
  console.error('[verify-django-shots] failed:', e);
  process.exit(1);
});
