/** A source passage for the side panel: plain text as is, markdown-style table rows ("| a | b |") as a real table,
 *  and "- " / "1. " points as bullet / numbered lists. */

const isRow = (line: string) => line.trim().startsWith("|");
const isRule = (line: string) => /^\s*\|?[\s:|-]+\|?\s*$/.test(line) && line.includes("-");
const BULLET = /^\s*[-•*]\s+/;
const NUMBER = /^\s*(\d+)[.)]\s+/;
const cells = (line: string) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());

type Part =
  | { kind: "text"; text: string }
  | { kind: "table"; head: string[]; rows: string[][] }
  | { kind: "list"; ordered: boolean; start: number; items: string[] };

/** Plain lines, with runs of "- " or "1. " lines pulled out as lists. */
function textParts(lines: string[]): Part[] {
  const parts: Part[] = [];
  let plain: string[] = [];
  const flush = () => {
    const joined = plain.join("\n").trim();
    if (joined) parts.push({ kind: "text", text: joined });
    plain = [];
  };
  for (let i = 0; i < lines.length; ) {
    const re = BULLET.test(lines[i]) ? BULLET : NUMBER.test(lines[i]) ? NUMBER : null;
    if (!re) {
      plain.push(lines[i++]);
      continue;
    }
    flush();
    const start = re === NUMBER ? Number(lines[i].match(NUMBER)![1]) : 1;
    const items: string[] = [];
    while (i < lines.length && re.test(lines[i])) items.push(lines[i++].replace(re, "").trim());
    parts.push({ kind: "list", ordered: re === NUMBER, start, items });
  }
  flush();
  return parts;
}

function split(content: string): Part[] {
  const parts: Part[] = [];
  const lines = content.split("\n");
  for (let i = 0; i < lines.length; ) {
    if (isRow(lines[i])) {
      const block: string[] = [];
      while (i < lines.length && isRow(lines[i])) block.push(lines[i++]);
      const hasHead = block.length > 1 && isRule(block[1]);
      const body = block.filter((l, k) => !(hasHead && k === 1) && !isRule(l)).map(cells);
      parts.push({ kind: "table", head: hasHead ? body[0] : [], rows: hasHead ? body.slice(1) : body });
    } else {
      const text: string[] = [];
      while (i < lines.length && !isRow(lines[i])) text.push(lines[i++]);
      parts.push(...textParts(text));
    }
  }
  return parts;
}

export function Passage({ content }: { content: string }) {
  const parts = split(content);
  if (parts.every((p) => p.kind === "text")) return <pre className="passage">{content}</pre>;
  return (
    <div className="passage">
      {parts.map((p, i) =>
        p.kind === "text" ? (
          <div key={i} className="passage-text">{p.text}</div>
        ) : p.kind === "list" ? (
          p.ordered ? (
            <ol key={i} className="passage-list" start={p.start}>
              {p.items.map((t, k) => <li key={k}>{t}</li>)}
            </ol>
          ) : (
            <ul key={i} className="passage-list">
              {p.items.map((t, k) => <li key={k}>{t}</li>)}
            </ul>
          )
        ) : (
          <div key={i} className="passage-table">
            <table className="tbl">
              {p.head.length > 0 && (
                <thead>
                  <tr>{p.head.map((h, k) => <th key={k}>{h}</th>)}</tr>
                </thead>
              )}
              <tbody>
                {p.rows.map((r, k) => (
                  <tr key={k}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>
                ))}
              </tbody>
            </table>
          </div>
        ),
      )}
    </div>
  );
}
