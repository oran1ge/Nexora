import ReactMarkdown from "react-markdown";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";

interface MarkdownMessageProps {
  content: string;
  onArtifactOpen?: (artifactId: string) => void;
}

const artifactPattern = /^(?:artifact:|\/api\/artifacts\/)([^/?#]+)/;

export function MarkdownMessage({
  content,
  onArtifactOpen,
}: MarkdownMessageProps) {
  return (
    <div className="markdown-body">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeSanitize]}
        components={{
          a({ href, children, ...props }) {
            const artifactMatch = href?.match(artifactPattern);
            if (artifactMatch && onArtifactOpen) {
              return (
                <button
                  type="button"
                  className="markdown-artifact-link"
                  onClick={() => onArtifactOpen(artifactMatch[1])}
                >
                  {children}
                </button>
              );
            }
            return (
              <a
                {...props}
                href={href}
                target="_blank"
                rel="noreferrer noopener"
              >
                {children}
              </a>
            );
          },
          table({ children, ...props }) {
            return (
              <div className="markdown-table-wrap">
                <table {...props}>{children}</table>
              </div>
            );
          },
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}
