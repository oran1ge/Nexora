import {
  ChevronRight,
  Search,
  X,
} from "lucide-react";
import {
  type KeyboardEvent,
  useMemo,
  useRef,
  useState,
} from "react";
import type { ChangedFile } from "../../types";
import { cx } from "../../utils";

const STATUS_GLYPH: Record<ChangedFile["status"], string> = {
  added: "A",
  modified: "M",
  deleted: "D",
};

const STATUS_LABELS: Record<ChangedFile["status"], string> = {
  added: "新增",
  modified: "修改",
  deleted: "删除",
};

interface FileTreeDirectory {
  name: string;
  path: string;
  directories: FileTreeDirectory[];
  files: ChangedFile[];
}

function createDirectory(name: string, path: string): FileTreeDirectory {
  return { name, path, directories: [], files: [] };
}

export function buildFileTree(files: ChangedFile[]): FileTreeDirectory {
  const root = createDirectory("", ".");
  for (const file of files) {
    const parts = file.path.split("/").filter(Boolean);
    let current = root;
    for (let index = 0; index < parts.length - 1; index += 1) {
      const name = parts[index];
      let directory = current.directories.find((item) => item.name === name);
      if (!directory) {
        const path = current.path === "." ? name : `${current.path}/${name}`;
        directory = createDirectory(name, path);
        current.directories.push(directory);
      }
      current = directory;
    }
    current.files.push(file);
  }

  function sortDirectory(directory: FileTreeDirectory) {
    directory.directories.sort((left, right) =>
      left.name.localeCompare(right.name, "zh-CN"),
    );
    directory.files.sort((left, right) =>
      left.path.localeCompare(right.path, "zh-CN"),
    );
    for (const child of directory.directories) {
      sortDirectory(child);
    }
  }
  sortDirectory(root);
  return root;
}

function filterFileTree(
  directory: FileTreeDirectory,
  query: string,
): FileTreeDirectory | null {
  const normalizedQuery = query.trim().toLocaleLowerCase();
  const files = normalizedQuery
    ? directory.files.filter((file) =>
        file.path.toLocaleLowerCase().includes(normalizedQuery),
      )
    : directory.files;
  const directories = directory.directories.flatMap((child) => {
    const filtered = filterFileTree(child, query);
    return filtered ? [filtered] : [];
  });
  if (!files.length && !directories.length) {
    return null;
  }
  return { ...directory, files, directories };
}

function directoryPaths(directory: FileTreeDirectory): string[] {
  return directory.directories.flatMap((child) => [
    child.path,
    ...directoryPaths(child),
  ]);
}

function treeFileCount(directory: FileTreeDirectory): number {
  return (
    directory.files.length +
    directory.directories.reduce(
      (total, child) => total + treeFileCount(child),
      0,
    )
  );
}

export function flatFileOrder(files: ChangedFile[]): string[] {
  const tree = buildFileTree(files);
  const order: string[] = [];
  function walk(directory: FileTreeDirectory) {
    for (const child of directory.directories) {
      walk(child);
    }
    for (const file of directory.files) {
      order.push(file.path);
    }
  }
  walk(tree);
  return order;
}

function ChangeFileButton({
  file,
  selected,
  depth,
  onSelect,
}: {
  file: ChangedFile;
  selected: boolean;
  depth: number;
  onSelect: (path: string) => void;
}) {
  return (
    <button
      type="button"
      data-file-path={file.path}
      className={cx(
        "cr-tree__file",
        `cr-tree__file--${file.status}`,
        selected && "is-active",
      )}
      style={{ paddingLeft: 20 + depth * 14 }}
      aria-current={selected ? "true" : undefined}
      title={`${file.path} · ${STATUS_LABELS[file.status]}`}
      onClick={() => onSelect(file.path)}
    >
      <span
        className={cx(
          "cr-status-glyph",
          `cr-status-glyph--${file.status}`,
        )}
        aria-hidden="true"
      >
        {STATUS_GLYPH[file.status]}↓
      </span>
      <span className="cr-tree__name">
        {file.path.split("/").at(-1) || file.path}
      </span>
      <span className="cr-tree__delta">
        {file.binary ? (
          "二进制"
        ) : (
          <>
            <span className="cr-tree__add">+{file.additions}</span>
            {file.deletions > 0 ? (
              <span className="cr-tree__del">−{file.deletions}</span>
            ) : null}
          </>
        )}
      </span>
    </button>
  );
}

export interface ChangeFileTreeProps {
  files: ChangedFile[];
  selectedPath: string | null;
  onSelect: (path: string) => void;
  filter: string;
  onFilterChange: (value: string) => void;
  truncated?: boolean;
  rootLabel?: string;
}

export function ChangeFileTree({
  files,
  selectedPath,
  onSelect,
  filter,
  onFilterChange,
  truncated = false,
  rootLabel = "已更改的文件",
}: ChangeFileTreeProps) {
  const treeRef = useRef<HTMLDivElement | null>(null);
  const [expanded, setExpanded] = useState<Set<string> | null>(null);
  const fullTree = useMemo(() => buildFileTree(files), [files]);
  const tree = useMemo(
    () => filterFileTree(fullTree, filter) ?? createDirectory("", "."),
    [fullTree, filter],
  );
  const allDirectoryPaths = useMemo(
    () => directoryPaths(fullTree),
    [fullTree],
  );
  const forceExpanded = Boolean(filter.trim());
  const total = treeFileCount(tree);
  const matching = useMemo(() => {
    const normalized = filter.trim().toLocaleLowerCase();
    return normalized
      ? files.filter((file) =>
          file.path.toLocaleLowerCase().includes(normalized),
        ).length
      : files.length;
  }, [files, filter]);

  function isExpanded(directory: FileTreeDirectory) {
    return forceExpanded || expanded === null || expanded.has(directory.path);
  }

  function toggle(directory: FileTreeDirectory) {
    if (forceExpanded) {
      return;
    }
    setExpanded((current) => {
      const next = new Set(current ?? allDirectoryPaths);
      if (next.has(directory.path)) {
        next.delete(directory.path);
      } else {
        next.add(directory.path);
      }
      return next;
    });
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (
      event.key !== "ArrowDown" &&
      event.key !== "ArrowUp" &&
      event.key !== "Home" &&
      event.key !== "End"
    ) {
      return;
    }
    const buttons = Array.from(
      treeRef.current?.querySelectorAll<HTMLElement>("[data-file-path]") ?? [],
    );
    if (!buttons.length) {
      return;
    }
    event.preventDefault();
    const currentIndex = buttons.indexOf(document.activeElement as HTMLElement);
    let nextIndex = 0;
    if (event.key === "End") {
      nextIndex = buttons.length - 1;
    } else if (event.key === "ArrowDown") {
      nextIndex = currentIndex < 0 ? 0 : (currentIndex + 1) % buttons.length;
    } else if (event.key === "ArrowUp") {
      nextIndex =
        currentIndex < 0
          ? buttons.length - 1
          : (currentIndex - 1 + buttons.length) % buttons.length;
    }
    buttons[nextIndex]?.focus();
  }

  function renderDirectory(directory: FileTreeDirectory, depth: number) {
    const open = isExpanded(directory);
    return (
      <li key={directory.path}>
        <button
          type="button"
          className="cr-tree__directory"
          style={{ paddingLeft: 8 + depth * 14 }}
          aria-expanded={open}
          onClick={() => toggle(directory)}
          onKeyDown={(event) => {
            if (event.key === "ArrowRight" && !open) {
              event.preventDefault();
              toggle(directory);
            } else if (event.key === "ArrowLeft" && open) {
              event.preventDefault();
              toggle(directory);
            }
          }}
        >
          <ChevronRight
            className={cx("cr-tree__chevron", open && "is-open")}
            size={13}
            aria-hidden="true"
          />
          <span className="cr-tree__name">{directory.name}</span>
          <span className="cr-tree__dot" aria-hidden="true" />
        </button>
        {open ? (
          <ul className="cr-tree__children">
            {directory.directories.map((child) =>
              renderDirectory(child, depth + 1),
            )}
            {directory.files.map((file) => (
              <li key={file.path}>
                <ChangeFileButton
                  file={file}
                  selected={selectedPath === file.path}
                  depth={depth + 1}
                  onSelect={onSelect}
                />
              </li>
            ))}
          </ul>
        ) : null}
      </li>
    );
  }

  return (
    <div className="cr-tree">
      <div className="cr-filter">
        <Search size={13} aria-hidden="true" />
        <input
          type="search"
          aria-label="筛选变更文件"
          value={filter}
          placeholder="筛选文件..."
          onChange={(event) => onFilterChange(event.currentTarget.value)}
        />
        {filter ? (
          <button
            type="button"
            aria-label="清除筛选"
            onClick={() => onFilterChange("")}
          >
            <X size={12} aria-hidden="true" />
          </button>
        ) : null}
      </div>
      <div className="cr-tree__meta">
        <span>
          {filter.trim()
            ? `${matching} / ${files.length} 个文件`
            : `${files.length} 个文件`}
        </span>
        {truncated ? <span>列表已截断</span> : null}
      </div>
      {total === 0 ? (
        <div className="cr-tree__empty">
          <Search size={16} aria-hidden="true" />
          <strong>没有匹配的文件</strong>
          <span>清除筛选条件后查看全部变更。</span>
        </div>
      ) : (
        <div ref={treeRef} className="cr-tree__list" onKeyDown={handleKeyDown}>
          <div className="cr-tree__root">
            <ChevronRight
              className="cr-tree__chevron is-open"
              size={13}
              aria-hidden="true"
            />
            <span className="cr-tree__name">{rootLabel}</span>
            <span className="cr-tree__dot" aria-hidden="true" />
          </div>
          <ul className="cr-tree__root-children">
            {tree.directories.map((directory) => renderDirectory(directory, 0))}
            {tree.files.map((file) => (
              <li key={file.path}>
                <ChangeFileButton
                  file={file}
                  selected={selectedPath === file.path}
                  depth={0}
                  onSelect={onSelect}
                />
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
