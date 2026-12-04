# AGENTS.md — daxiao-calls

## Purpose

Tracker/analysis project for 李大霄's stock market calls (顶底预测、市场预测) — extracting
his verifiable market predictions from video transcripts into a structured, trackable
dataset, presented as a **pure static site (Astro) deployed to Tencent EdgeOne Pages**.
No backend service: all data is generated at build time and committed as JSON.

## Status

Site + pipeline implemented and verified (2026-11-29): 2698 videos → 3904 regex-mode
calls, 8773 index bars, three site sections working (chart modal verification loop
screenshot-verified). LLM quality foundation, annual report and static claim-card routes
are implemented; real LLM re-extraction still requires maintainer credentials. No formal
test suite before `llm-insights`; verification now includes `npm test`, `pnpm build` +
`npx tsc --noEmit`. Lighthouse baseline not yet captured.

**Update 2026-12-01 (`llm-only-extraction`)**: regex recall is **removed**. Extraction is
now LLM full-text direct per video (schema v3, prompt `2026-12-01.1`); without credentials
the pipeline errors out and writes nothing — no regex fallback. The 3904 regex calls and
derived caches were cleared; the site now shows an "LLM 抽取尚未运行" empty state until the
first real LLM run. A 41-video stratified gold set was generated at `data/gold/` but is
**not yet annotated**; full re-extraction is gated on annotation + `npm run eval`.

**Update 2026-12-05 (`site-polish`)**: all four pages render through
`src/layouts/BaseLayout.astro` (shared head/header, hamburger nav below `sm`). The site has
two shapes: with `CALLS` empty it collapses to index chart + stats + 关于数据 (no filters,
empty tables or maintainer instructions in the body; the nav drops links to sections that
are not rendered), and the empty-state copy is now "观点数据生成中". With data, the
timeline / 点位验证 / 图表区 / 名场面 appear. Verified against a throwaway sample dataset
via `SITE_DATA_DIR` (see Conventions).

## Commands

- `pnpm install` / `pnpm dev` / `pnpm build` / `pnpm preview` — Astro site.
- `./update.sh` — canonical publish flow: commit `data/transcripts` → `npm run update`
  (extract → read committed `data/index.json` → `data/*.json` → commit+push → EdgeOne).
  Flags pass through: `--force`, `--no-commit`, `--no-push`. Works standalone on a fresh
  clone (data is committed).
  Private acquisition runs only from `my-spider` and writes directly into the data
  paths below; public collaborators never need crawlers.
- `npm run update` — pipeline only (no network acquisition). Gated on annotated gold
  (`--skip-gate` to bypass; pilot via `npm run extract -- --limit 150`).
  `npm run extract` / `npm run insights` for single steps; `npm run gold` regenerates the
  gold sampling list, `npm run eval` scores extraction against annotated gold
  (exit 1 until `data/gold/templates/*.json` are annotated). `npm test` runs fixture tests.
  `npx tsc --noEmit` — typecheck; no other lint configured.

## Data source

Transcripts live **in this repo** at `data/transcripts/` (committed; monthly
`YYYY-MM.md` files, backfilled 2026-11-29 from the now-frozen sibling repo).

**Update 2026-11-29（项目合并）**: maintainer-private crawlers (NOT part of this
repo) write directly into `data/transcripts/` and `data/index.json`. Transcript data
IS COMMITTED to the repo (user decision 2026-11-29: 数据与站点一体，不 ignore；原始转写随仓库分发).
The canonical flow is: private Bilibili crawl → private index fetch into
`data/index.json` → repo-root `./update.sh` (commit `data/transcripts` → `npm run update`).
The sibling repo `lidaxiao-transcripts` is frozen and will be deleted later; do not rely on it.
Cookies and crawler code MUST never be committed to this repo (.gitignore guards
`secrets/`, `*cookies*`, and crawler state files).

**⚠️ 不可删除 `data/transcripts/manifest.jsonl`**（爬虫断点续跑的事实源，2784 行）。
`data/transcripts/` 同时包含月度 `YYYY-MM.md`（提取输入）和爬虫的 manifest/backup/索引
文件（这些状态文件**本地私有，已 gitignore**），是磁盘上一个不可拆分的整体：
提取管线 MUST 以只读方式使用；任何清理/同步工具 MUST NOT 删除其中的非月度文件，
它们只是不被发布。2026-11-29 曾发生管线清理误删 manifest+backup+索引
的事件（已从冻结归档恢复），勿重蹈。

Format of its monthly files `YYYY-MM.md`:

- YAML frontmatter: `up` (李大霄), `mid` ("2137589551" = bilibili user id), `year`,
  `month`, `videos`, `updated`.
- One `## [YYYY-MM-DD title](bilibili URL)` section per video, then a metadata line:
  `**BV**: BVxxx ｜ **发布**: date ｜ **时长**: mm:ss ｜ **字幕**: ai-zh ｜ [原始出处](URL)`
  (`字幕: ai-zh` = AI-generated subtitles, so transcripts contain ASR errors).
- Transcript body is raw, unpunctuated Chinese ASR text — no sentence boundaries;
  any parsing/segmentation must handle this.

Coverage spans roughly 2022-05 → present, one file per month, sizes from <1KB to ~370KB.

## Conventions

- Content language is Chinese; keep extracted claims (quotes) verbatim in Chinese.
  Meta/documentation may be English or Chinese.
- Stack: **Astro 5 + TypeScript + Tailwind CSS v4 + ECharts (按需注册)**. Data is read at
  build time from `data/*.json`; the site makes zero runtime network requests (only
  user-clicked bilibili links). Charts follow 国内红涨绿跌 (red=up, green=down).
- Pipeline: TypeScript via tsx (`scripts/`); Python crawlers and their dependencies live only in the maintainer-private repo.
  Extraction is LLM-only (regex recall removed 2026-12-01): each video's full transcript +
  BV/date/title goes to the LLM in one request (>8000 chars → overlapping chunks, dedupe by
  quote offset), incremental by BV (`data/manifest.jsonl` cache, gitignored).
  Cache validity also includes transcript hash, Prompt/Schema version and model.
  Claims must pass quote alignment (verbatim or edit distance ≤3 ASR correction, verbatim
  kept in `quote`, corrected text in `corrected`), speaker-attribution and confidence checks;
  `canonicalClaimKey` is code-generated, never model-written; only confirmed 李大霄本人
  semantic calls enter annual stats and `/cards/[id]`.
  LLM extraction via OpenAI-compatible `.env` config (`LLM_BASE_URL/LLM_API_KEY/LLM_MODEL`);
  without a key the pipeline throws and writes nothing (no fallback data of any kind).
- Transcripts live in-repo at `data/transcripts/` (monthly files committed; updated by
  the private crawl → `./update.sh` flow); do not point TRANSCRIPTS_DIR
  back at the frozen sibling repo.
- Treat transcript-derived data as noisy ASR output (`字幕: ai-zh`); every call keeps
  verbatim quote + BV + date provenance; UI surfaces "AI 抽取可能有误" disclaimers.
- Planning artifacts in `openspec/` (initial `init-calls-site`; later `llm-only-extraction`,
  `site-polish`); check off `tasks.md` items as work completes.
- Site shell & tokens: every page uses `src/layouts/BaseLayout.astro` and passes its own
  `nav` list — omit links to sections the page does not render. Visual tokens (字阶
  `text-hero/section/card`, `--spacing-section`, `--color-line`) live in the `@theme` block
  of `src/styles/global.css`. Badges use the `.pill*` classes (real class names, because
  timeline cards are rendered client-side via `innerHTML`). Never put maintainer
  instructions (env names, npm commands, file paths) in page bodies — footer `footnote`
  slot only. `calls.json` is date-ascending; anything labelled "最新在前" must reverse it.
- Animations: CSS + native APIs only (no libraries); every animation MUST respect
  `prefers-reduced-motion`. `.reveal` initial hiding is gated on `html.js` (added by an
  inline script) so content stays visible without JS; canvases carry `.js-only` and pages
  provide `<noscript>` hints.
- Verifying data-dependent UI without touching `data/`: put sample `calls.json` +
  `index.json` in `<tmp>/data`, run `scripts/build-insights.ts` with cwd `<tmp>` (it
  resolves `data/` from cwd) to get real `insights.json`, then
  `SITE_DATA_DIR=<tmp>/data pnpm exec astro build --outDir <out>` and
  `pnpm exec astro preview --outDir <out> --port <n>`.
- Environment fact: the maintainer's macOS has Reduce Motion ON
  (`defaults read com.apple.universalaccess reduceMotion` → 1), so animations are
  deliberately absent on this machine. To check the animated path, emulate
  `prefers-reduced-motion: no-preference`. The in-app browser has no media emulation;
  headless Chrome over the DevTools protocol works (`Emulation.setEmulatedMedia`). Plain
  `--screenshot` runs are not timing-reliable for animation checks.
