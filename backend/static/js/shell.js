// 全站外壳脚本（unify-django-app task 5.2）。
// 移植自 BaseLayout.astro：菜单开合、板块淡入、数字滚动。
// 动效仅 CSS 与原生 API，且必须尊重 prefers-reduced-motion；禁用 JS 时内容完整可见。

// ---- 移动端菜单：原生 button + aria-expanded，点击任一链接后收起 ----
const toggle = document.getElementById('nav-toggle');
const menu = document.getElementById('nav-menu');
const iconOpen = document.getElementById('nav-icon-open');
const iconClose = document.getElementById('nav-icon-close');
let open = false;

function setOpen(next) {
  open = next;
  menu.classList.toggle('hidden', !open);
  iconOpen.classList.toggle('hidden', open);
  iconClose.classList.toggle('hidden', open);
  toggle.setAttribute('aria-expanded', String(open));
  toggle.setAttribute('aria-label', open ? '关闭导航菜单' : '打开导航菜单');
}

if (toggle && menu) {
  toggle.addEventListener('click', () => setOpen(!open));
  for (const link of menu.querySelectorAll('.nav-link')) {
    link.addEventListener('click', () => setOpen(false));
  }
}

// ---- 板块淡入：进入视口时加 .is-visible ----
const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const revealEls = document.querySelectorAll('.reveal');
if (reduceMotion || !('IntersectionObserver' in window)) {
  for (const el of revealEls) el.classList.add('is-visible');
} else {
  const io = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        entry.target.classList.add('is-visible');
        io.unobserve(entry.target);
      }
    },
    { rootMargin: '0px 0px -8% 0px' },
  );
  for (const el of revealEls) io.observe(el);
}

// ---- 数字滚动：[data-count] 进入视口后从 0 缓动到目标值 ----
function formatNumber(value, decimals) {
  return value.toLocaleString('zh-CN', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

function animateCount(el) {
  const target = Number(el.dataset.count);
  const decimals = Number(el.dataset.decimals ?? 0);
  if (!Number.isFinite(target)) return;
  const duration = 900;
  const start = performance.now();
  const easeOut = (t) => 1 - Math.pow(1 - t, 3);
  function frame(now) {
    const t = Math.min(1, (now - start) / duration);
    el.textContent = formatNumber(target * easeOut(t), decimals);
    if (t < 1) requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
}

const countEls = document.querySelectorAll('[data-count]');
if (reduceMotion || !('IntersectionObserver' in window)) {
  for (const el of countEls) {
    const decimals = Number(el.dataset.decimals ?? 0);
    el.textContent = formatNumber(Number(el.dataset.count), decimals);
  }
} else {
  const io = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        animateCount(entry.target);
        io.unobserve(entry.target);
      }
    },
    { threshold: 0.4 },
  );
  for (const el of countEls) io.observe(el);
}
