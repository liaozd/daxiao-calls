// 运行事件的实时通道（specs/execution-visualization「断线续看与回放」）。
// 职责只有三件：连接、游标、重连。事件正文不经过这里 —— 推送只是触发器，
// 消费者收到序号后自己去片段端点回读，与断线回放共用同一游标语义。

// 重连退避：0.5s 起步指数翻倍，封顶 15s；连接成功即清零。
const BACKOFF_CAP_MS = 15000;

export function connectRun(runId, seen, { onEvent, onTerminal, getSeen }) {
  let cursor = seen;
  let closed = false;
  let attempts = 0;
  let socket = null;
  let timer = null;

  const open = () => {
    if (closed) return;
    socket = new WebSocket(`/ws/runs/${runId}/?seen=${cursor}`);
    socket.onopen = () => {
      attempts = 0;
    };
    socket.onmessage = (frame) => {
      let data;
      try {
        data = JSON.parse(frame.data);
      } catch {
        return; // 非约定帧不处理，连接保持
      }
      if (data.type === "run_event") {
        cursor = Math.max(cursor, data.seq);
        onEvent(data.seq);
      } else if (data.type === "run_terminal") {
        closed = true;
        onTerminal(data);
        socket.close();
      }
    };
    socket.onclose = () => {
      if (closed) return;
      attempts += 1;
      const delay = Math.min(BACKOFF_CAP_MS, 500 * 2 ** Math.min(attempts, 5));
      timer = setTimeout(open, delay);
    };
  };

  // 回到前台时主动补发：游标取「已渲染进页面」的序号而不是「已收到」的——
  // 若一次片段请求失败过，两者之间的事件会被服务端按游标语义补上
  document.addEventListener("visibilitychange", () => {
    if (
      document.visibilityState === "visible" &&
      !closed &&
      socket &&
      socket.readyState === WebSocket.OPEN
    ) {
      const seen = getSeen ? getSeen() : cursor;
      if (seen <= cursor) {
        socket.send(JSON.stringify({ action: "replay", seen }));
      }
    }
  });

  open();
  return {
    close: () => {
      closed = true;
      if (timer) clearTimeout(timer);
      if (socket) socket.close();
    },
  };
}
