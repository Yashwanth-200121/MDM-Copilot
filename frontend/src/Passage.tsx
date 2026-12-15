/** A source passage for the side panel: plain text as is, and markdown-style table rows ("| a | b |") as a real table. */

const isRow = (line: string) => line.trim().startsWith("|");
const isRule = (line: string) => /^\s*\|?[\s:|-]+\|?\s*$/.test(line) && line.includes("-");
const cells = (line: string) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());

type Part = { kind: "text"; text: string } | { kind: "table"; head: string[]; rows: string[][] };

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
      const joined = text.join("\n").trim();
      if (joined) parts.push({ kind: "text", text: joined });
    }
  }
  return parts;
}

export function Passage({ content }: { content: string }) {
  const parts = split(content);
  if (!parts.some((p) => p.kind === "table")) return <pre className="passage">{content}</pre>;
  return (
    <div className="passage">
      {parts.map((p, i) =>
        p.kind === "text" ? (
          <div key={i} className="passage-text">{p.text}</div>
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
