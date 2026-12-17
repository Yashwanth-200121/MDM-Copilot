import { defaultRehypePlugins } from "streamdown";
import type { StreamdownProps } from "streamdown";

/*
 * Streamdown (the markdown renderer CopilotChat uses for assistant text) memoizes every element
 * (p, li, ul, code, …) and re-renders it only when its hast `node.position` changes. Its last default
 * rehype plugin, rehype-harden, rebuilds every node and drops `position`. Two nodes without a position
 * compare as equal, so while an answer streams each element stays frozen at its first delta: a list
 * shows only its first bullet and every paragraph loses its trailing [S1]/[S2] citation. A fresh mount
 * (re-opening a saved chat) renders correctly. Streamdown's code component also reads `position` to
 * tell inline code from a fenced block.
 *
 * Fix: copy each element's position into a data attribute just before harden, and move it back
 * right after. The plugins and their order are otherwise streamdown's defaults.
 */

type Plugins = NonNullable<StreamdownProps["rehypePlugins"]>;
type Position = { start: { line: number; column: number }; end: { line: number; column: number } };
type HastNode = {
  type: string;
  properties?: Record<string, unknown>;
  position?: Position;
  children?: HastNode[];
};

const POS_KEY = "dataMdmPos";

function walk(node: HastNode, visit: (n: HastNode, parent?: HastNode) => void, parent?: HastNode) {
  visit(node, parent);
  for (const child of node.children ?? []) walk(child, visit, node);
}

function stashPositions() {
  return (tree: HastNode) =>
    walk(tree, (n) => {
      if (n.type === "element" && n.position) n.properties = { ...n.properties, [POS_KEY]: JSON.stringify(n.position) };
    });
}

function restorePositions() {
  return (tree: HastNode) =>
    walk(tree, (n, parent) => {
      if (n.type !== "element") return;
      const raw = n.properties?.[POS_KEY];
      if (typeof raw === "string") {
        n.position = JSON.parse(raw) as Position;
        delete n.properties![POS_KEY];
      } else if (!n.position && parent?.position) {
        // A node harden created (e.g. the span that replaces a blocked link): borrow the parent's
        // position so it still re-renders when the surrounding text grows.
        n.position = parent.position;
      }
    });
}

const { harden, ...rest } = defaultRehypePlugins;

// "[S1]" in an answer becomes a small numbered chip; clicking it opens that source (handled in Chat.tsx).
// Runs last, so sanitize/harden never see it; new nodes take their parent's position (see the note above).
const CITE_RE = /\[(S\d{1,2})\]/g;
const HAS_CITE = /\[S\d{1,2}\]/;
function citations() {
  return (tree: HastNode) =>
    walk(tree, (n) => {
      if (n.type !== "element" || !n.children || ["code", "pre", "a"].includes((n as { tagName?: string }).tagName ?? "")) return;
      const out: HastNode[] = [];
      let changed = false;
      for (const c of n.children) {
        const value = (c as { value?: string }).value;
        if (c.type !== "text" || !value || !HAS_CITE.test(value)) { out.push(c); continue; }
        changed = true;
        let last = 0;
        for (const m of value.matchAll(CITE_RE)) {
          if (m.index! > last) out.push({ type: "text", value: value.slice(last, m.index), position: c.position } as HastNode);
          out.push({ type: "element", tagName: "span", position: n.position,
            properties: { className: ["cite"], dataCite: m[1], title: `Source ${m[1]}: click to read it` },
            children: [{ type: "text", value: m[1].slice(1), position: n.position } as HastNode] } as HastNode);
          last = m.index! + m[0].length;
        }
        if (last < value.length) out.push({ type: "text", value: value.slice(last), position: c.position } as HastNode);
      }
      if (changed) n.children = out;
    });
}

export const assistantRehypePlugins: Plugins = [
  ...Object.values(rest),
  stashPositions as never,
  harden,
  restorePositions as never,
  citations as never,
];
