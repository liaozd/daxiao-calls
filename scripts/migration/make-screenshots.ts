/**
 * 参考截图生成器（unify-django-app task 1.4）。
 *
 * 构建有数据的 Astro 站，经 astro preview 提供服务；headless Chrome 走 CDP
 * （Emulation.setEmulatedMedia 模拟两种 prefers-reduced-motion）截取四类页面
 * 在 1440×900 与 390×844 下的截图，存入 docs/migration-reference/。
 * 供第 5 组与切换前的人工并排对照使用。
 */
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '../..');
const OUT = path.join(ROOT, 'docs/migration-reference');
const PORT = 4179;
const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900, mobile: false },
  { name: 'mobile', width: 390, height: 844, mobile: true },
];
const MOTIONS = ['reduce', 'no-preference'];

function waitForHttp(url: string, timeoutMs: number): Promise<void> {
  const started = Date.now();
  return new Promise((resolve, reject) => {
    const attempt = (): void => {
      http
        .get(url, (res) => {
          res.resume();
          if (res.statusCode === 200) return resolve();
          retry();
        })
        .on('error', retry);
    };
    const retry = (): void => {
      if (Date.now() - started > timeoutMs) return reject(new Error(`preview 未就绪：${url}`));
      setTimeout(attempt, 250);
    };
    attempt();
  });
}

interface Cdp {
  send(method: string, params?: Record<string, unknown>, sessionId?: string): Promise<Record<string, unknown>>;
  on(handler: (msg: { method?: string; params?: Record<string, unknown>; sessionId?: string }) => void): void;
  close(): void;
}

/** 裸 CDP 客户端：Node 22 自带 WebSocket，无需依赖。 */
function connect(wsUrl: string): Promise<Cdp> {
  const ws = new WebSocket(wsUrl);
  let nextId = 1;
  const pending = new Map<number, { resolve: (v: Record<string, unknown>) => void; reject: (e: Error) => void }>();
  const handlers: Array<(msg: { method?: string; params?: Record<string, unknown>; sessionId?: string }) => void> = [];
  ws.onmessage = (event) => {
    const msg = JSON.parse(String(event.data));
    if (msg.id != null && pending.has(msg.id)) {
      const entry = pending.get(msg.id)!;
      pending.delete(msg.id);
      if (msg.error) entry.reject(new Error(`${msg.error.message} (${msg.error.data ?? ''})`));
      else entry.resolve(msg.result ?? {});
      return;
    }
    for (const handler of handlers) handler(msg);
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
        on: (handler) => handlers.push(handler),
        close: () => ws.close(),
      });
    ws.onerror = () => reject(new Error('CDP WebSocket 连接失败'));
  });
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function main(): Promise<void> {
  fs.mkdirSync(OUT, { recursive: true });
  fs.rmSync(path.join(OUT, '*.png'), { force: true });

  // 1) 用既有参考数据构建一份 dist 并起 preview
  const dist = fs.mkdtempSync('/tmp/daxiao-shot-');
  const build = spawnSync(path.join(ROOT, 'node_modules/.bin/astro'), ['build', '--outDir', dist], {
    cwd: ROOT,
    env: { ...process.env, SITE_DATA_DIR: path.join(ROOT, 'backend/tests/fixtures/parity/dataset') },
    stdio: 'pipe',
    encoding: 'utf8',
  });
  if (build.status !== 0) {
    console.error(build.stdout, build.stderr);
    throw new Error('astro build failed');
  }
  const preview = spawn(
    path.join(ROOT, 'node_modules/.bin/astro'),
    ['preview', '--outDir', dist, '--port', String(PORT)],
    { cwd: ROOT, stdio: 'ignore' },
  );
  try {
    await waitForHttp(`http://127.0.0.1:${PORT}/`, 15000);

    // 2) 页面清单来自参考渲染
    const render = JSON.parse(
      fs.readFileSync(path.join(ROOT, 'backend/tests/fixtures/parity/render/with-data.json'), 'utf8'),
    ) as { pages: Array<{ path: string }> };
    const pick = (prefix: string): string => render.pages.find((p) => p.path.startsWith(prefix))!.path;
    const pages = ['/', '/report/', pick('/report/2'), pick('/cards/')];

    // 3) headless Chrome + CDP
    const profile = fs.mkdtempSync('/tmp/daxiao-chrome-');
    const chrome = spawn(
      CHROME,
      [
        '--headless=new',
        '--remote-debugging-port=0',
        `--user-data-dir=${profile}`,
        '--no-first-run',
        '--no-default-browser-check',
        'about:blank',
      ],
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
          await sleep(motion === 'reduce' ? 700 : 2400); // no-preference 下等折线描完
          const { data } = (await cdp.send('Page.captureScreenshot', { format: 'png' }, s)) as { data: string };
          const name = `${page === '/' ? 'index' : page.replace(/^\//, '').replace(/\/$/, '').replace(/[\/]/g, '-')}-${viewport.name}-${motion}.png`;
          fs.writeFileSync(path.join(OUT, name), Buffer.from(data, 'base64'));
          shot += 1;
          await cdp.send('Target.closeTarget', { targetId });
        }
      }
    }
    // 空态首页两张（reduce 态即可）
    const emptyBuild = spawnSync(
      path.join(ROOT, 'node_modules/.bin/astro'),
      ['build', '--outDir', `${dist}-empty`],
      {
        cwd: ROOT,
        env: { ...process.env, SITE_DATA_DIR: path.join(ROOT, 'backend/tests/fixtures/parity/dataset-empty') },
        stdio: 'pipe',
        encoding: 'utf8',
      },
    );
    if (emptyBuild.status !== 0) throw new Error('astro build (empty) failed');
    await cdp.send('Target.createTarget', { url: 'about:blank' }).then(async ({ targetId }) => {
      const { sessionId } = await cdp.send('Target.attachToTarget', { targetId, flatten: true });
      const s = sessionId as string;
      await cdp.send('Page.enable', {}, s);
      for (const viewport of VIEWPORTS) {
        await cdp.send(
          'Emulation.setDeviceMetricsOverride',
          { width: viewport.width, height: viewport.height, deviceScaleFactor: 1, mobile: viewport.mobile },
          s,
        );
        await cdp.send(
          'Emulation.setEmulatedMedia',
          { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] },
          s,
        );
        await cdp.send('Page.navigate', { url: `http://127.0.0.1:${PORT}/` }, s);
        await sleep(700);
        const { data } = (await cdp.send('Page.captureScreenshot', { format: 'png' }, s)) as { data: string };
        fs.writeFileSync(path.join(OUT, `empty-index-${viewport.name}-reduce.png`), Buffer.from(data, 'base64'));
        shot += 1;
      }
      await cdp.send('Target.closeTarget', { targetId });
    });

    cdp.close();
    chrome.kill();
    console.log(`[make-screenshots] ${shot} screenshots → ${OUT}`);
  } finally {
    preview.kill();
  }
}

main().catch((e) => {
  console.error('[make-screenshots] failed:', e);
  process.exit(1);
});
