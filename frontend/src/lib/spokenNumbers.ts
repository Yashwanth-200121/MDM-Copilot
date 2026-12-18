// Spoken numbers to digits, for voice input: the transcriber writes "batch three eight seven two" or "fifty lakh", but
// the chat finds batches and amounts by their digits ("batch 3872", "50 lakh").
// - a run of single digits is read digit by digit: "three eight seven two" -> 3872, "oh four" -> 04
// - otherwise as one number: "fifty" -> 50, "twenty-five" -> 25, "two hundred and ten" -> 210, "fifteen thousand" -> 15000
// A lone "one" .. "nine" stays a word ("one vendor", "two documents" read fine and "one-time" must not change).

const UNITS: Record<string, number> = { zero: 0, oh: 0, one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9 };
const TEENS: Record<string, number> = { ten: 10, eleven: 11, twelve: 12, thirteen: 13, fourteen: 14, fifteen: 15, sixteen: 16,
  seventeen: 17, eighteen: 18, nineteen: 19 };
const TENS: Record<string, number> = { twenty: 20, thirty: 30, forty: 40, fifty: 50, sixty: 60, seventy: 70, eighty: 80, ninety: 90 };
const SCALES: Record<string, number> = { hundred: 100, thousand: 1000 };

const isNum = (w: string) => w in UNITS || w in TEENS || w in TENS || w in SCALES;

function value(words: string[]): string | null {
  if (words.length >= 2 && words.every((w) => w in UNITS)) return words.map((w) => UNITS[w]).join("");
  // read in pairs, like a year: "thirty eight seventy two" -> 38 | 72 -> 3872 (no hundred / thousand in the run)
  if (!words.some((w) => w in SCALES)) {
    const chunks: number[][] = [];
    for (const w of words) {
      const last = chunks[chunks.length - 1];
      const fresh = !last || w in TENS || w in TEENS || last.length === 2 || !(last.length === 1 && last[0] % 10 === 0 && last[0] >= 20);
      const n = UNITS[w] ?? TEENS[w] ?? TENS[w];
      if (fresh) chunks.push([n]); else last.push(n);
    }
    if (chunks.length > 1) return chunks.map((c) => String(c.reduce((a, b) => a + b, 0))).join("");
  }
  let total = 0, cur = 0;
  for (const w of words) {
    if (w in UNITS) cur += UNITS[w];
    else if (w in TEENS) cur += TEENS[w];
    else if (w in TENS) cur += TENS[w];
    else if (w === "hundred") cur = (cur || 1) * 100;
    else if (w === "thousand") { total += (cur || 1) * 1000; cur = 0; }
    else return null;
  }
  return String(total + cur);
}

export function spokenNumbersToDigits(text: string): string {
  // tokens keep their spacing and punctuation; "twenty-five" is split into two number words
  const parts = text.split(/(\s+)/);
  const out: string[] = [];
  let run: { words: string[]; raw: string[]; tail: string } | null = null;
  const flush = () => {
    if (!run) return;
    const lone = run.words.length === 1 && run.words[0] in UNITS;
    const v = lone ? null : value(run.words);
    out.push(v === null ? run.raw.join("") : v + run.tail);
    run = null;
  };
  for (const p of parts) {
    if (/^\s+$/.test(p) || p === "") {
      if (run) run.raw.push(p); else out.push(p);
      continue;
    }
    const m = /^([A-Za-z]+(?:-[A-Za-z]+)?)([.,?!;:]*)$/.exec(p);
    const sub = m ? m[1].toLowerCase().split("-") : [];
    const numeric = m && sub.every(isNum) && !(sub.length === 2 && !(sub[0] in TENS && sub[1] in UNITS));
    const joiner = m && sub.length === 1 && sub[0] === "and" && run && run.words.some((w) => w === "hundred" || w === "thousand");
    if (numeric || joiner) {
      if (run && run.tail) flush();                       // "three, eight" is two numbers
      if (!run) run = { words: [], raw: [], tail: "" };
      if (numeric) run.words.push(...sub);
      run.raw.push(p);
      run.tail = m![2];
      continue;
    }
    // a trailing space belongs outside the number
    if (run) {
      const ws: string[] = [];
      while (run.raw.length && /^\s+$/.test(run.raw[run.raw.length - 1])) ws.unshift(run.raw.pop()!);
      flush();
      out.push(...ws);
    }
    out.push(p);
  }
  if (run) {
    const ws: string[] = [];
    while (run.raw.length && /^\s+$/.test(run.raw[run.raw.length - 1])) ws.unshift(run.raw.pop()!);
    flush();
    out.push(...ws);
  }
  return out.join("");
}
