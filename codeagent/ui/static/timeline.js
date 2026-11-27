/** Journal history first, then the live events it does not hold yet, each event once by id. */
export function mergeEvents(history, live) {
  const merged = [...history];
  const known = new Set(history.map((event) => event.id));
  for (const event of live) {
    if (known.has(event.id)) continue;
    known.add(event.id);
    merged.push(event);
  }
  return merged;
}

/**
 * The events of the session the dialog shows.
 * States: "idle" (no session), "loading" (history fetch in flight: live events are buffered),
 * "ready" (history merged: live events append once each).
 */
export class SessionFeed {
  constructor() {
    this.state = "idle";
    this.sessionId = null;
    this.events = [];
    this.buffered = [];
  }

  begin(sessionId) {
    this.sessionId = sessionId;
    this.state = sessionId ? "loading" : "idle";
    this.events = [];
    this.buffered = [];
  }

  receive(event) {
    if (this.state === "idle" || event.session_id !== this.sessionId) return false;
    if (this.state === "loading") {
      this.buffered.push(event);
      return false;
    }
    if (this.events.some((known) => known.id === event.id)) return false;
    this.events.push(event);
    return true;
  }

  load(sessionId, history) {
    if (sessionId !== this.sessionId || this.state === "idle") return false;
    this.events = mergeEvents(history, this.state === "loading" ? this.buffered : this.events);
    this.buffered = [];
    this.state = "ready";
    return true;
  }
}

/**
 * The stream connection. States: "connecting" (first attempt), "live", "lost".
 * Returns the next state and whether the page must re-read what it missed while the link was down.
 */
export function nextLink(state, signal) {
  if (signal === "error") return { state: "lost", resync: false };
  if (signal === "open") return { state: "live", resync: state === "lost" };
  return { state, resync: false };
}
