import { Fragment } from "react";

const CITE = /\[([A-Za-z0-9_.:§/-]+(?:\s*,\s*[A-Za-z0-9_.:§/-]+)*)\]/g;

export function citeClass(id: string) {
  if (id.startsWith("KHN")) return "cite policy";
  return "cite";
}

export function Cited({ text, onCite }: { text?: string | null; onCite: (id: string) => void }) {
  if (!text) return null;
  const parts: (string | JSX.Element)[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  CITE.lastIndex = 0;
  let k = 0;
  while ((m = CITE.exec(text))) {
    if (m.index > last) parts.push(text.slice(last, m.index));
    for (const id of m[1].split(",").map((s) => s.trim())) {
      if (!id.includes(":") && !id.startsWith("KHN")) {
        parts.push(`[${id}]`);
        continue;
      }
      parts.push(
        <button key={k++} className={citeClass(id)} onClick={() => onCite(id)} title="Open source passage">
          {shortId(id)}
        </button>,
      );
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return (
    <>
      {parts.map((p, i) => (
        <Fragment key={i}>{p}</Fragment>
      ))}
    </>
  );
}

export function shortId(id: string) {
  return id.replace(/^fda-shortage:/, "shortage:").replace(/^fda:/, "");
}

export function CiteList({ ids, onCite }: { ids?: string[]; onCite: (id: string) => void }) {
  if (!ids?.length) return null;
  return (
    <span>
      {ids.map((id) => (
        <button key={id} className={citeClass(id)} onClick={() => onCite(id)}>
          {shortId(id)}
        </button>
      ))}
    </span>
  );
}
