#!/usr/bin/env bun
// Risk gate: finds which areas of factory/risk.yaml a change touches, and whether the owner approved them.
//
//   bun .factory-core/scripts/risk-check.ts                      check <trunk>..HEAD (origin/main or origin/master)
//   bun .factory-core/scripts/risk-check.ts BASE HEAD            check BASE..HEAD (used by .githooks/pre-push)
//   bun .factory-core/scripts/risk-check.ts --history SINCE [REF] list first-parent commits of REF (default
//                                                                the trunk) since SINCE that would have been stopped
//
// Every commit in the range is read on its own as well as the range as a whole, so a line added and removed again
// inside one push is still seen. An area is approved when the last commit that touches it, or a later one, carries
// the trailer
//   Risk-approved: <area>, <area> (<owner>)
// where <owner> is risk.yaml's `owner`; an OK covers the diff the owner saw, not changes made after it. Agents add
// the trailer only after the owner said OK to that diff.
// Part of factory-core; products run the pinned copy in .factory-core/ and never edit it by hand.

import { appendFileSync } from "node:fs";

// paths: globs. lines: regex on changed lines (side: added, removed or both, the default). until: stop reading a
// file's changed lines at the first one matching it (e.g. a migration's down()). status: only files the diff adds
// (A), modifies (M) or deletes (D).
type Rule = { paths: string[]; lines?: string; side?: "added" | "removed" | "both"; until?: string; status?: string[] };
type Line = { side: "added" | "removed"; text: string };
type Change = { status: string; lines: () => Line[] };
type Area = { id: string; why?: string; evidence?: string; match: Rule[] };
type Hit = { area: Area; files: string[] };
type Commit = { sha: string; parent: string | undefined; message: string };
type Risk = { owner: string; areas: Area[] };

const RISK_FILE = "factory/risk.yaml";

function git(...args: string[]): string {
  const run = Bun.spawnSync(["git", ...args], { stdout: "pipe", stderr: "pipe" });
  if (run.exitCode !== 0) throw new Error(`git ${args.join(" ")}: ${run.stderr.toString().trim()}`);
  return run.stdout.toString();
}

// The trunk's remote-tracking ref: origin/main or origin/master, the one origin/HEAD names, else whichever of origin/main and
// origin/master exists. Kept in this file because the pre-push hook runs a lone copy of it.
export function trunk(): string {
  const run = (...args: string[]) => Bun.spawnSync(["git", ...args], { stdout: "pipe", stderr: "pipe" });
  const head = run("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD");
  const named = head.exitCode === 0 ? head.stdout.toString().trim() : "";
  if (named === "origin/main" || named === "origin/master") return named;
  return ["origin/main", "origin/master"].find((ref) => run("rev-parse", "--verify", "--quiet", `${ref}^{commit}`).exitCode === 0) ?? "origin/main";
}

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

// The areas come from the base commit (the rules already on the trunk), so a push can't loosen its own check;
// the working tree's file is used while the base has none yet, and by --history to calibrate the rules as written.
async function loadRisk(base?: string): Promise<Risk> {
  let text: string;
  try {
    if (!base) throw new Error("working tree");
    text = git("show", `${base}:${RISK_FILE}`);
  } catch {
    const root = git("rev-parse", "--show-toplevel").trim();
    text = await Bun.file(`${root}/${RISK_FILE}`).text();
  }
  const data = Bun.YAML.parse(text) as { owner?: unknown; areas?: Area[] };
  if (typeof data.owner !== "string" || !data.owner.trim()) throw new Error(`${RISK_FILE} needs an owner: the name approvals are recorded under`);
  const areas = (data.areas ?? []).filter((area) => {
    if (Array.isArray(area.match) && area.match.length > 0) return true;
    console.error(`risk-check: area ${area.id ?? "(no id)"} has no match rules, so it protects nothing; fix ${RISK_FILE}`);
    return false;
  });
  return { owner: data.owner.trim(), areas };
}

// Status and changed lines (in diff order, without the +/- marker) per file between two commits. Paths come from the
// NUL-separated name list, never from diff headers (quoted or ambiguous names would slip past the globs), and each
// file's lines from its own diff, where everything after the first @@ is content, even a line that looks like a header.
// --text keeps .gitattributes (binary, -diff) from turning a file's lines into "Binary files differ". A file's lines
// are read only when a rule with `lines` looks at it, since each read is a git call.
export function changes(base: string, head: string): Map<string, Change> {
  const result = new Map<string, Change>();
  const fields = git("diff", "--name-status", "-z", "--no-renames", base, head).split("\0");
  for (let i = 0; i + 1 < fields.length; i += 2) {
    const status = fields[i][0];
    const file = fields[i + 1];
    if (!status || !file) continue;
    let lines: Line[] | undefined;
    result.set(file, { status: status === "A" || status === "D" ? status : "M", lines: () => (lines ??= changedLines(base, head, file)) });
  }
  return result;
}

function changedLines(base: string, head: string, file: string): Line[] {
  const lines: Line[] = [];
  const diff = git("--literal-pathspecs", "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--text", "-U0", "--no-renames", base, head, "--", file);
  let inHunk = false;
  for (const line of diff.split("\n")) {
    if (line.startsWith("@@")) inHunk = true;
    else if (!inHunk) continue;
    else if (line.startsWith("+")) lines.push({ side: "added", text: line.slice(1) });
    else if (line.startsWith("-")) lines.push({ side: "removed", text: line.slice(1) });
  }
  return lines;
}

function matches(rule: Rule, change: Change): boolean {
  if (rule.status && !rule.status.includes(change.status)) return false;
  if (!rule.lines) return true;
  const lines = new RegExp(rule.lines);
  const until = rule.until ? new RegExp(rule.until) : null;
  for (const line of change.lines()) {
    if (until && until.test(line.text)) break;
    if (rule.side && rule.side !== "both" && line.side !== rule.side) continue;
    if (lines.test(line.text)) return true;
  }
  return false;
}

function hits(areas: Area[], changed: Map<string, Change>): Hit[] {
  const found: Hit[] = [];
  for (const area of areas) {
    const files = new Set<string>();
    for (const rule of area.match) {
      const globs = rule.paths.map((pattern) => new Bun.Glob(pattern));
      for (const [file, change] of changed) {
        if (globs.some((glob) => glob.match(file)) && matches(rule, change)) files.add(file);
      }
    }
    if (files.size > 0) found.push({ area, files: [...files].sort() });
  }
  return found;
}

// The commits in BASE..HEAD, oldest first, each with its first parent (none for a root commit) and its message.
function commits(base: string, head: string): Commit[] {
  return git("log", "--reverse", "--topo-order", "--format=%x01%H %P%x00%B", `${base}..${head}`).split("\x01").slice(1).map((record) => {
    const [header, message = ""] = record.split("\0");
    const [sha, parent] = header.trim().split(" ");
    return { sha, parent, message };
  });
}

function approvals(message: string, owner: string): string[] {
  const trailer = new RegExp(`^Risk-approved:\\s*(.+?)\\s*\\(${escape(owner)}\\)\\s*$`, "gim");
  return [...message.matchAll(trailer)].flatMap((match) => match[1].split(",").map((id) => id.trim()));
}

function check(base: string, head: string, { owner, areas }: Risk): number {
  const list = commits(base, head);
  // Per area: the files it touches and the position of the last commit touching it (-1: only the whole range does).
  const touched = new Map<string, { area: Area; files: Set<string>; last: number }>();
  const note = (found: Hit[], position: number) => {
    for (const hit of found) {
      const entry = touched.get(hit.area.id) ?? { area: hit.area, files: new Set<string>(), last: -1 };
      hit.files.forEach((file) => entry.files.add(file));
      entry.last = Math.max(entry.last, position);
      touched.set(hit.area.id, entry);
    }
  };
  note(hits(areas, changes(base, head)), -1);
  list.forEach((commit, position) => note(hits(areas, changes(commit.parent ?? emptyTree(), commit.sha)), position));
  // Per area: the position of the latest commit approving it.
  const approvedAt = new Map<string, number>();
  list.forEach((commit, position) => approvals(commit.message, owner).forEach((id) => approvedAt.set(id, position)));

  const found = [...touched.values()].map((entry) => ({ area: entry.area, files: [...entry.files].sort(), last: entry.last }));
  const isApproved = (hit: (typeof found)[number]) => (approvedAt.get(hit.area.id) ?? -2) >= hit.last;
  const missing = found.filter((hit) => !isApproved(hit));
  for (const hit of found) {
    const stale = !isApproved(hit) && approvedAt.has(hit.area.id) ? ` (${list[hit.last].sha.slice(0, 7)} changed it after the approval)` : "";
    const state = isApproved(hit) ? "approved" : `NEEDS ${owner.toUpperCase()}${stale}`;
    console.log(`${state}: ${hit.area.id} — ${hit.files.join(", ")}`);
  }
  if (missing.length === 0) {
    if (found.length === 0) console.log("risk-check: no risk area touched");
    return 0;
  }
  // The hook passes RISK_CHECK_LOG so the weekly factory review can count the pushes that were stopped.
  const log = process.env.RISK_CHECK_LOG;
  if (log) {
    const ids = missing.map((hit) => hit.area.id).join(",");
    appendFileSync(log, `${new Date().toISOString()} ${head.slice(0, 12)} blocked ${ids}\n`);
  }
  console.error(`\nrisk-check: this push to the trunk touches risk areas ${owner} has not approved.`);
  for (const hit of missing) {
    console.error(`\n- ${hit.area.id}: ${hit.area.why ?? ""}`);
    if (hit.area.evidence) console.error(`  Show ${owner}: ${hit.area.evidence}`);
  }
  const ids = missing.map((hit) => hit.area.id).join(", ");
  console.error(`\nShow ${owner} the diff and the evidence above and wait for an OK to that diff. Then add the trailer`);
  console.error(`  Risk-approved: ${ids} (${owner})`);
  console.error(`to the last commit (git commit --amend --trailer "Risk-approved: ${ids} (${owner})") and push again.`);
  console.error("An OK covers the diff the owner saw: a commit that touches the area after the approval needs a new one.");
  console.error("Never add the trailer without that OK, and never bypass this hook with --no-verify.");
  return 1;
}

// The empty tree a root commit is diffed against. Written as an object, because newer Git no longer knows its hash
// without one in the repository.
function emptyTree(): string {
  const run = Bun.spawnSync(["git", "hash-object", "-w", "-t", "tree", "--stdin"], { stdin: new Uint8Array(), stdout: "pipe", stderr: "pipe" });
  if (run.exitCode !== 0) throw new Error(`git hash-object: ${run.stderr.toString().trim()}`);
  return run.stdout.toString().trim();
}

function historyReport(since: string, ref: string, areas: Area[]): number {
  const commits = git("rev-list", "--first-parent", `--since=${since}`, ref).split("\n").filter(Boolean);
  const perArea = new Map<string, number>();
  const stopped: string[] = [];
  for (const sha of commits) {
    const parents = git("rev-list", "--parents", "-n", "1", sha).trim().split(" ");
    const found = hits(areas, changes(parents[1] ?? emptyTree(), sha));
    if (found.length === 0) continue;
    const subject = git("log", "-1", "--format=%s", sha).trim().slice(0, 90);
    stopped.push(`${sha.slice(0, 7)} [${found.map((hit) => hit.area.id).join(", ")}] ${subject}`);
    for (const hit of found) perArea.set(hit.area.id, (perArea.get(hit.area.id) ?? 0) + 1);
  }
  const share = commits.length ? Math.round((stopped.length / commits.length) * 100) : 0;
  console.log(`${stopped.length} of ${commits.length} first-parent commits since ${since} touch a risk area (${share}%)`);
  for (const [id, count] of [...perArea].sort((a, b) => b[1] - a[1])) console.log(`  ${id}: ${count}`);
  for (const line of stopped) console.log(line);
  return 0;
}

if (import.meta.main) {
  const args = Bun.argv.slice(2);
  try {
    if (args[0] === "--history") {
      const ref = args[2] ?? trunk();
      process.exit(historyReport(args[1] ?? "30 days ago", ref, (await loadRisk()).areas));
    }
    const base = args[0] ?? trunk();
    process.exit(check(base, args[1] ?? "HEAD", await loadRisk(base)));
  } catch (error) {
    // Any failure to read the rules or the diff refuses the push: the gate fails closed.
    console.error(`risk-check: ${(error as Error).message}`);
    process.exit(1);
  }
}
