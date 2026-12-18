// Voice input for the message box: the microphone, cleaned by the browser (noise suppression, echo cancellation,
// automatic gain), is streamed as 24 kHz 16-bit PCM to OpenAI's realtime transcription (gpt-live-transcribe).
// The backend mints a one-minute client secret (POST /api/voice/session), so the API key never reaches the browser.
// Words arrive live while the user speaks; stopping commits the audio and waits for the final, corrected text.
import { backend } from "./api";
import { spokenNumbersToDigits } from "./spokenNumbers";

const REALTIME_URL = "wss://api.openai.com/v1/realtime?intent=transcription";
const RATE = 24000;

// Runs on the audio thread: downmixes to mono, resamples from the device rate to 24 kHz (linear interpolation; the
// mic context keeps the device's own rate because Firefox can't connect a mic to a context at another rate),
// converts to 16-bit PCM and posts ~100 ms chunks plus the input level for the button's meter.
const WORKLET = `
class PcmCapture extends AudioWorkletProcessor {
  constructor() { super(); this.step = sampleRate / ${RATE}; this.t = 1; this.prev = 0; this.out = new Int16Array(${RATE / 10}); this.n = 0; this.peak = 0; }
  process(inputs) {
    const ch = inputs[0];
    if (!ch || !ch[0]) return true;
    const x = ch[0];
    for (let i = 0; i < x.length; i++) this.peak = Math.max(this.peak, Math.abs(x[i]));
    // t counts input samples from the previous block's last one (t = 0) to this block's (t = x.length); each output
    // sample interpolates between the two input samples around t
    while (this.t < x.length) {
      const i = Math.floor(this.t), f = this.t - i;
      const a = i === 0 ? this.prev : x[i - 1], b = x[i];
      const s = a + (b - a) * f;
      this.out[this.n++] = Math.max(-1, Math.min(1, s)) * 0x7fff;
      if (this.n === this.out.length) { this.port.postMessage({ pcm: this.out.buffer.slice(0), level: this.peak }); this.n = 0; this.peak = 0; }
      this.t += this.step;
    }
    this.t -= x.length;
    this.prev = x[x.length - 1];
    return true;
  }
}
registerProcessor("pcm-capture", PcmCapture);
`;

function toBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

export type VoiceHandlers = {
  onText: (text: string) => void;          // the words so far, while speaking
  onLevel?: (level: number) => void;       // 0..1, ~10 times a second
  onError: (message: string) => void;
};

export class VoiceSession {
  private ws: WebSocket | null = null;
  private stream: MediaStream | null = null;
  private ctx: AudioContext | null = null;
  private node: AudioWorkletNode | null = null;
  private pending: string[] = [];           // audio captured before the connection opened
  private sent = 0;
  private order: string[] = [];             // item ids in the order the audio was committed
  private deltas = new Map<string, string>();
  private finals = new Map<string, string>();
  private done: (() => void) | null = null;
  private closed = false;

  constructor(private h: VoiceHandlers) {}

  static supported(): boolean {
    return typeof window !== "undefined" && !!navigator.mediaDevices?.getUserMedia && "AudioWorkletNode" in window && "WebSocket" in window;
  }

  async start(): Promise<void> {
    // 1. the microphone first, so the permission prompt comes before anything is spent. The browser's own
    //    processing does the first pass of noise removal; OpenAI's near-field noise reduction does the second.
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { noiseSuppression: true, echoCancellation: true, autoGainControl: true, channelCount: 1 },
      });
    } catch (e) {
      const name = (e as DOMException)?.name;
      throw new Error(name === "NotAllowedError" ? "Microphone access is blocked. Allow it in the browser's site settings to use voice."
        : name === "NotFoundError" ? "No microphone was found." : "Couldn't open the microphone.");
    }
    if (this.closed) return this.release();
    // 2. capture starts at once; chunks wait in `pending` until the connection is open, so no words are lost
    this.ctx = new AudioContext();
    const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
    try {
      await this.ctx.audioWorklet.addModule(url);
    } finally {
      URL.revokeObjectURL(url);
    }
    this.node = new AudioWorkletNode(this.ctx, "pcm-capture");
    this.node.port.onmessage = (ev) => {
      const { pcm, level } = ev.data as { pcm: ArrayBuffer; level: number };
      this.h.onLevel?.(Math.min(1, level * 1.6));
      this.sendAudio(toBase64(pcm));
    };
    this.ctx.createMediaStreamSource(this.stream).connect(this.node);
    // 3. a short-lived secret from the backend, then the connection
    const r = await backend<{ client_secret?: string; detail?: string }>("/api/voice/session", { method: "POST" });
    if (this.closed) return this.release();
    if (r.status !== 200 || !r.body.client_secret) {
      this.release();
      throw new Error(r.body.detail || "Voice input isn't available right now.");
    }
    const ws = new WebSocket(REALTIME_URL, ["realtime", `openai-insecure-api-key.${r.body.client_secret}`]);
    this.ws = ws;
    ws.onopen = () => { for (const a of this.pending.splice(0)) this.append(a); };
    ws.onmessage = (m) => this.onEvent(JSON.parse(String(m.data)));
    ws.onerror = () => { if (!this.closed) this.h.onError("Lost the connection to the speech service."); };
    ws.onclose = () => { this.ws = null; this.done?.(); };
  }

  /** Stop listening and return the final text (or what was heard so far if the service is slow). */
  async stop(): Promise<string> {
    this.closed = true;
    this.release();
    const ws = this.ws;
    if (ws && ws.readyState === WebSocket.CONNECTING) await new Promise((r) => { ws.addEventListener("open", r, { once: true }); setTimeout(r, 3000); });
    if (ws && ws.readyState === WebSocket.OPEN && this.sent > 0) {
      for (const a of this.pending.splice(0)) this.append(a);
      await new Promise<void>((resolve) => {
        this.done = resolve;
        ws.send(JSON.stringify({ type: "input_audio_buffer.commit" }));
        setTimeout(resolve, 6000);
      });
    }
    this.ws?.close();
    return this.text();
  }

  /** Stop without a result (Escape, or leaving the chat). */
  cancel(): void {
    this.closed = true;
    this.release();
    this.ws?.close();
  }

  private sendAudio(b64: string) {
    if (this.ws?.readyState === WebSocket.OPEN) this.append(b64);
    else if (!this.ws || this.ws.readyState === WebSocket.CONNECTING) this.pending.push(b64);
  }

  private append(b64: string) {
    this.ws!.send(JSON.stringify({ type: "input_audio_buffer.append", audio: b64 }));
    this.sent++;
  }

  private onEvent(ev: { type: string; item_id?: string; delta?: string; transcript?: string; error?: { message?: string } }) {
    const id = ev.item_id || "_";
    if (ev.type === "conversation.item.input_audio_transcription.delta") {
      if (!this.order.includes(id)) this.order.push(id);
      this.deltas.set(id, (this.deltas.get(id) || "") + (ev.delta || ""));
      this.h.onText(this.text());
    } else if (ev.type === "conversation.item.input_audio_transcription.completed") {
      if (!this.order.includes(id)) this.order.push(id);
      this.finals.set(id, ev.transcript || "");
      this.h.onText(this.text());
      if (this.closed && this.order.every((k) => this.finals.has(k))) this.done?.();
    } else if (ev.type === "conversation.item.input_audio_transcription.failed" || ev.type === "error") {
      if (/buffer too small|empty/i.test(ev.error?.message || "")) { this.done?.(); return; }   // stopped before speaking
      this.h.onError("The speech service couldn't transcribe that. Please try again.");
      this.done?.();
    }
  }

  private text(): string {
    const raw = this.order.map((k) => this.finals.get(k) ?? this.deltas.get(k) ?? "").join(" ").replace(/\s+/g, " ").trim();
    return spokenNumbersToDigits(raw);
  }

  private release() {
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    this.node?.disconnect();
    this.node = null;
    this.ctx?.close().catch(() => {});
    this.ctx = null;
  }
}
