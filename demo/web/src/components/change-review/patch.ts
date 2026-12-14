export type PatchRow =
  | { type: "hunk"; text: string }
  | { type: "note"; text: string }
  | { type: "raw"; text: string }
  | {
      type: "line";
      sign: "+" | "-" | " ";
      text: string;
      oldLine: number | null;
      newLine: number | null;
      hunk: number;
    };

const HUNK_HEADER = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/;

export interface PatchHunkGroup {
  index: number;
  oldText: string[];
  newText: string[];
}

export interface ParsedPatch {
  rows: PatchRow[];
  hunks: PatchHunkGroup[];
}

export function parseUnifiedPatch(patch: string): ParsedPatch {
  const source = patch.split("\n");
  if (!source.some((line) => HUNK_HEADER.test(line))) {
    return {
      rows: source.map((line) => ({ type: "raw", text: line || " " })),
      hunks: [],
    };
  }

  const rows: PatchRow[] = [];
  const hunks: PatchHunkGroup[] = [];
  let inHunk = false;
  let hunkIndex = -1;
  let oldLine = 0;
  let newLine = 0;
  let oldRemaining = 0;
  let newRemaining = 0;

  for (const line of source) {
    const hunk = HUNK_HEADER.exec(line);
    if (hunk) {
      oldLine = Number(hunk[1]);
      newLine = Number(hunk[3]);
      oldRemaining = hunk[2] === undefined ? 1 : Number(hunk[2]);
      newRemaining = hunk[4] === undefined ? 1 : Number(hunk[4]);
      inHunk = true;
      hunkIndex += 1;
      hunks.push({ index: hunkIndex, oldText: [], newText: [] });
      rows.push({ type: "hunk", text: line });
      continue;
    }

    if (line.startsWith("\\ No newline at end of file")) {
      rows.push({ type: "note", text: line });
      continue;
    }

    if (!inHunk) {
      continue;
    }

    const group = hunks[hunkIndex];
    if (line.startsWith("+") && newRemaining > 0) {
      group.newText.push(line.slice(1));
      rows.push({
        type: "line",
        sign: "+",
        text: line,
        oldLine: null,
        newLine: newLine++,
        hunk: hunkIndex,
      });
      newRemaining -= 1;
    } else if (line.startsWith("-") && oldRemaining > 0) {
      group.oldText.push(line.slice(1));
      rows.push({
        type: "line",
        sign: "-",
        text: line,
        oldLine: oldLine++,
        newLine: null,
        hunk: hunkIndex,
      });
      oldRemaining -= 1;
    } else if (line.startsWith(" ") && oldRemaining > 0 && newRemaining > 0) {
      const content = line.slice(1);
      group.oldText.push(content);
      group.newText.push(content);
      rows.push({
        type: "line",
        sign: " ",
        text: line,
        oldLine: oldLine++,
        newLine: newLine++,
        hunk: hunkIndex,
      });
      oldRemaining -= 1;
      newRemaining -= 1;
    } else {
      inHunk = false;
      continue;
    }

    if (oldRemaining === 0 && newRemaining === 0) {
      inHunk = false;
    }
  }

  return { rows, hunks };
}
