import { memo, useEffect, useId, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

let renderer;

function loadMermaid() {
  renderer ??= import("mermaid").then(({ default: mermaid }) => {
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      htmlLabels: false,
      suppressErrorRendering: true,
    });
    return mermaid;
  });
  return renderer;
}

function MermaidDiagram({ source }) {
  const id = `chat-diagram-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const [result, setResult] = useState(null);

  useEffect(() => {
    let current = true;
    async function renderDiagram() {
      try {
        const mermaid = await loadMermaid();
        if (!current) return;
        const { svg } = await mermaid.render(id, source);
        if (!current) return;
        const root = new DOMParser().parseFromString(svg, "image/svg+xml").documentElement;
        const [, , width] = (root.getAttribute("viewBox") ?? "").split(/[\s,]+/).map(Number);
        setResult({
          url: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`,
          width: width > 0 ? Math.ceil(width) : undefined,
          alt: root.querySelector("title")?.textContent || "Mermaid 图",
        });
      } catch {
        if (current) setResult({ failed: true });
      }
    }
    renderDiagram();
    return () => { current = false; };
  }, [id, source]);

  if (!result) return <p role="status">正在绘制 Mermaid 图…</p>;
  if (result.failed) {
    return (
      <details className="chat-diagram-error" open>
        <summary>Mermaid 图无法渲染</summary>
        <pre><code>{source}</code></pre>
      </details>
    );
  }
  return (
    <div className="chat-diagram" role="region" aria-label="Mermaid 图预览" tabIndex={0}>
      <img src={result.url} width={result.width} alt={result.alt} />
    </div>
  );
}

const components = {
  table: ({ node, ...props }) => (
    <div className="chat-table" role="region" aria-label="Markdown 表格" tabIndex={0}>
      <table {...props} />
    </div>
  ),
  img: ({ alt }) => alt || null,
};

export default memo(function ChatMarkdown({ text, complete }) {
  return (
    <div className="chat-markdown">
      <Markdown
        skipHtml
        remarkPlugins={[remarkGfm]}
        components={{
          ...components,
          pre: ({ node, children, ...props }) => {
            const code = node.children[0];
            if (complete && code?.properties?.className?.includes("language-mermaid")) {
              const source = code.children.map(({ value }) => value).join("");
              return <MermaidDiagram key={source} source={source} />;
            }
            return <pre {...props}>{children}</pre>;
          },
        }}
      >
        {text}
      </Markdown>
    </div>
  );
});
