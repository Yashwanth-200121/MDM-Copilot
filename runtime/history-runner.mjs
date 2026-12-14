// Agent runner that restores saved chats. CopilotKit's connect replays only the runs this process executed, so after
// a runtime restart a reopened chat would come up empty. When the in-memory store does not know the thread, this
// runner loads GET {backend}/api/threads/{id} with the caller's signed headers (the backend only returns the caller's
// own thread; anything else is a 404 and nothing is replayed) and emits MESSAGES_SNAPSHOT + STATE_SNAPSHOT.
import { InMemoryAgentRunner, ɵGLOBAL_STORE } from "@copilotkit/runtime/v2";
import { Observable } from "rxjs";

export function restoreEvents(thread) {
  const messages = Array.isArray(thread?.messages) ? thread.messages.filter((m) => m && typeof m.id === "string") : [];
  if (messages.length === 0) return [];
  const events = [{ type: "MESSAGES_SNAPSHOT", messages }];
  const state = { ...(thread.state || {}), ...(thread.usage ? { usage: thread.usage } : {}) };
  if (Object.keys(state).length) events.push({ type: "STATE_SNAPSHOT", snapshot: state });
  return events;
}

export class SavedChatRunner extends InMemoryAgentRunner {
  constructor({ backendUrl, fetchImpl = fetch, timeoutMs = 5000, store = ɵGLOBAL_STORE } = {}) {
    super();
    this.backendUrl = String(backendUrl || "").replace(/\/+$/, "");
    this.fetchImpl = fetchImpl;
    this.timeoutMs = timeoutMs;
    this.store = store;
  }

  connect(request) {
    const local = this.store.peek(request.threadId);
    if (local && (local.historicRuns?.length > 0 || local.isRunning || local.stopRequested)) return super.connect(request);
    return new Observable((subscriber) => {
      const ctl = new AbortController();
      const timer = setTimeout(() => ctl.abort(), this.timeoutMs);
      this.load(request, ctl.signal)
        .then((thread) => {
          for (const ev of restoreEvents(thread)) subscriber.next(ev);
          subscriber.complete();
        })
        .catch((err) => {
          if (!ctl.signal.aborted) console.warn(`[history] ${request.threadId}: ${err?.message || err}`);
          subscriber.complete(); // a failed load must not break the chat
        })
        .finally(() => clearTimeout(timer));
      return () => {
        clearTimeout(timer);
        ctl.abort();
      };
    });
  }

  async load(request, signal) {
    if (!this.backendUrl || !request.threadId) return null;
    const r = await this.fetchImpl(`${this.backendUrl}/api/threads/${encodeURIComponent(request.threadId)}`,
      { headers: { ...(request.headers || {}) }, signal });
    if (r.status === 404) return null;
    if (!r.ok) throw new Error(`backend ${r.status}`);
    return r.json();
  }
}
