// 轨迹页的浏览器端（specs/execution-visualization）。
// 结构逻辑全部在服务端：这里只做四件事——搬运片段（去抖取 HTML 整体替换）、
// 保存界面状态（过滤选择、滚动位置）、视图切换与回放驱动。
// 没有脚本时页面直接呈现完整最终过程（含定时刷新兜底），什么都不会缺。

import { connectRun } from "./run-ws.js";

const REFRESH_META_ID = "trace-refresh";
const FETCH_DEBOUNCE_MS = 250;
const FRESH_MARK_MS = 400; // 与 CSS 里 trace-row-in 的时长一致

function maxSeqOf(root) {
  let max = 0;
  root.querySelectorAll(".trace-row").forEach((row) => {
    max = Math.max(max, Number(row.dataset.seq) || 0);
  });
  return max;
}

function currentSection() {
  return document.getElementById("trace");
}

// ------------------------------------------------------------------ 过滤

function populateFilters(section) {
  const rows = [...section.querySelectorAll(".trace-row")];
  const selects = [
    ["stage", "#trace-filter-stage"],
    ["kind", "#trace-filter-kind"],
    ["tool", "#trace-filter-tool"],
  ];
  for (const [key, selector] of selects) {
    const select = section.querySelector(selector);
    if (!select) continue;
    const selected = select.value;
    const values = [...new Set(rows.map((row) => row.dataset[key]).filter(Boolean))];
    select.innerHTML = "";
    const blank = document.createElement("option");
    blank.value = "";
    blank.textContent =
      key === "stage" ? "全部阶段" : key === "kind" ? "全部类型" : "全部工具";
    select.appendChild(blank);
    for (const value of values) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value;
      select.appendChild(option);
    }
    if (values.includes(selected)) select.value = selected;
  }
}

function applyFilters(section) {
  const picks = {};
  section.querySelectorAll(".trace-filter").forEach((select) => {
    if (select.id === "trace-filter-stage") picks.stage = select.value;
    if (select.id === "trace-filter-kind") picks.kind = select.value;
    if (select.id === "trace-filter-tool") picks.tool = select.value;
  });
  section.querySelectorAll(".trace-row").forEach((row) => {
    const visible =
      (!picks.stage || row.dataset.stage === picks.stage) &&
      (!picks.kind || row.dataset.kind === picks.kind) &&
      (!picks.tool || row.dataset.tool === picks.tool);
    row.hidden = !visible;
  });
}

// ------------------------------------------------------------------ 片段搬运

async function refresh(runId, receivedSeq, renderedSeq) {
  const section = currentSection();
  if (!section) return false;
  const response = await fetch(`/runs/${runId}/trace/?until=${receivedSeq}`, {
    headers: { "X-Requested-With": "trace" },
  });
  if (!response.ok) return false;
  const template = document.createElement("template");
  template.innerHTML = await response.text();
  const fresh = template.content.querySelector("#trace");
  if (!fresh) return false;
  // 新出现的时间线行标记 data-fresh：进入动效只对真正的新行播放一次
  fresh.querySelectorAll(".trace-row").forEach((row) => {
    if (Number(row.dataset.seq) > renderedSeq) row.setAttribute("data-fresh", "");
  });
  const scrollY = window.scrollY;
  section.replaceWith(fresh);
  populateFilters(fresh);
  applyFilters(fresh);
  window.scrollTo({ top: scrollY });
  fresh.querySelectorAll("[data-fresh]").forEach((row) => {
    setTimeout(() => row.removeAttribute("data-fresh"), FRESH_MARK_MS);
  });
  if (fresh.dataset.finished === "1") {
    document.getElementById(REFRESH_META_ID)?.remove();
  }
  return true;
}

// ------------------------------------------------------------------ 回放

async function runReplay(runId) {
  const section = currentSection();
  if (!section) return;
  const plan = JSON.parse(section.dataset.replayPlan || "[]");
  let rendered = 0;
  for (const step of plan) {
    // 回放的节奏本身就是信息（哪一步慢）；reduce-motion 只去掉过渡、不压缩步进
    await new Promise((resolve) => setTimeout(resolve, step.ms));
    await refresh(runId, step.seq, rendered);
    rendered = step.seq;
  }
}

// ------------------------------------------------------------------ 入口

function start() {
  const section = currentSection();
  if (!section || section.dataset.bound === "1") return;
  section.dataset.bound = "1";
  const runId = section.dataset.runId;
  const finished = section.dataset.finished === "1";
  let received = maxSeqOf(section);
  let rendered = received;
  let replaying = false;
  let timer = null;

  // 视图切换与过滤绑定在 document 上（事件委托）：片段整体替换后无需重绑
  document.addEventListener("click", (event) => {
    const toggle = event.target.closest("#trace-view-toggle");
    if (toggle) {
      const expanded = document.documentElement.dataset.traceView === "expanded";
      if (expanded) {
        delete document.documentElement.dataset.traceView;
      } else {
        document.documentElement.dataset.traceView = "expanded";
      }
      toggle.setAttribute("aria-pressed", String(!expanded));
      toggle.textContent = expanded ? "展开视图" : "聚合视图";
      return;
    }
    const replay = event.target.closest("#trace-replay");
    if (replay && !replaying) {
      replaying = true;
      replay.disabled = true;
      runReplay(runId).finally(() => {
        replaying = false;
        replay.disabled = false;
      });
    }
  });

  document.addEventListener("change", (event) => {
    if (event.target.matches(".trace-filter")) {
      applyFilters(currentSection() || section);
    }
  });

  if (finished) return; // 终态页面：只保留切换与重放入口

  // 进行中的运行：接实时通道。第一次事件到来时才摘掉无脚本的定时刷新标签——
  // 在此之前标签继续兜底，JS 失效时页面也不会停在旧状态
  connectRun(runId, received, {
    onEvent: (seq) => {
      received = Math.max(received, seq);
      document.getElementById(REFRESH_META_ID)?.remove();
      clearTimeout(timer);
      timer = setTimeout(() => {
        refresh(runId, received, rendered).then((ok) => {
          if (ok) rendered = maxSeqOf(currentSection() || section);
        });
      }, FETCH_DEBOUNCE_MS);
    },
    onTerminal: () => {
      clearTimeout(timer);
      setTimeout(() => refresh(runId, received, rendered), 100);
    },
    getSeen: () => rendered,
  });
}

start();
