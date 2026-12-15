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

export const assistantRehypePlugins: Plugins = [
  ...Object.values(rest),
  stashPositions as never,
  harden,
  restorePositions as never,
];
