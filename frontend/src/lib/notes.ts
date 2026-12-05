import { marked } from "marked";

export type Level = "beginner" | "intermediate" | "deep";
export type ViewerMode = Level | "quiz";

export interface QuizItem {
  question: string;
  answer: string;
}

export function splitLevel(body: string, level: Level): string {
  const headings: Record<Level, string> = {
    beginner: "## Beginner",
    intermediate: "## Intermediate",
    deep: "## Deep",
  };
  const target = headings[level];
  const idx = body.indexOf(target);
  if (idx === -1) return body;
  const rest = body.slice(idx);
  const next = rest.slice(target.length).search(/\n## (Beginner|Intermediate|Deep)\b/);
  return next === -1 ? rest : rest.slice(0, target.length + next);
}

export function renderNoteHtml(markdown: string): string {
  const html = marked.parse(markdown, { async: false }) as string;
  return html
    .replace(/\[reel\]/g, '<span class="tag-reel">reel</span>')
    .replace(/\[background\]/g, '<span class="tag-bg">background</span>')
    .replace(/\[needs-check\]/g, '<span class="tag-check">needs-check</span>');
}

export function extractQuizItems(markdown: string): QuizItem[] {
  if (!markdown) return [];
  const items: QuizItem[] = [];
  const seen = new Set<string>();
  const pushItem = (q: string, a: string) => {
    const question = q.replace(/^\s*[-*\d.)]+\s*/, "").replace(/^\*\*Q:\*\*\s*/i, "").trim();
    const answer = a.replace(/^\s*[-*]+\s*/, "").replace(/^\*\*A:\*\*\s*/i, "").trim();
    if (!question || seen.has(question)) return;
    seen.add(question);
    items.push({ question, answer: answer || "Review the note section above for details." });
  };

  const detailsRe = /<details>\s*<summary>([\s\S]*?)<\/summary>([\s\S]*?)<\/details>/gi;
  let m: RegExpExecArray | null;
  while ((m = detailsRe.exec(markdown)) !== null) {
    pushItem(m[1], m[2]);
  }

  const lines = markdown.split(/\r?\n/);
  let inQuizSection = false;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (/^#{1,4}\s+/.test(line)) {
      inQuizSection = /self[- ]?check|interview|quiz|check yourself/i.test(line);
      continue;
    }
    const qaMatch = line.match(/^\s*(?:[-*]\s*)?\*\*Q:\*\*\s*(.+)$/i);
    if (qaMatch) {
      const nextLine = lines[i + 1] ?? "";
      const aMatch = nextLine.match(/^\s*(?:[-*]\s*)?\*\*A:\*\*\s*(.+)$/i);
      if (aMatch) {
        pushItem(qaMatch[1], aMatch[1]);
        i++;
        continue;
      }
      pushItem(qaMatch[1], nextLine);
      continue;
    }
    if (inQuizSection && /\?\s*$/.test(line.trim())) {
      const answerLines: string[] = [];
      let j = i + 1;
      while (
        j < lines.length &&
        lines[j].trim() &&
        !/^#{1,4}\s+/.test(lines[j]) &&
        !/\?\s*$/.test(lines[j].trim())
      ) {
        answerLines.push(lines[j].trim());
        j++;
      }
      pushItem(line, answerLines.join(" "));
      i = j - 1;
    }
  }
  return items;
}
