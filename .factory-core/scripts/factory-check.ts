#!/usr/bin/env bun
// Checks this product's factory: the pinned factory-core copy is untouched, the merged factory is well formed, every
// skill it names exists for each harness, and nothing in it has gone stale. Exits 1 on errors; warnings don't fail.
//
//   bun .factory-core/scripts/factory-check.ts            the working tree
//   bun .factory-core/scripts/factory-check.ts --days 14  warn when as_of is older than 14 days (default 30)

import { createHash } from "node:crypto";
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { load, runsGate } from "./factory-resolve";

type Finding = { level: "error" | "warn"; text: string };
type Entry = { id?: string; do?: string; skill?: string; needs?: string; [key: string]: unknown };

const SKILL_DIRS = [".agents/skills", ".claude/skills"];
// The keys factory-core reads: core.yaml's and the template's at the top level, and the fields of a station or trigger
// (`after` and `remove` are consumed by the merge).
const TOP_KEYS = ["version", "workflow", "enforce_trunk", "trivial", "models", "stations", "triggers", "extends", "product", "owner", "as_of", "objective", "system", "decisions", "risk_evidence", "gaps"];
const ENTRY_KEYS = ["id", "do", "skill", "stop_when", "report", "needs", "enforced_by", "max_rounds", "reviewer", "effort", "checks", "when_relevant", "not_proof_of", "howto", "cadence", "output"];
const MODEL_KEYS = ["default", "effort", "escalate", "escalate_when", "search", "simple", "hard"];
// "<provider> <model>", as in the review station's reviewer and the models block, and an effort in one word.
const isModel = (value: unknown) => typeof value === "string" && /^[a-z][a-z0-9-]* [A-Za-z0-9][\w./:-]*$/.test(value);
const isEffort = (value: unknown) => typeof value === "string" && /^[a-z]+$/.test(value);
const isTextList = (value: unknown) => Array.isArray(value) && value.every((item) => typeof item === "string" && item.trim());

// The block factory-core's sync keeps in AGENTS.md (and CLAUDE.md, unless it imports @AGENTS.md): the one place every
// harness reads each session that sends agents to the factory skill.
export const POINTER_START = "<!-- factory-core:start";
export const POINTER_END = "<!-- factory-core:end -->";
export const importsAgents = (text: string) => /(^|\s)@(\.\/)?AGENTS\.md\b/m.test(text);
const sha256 = (file: string) => createHash("sha256").update(readFileSync(file)).digest("hex");
// MANIFEST paths and the paths in findings always use "/", so a product synced on Windows reads the same as one
// synced anywhere else.
export const posix = (file: string) => file.split(path.sep).join("/");

function files(dir: string): string[] {
  if (!existsSync(dir)) return [];
  return readdirSync(dir).flatMap((name) => {
    const full = path.join(dir, name);
    return statSync(full).isDirectory() ? files(full) : [full];
  });
}

// Every dated `expires` (or `until`) anywhere in the document: entries meant to be removed after a date.
function expired(value: unknown, today: string, at: string, out: string[]) {
  if (Array.isArray(value)) value.forEach((item, index) => expired(item, today, `${at}[${index}]`, out));
  else if (value && typeof value === "object") {
    for (const [key, item] of Object.entries(value)) {
      if ((key === "expires" || key === "until") && typeof item === "string" && /^\d{4}-\d{2}-\d{2}/.test(item) && item.slice(0, 10) < today) out.push(`${at}.${key} ${item}`);
      else expired(item, today, `${at}.${key}`, out);
    }
  }
}

export async function checkFactory(root: string, maxDays = 30, today = new Date().toISOString().slice(0, 10)): Promise<Finding[]> {
  const found: Finding[] = [];
  const error = (text: string) => found.push({ level: "error", text });
  const warn = (text: string) => found.push({ level: "warn", text });

  // 1. The pinned copy matches what factory-core's sync wrote.
  const manifestPath = path.join(root, ".factory-core/MANIFEST");
  if (!existsSync(manifestPath)) return [{ level: "error", text: ".factory-core/MANIFEST is missing; run factory-core's sync script" }];
  const listed = new Map(readFileSync(manifestPath, "utf8").split("\n").filter(Boolean).map((line) => [line.slice(66), line.slice(0, 64)] as const));
  for (const [file, hash] of listed) {
    const full = path.join(root, file);
    if (!existsSync(full)) error(`${file} is missing; rerun factory-core's sync`);
    else if (sha256(full) !== hash) error(`${file} differs from factory-core; change it in factory-core and sync, never by hand`);
  }
  for (const file of files(path.join(root, ".factory-core"))) {
    const relative = posix(path.relative(root, file));
    if (relative !== ".factory-core/MANIFEST" && !listed.has(relative)) error(`${relative} is not part of factory-core; product files live outside .factory-core/`);
  }

  // 2. The merged factory.
  let doc: Record<string, unknown>;
  const cwd = process.cwd();
  try {
    process.chdir(root);
    doc = (await load(null)).doc;
  } catch (failure) {
    error(`factory/factory.yaml: ${(failure as Error).message}`);
    return found;
  } finally {
    process.chdir(cwd);
  }
  const version = readFileSync(path.join(root, ".factory-core/VERSION"), "utf8").trim();
  if (doc.extends !== `factory-core@${version}`) error(`extends is ${doc.extends}; the pinned core is ${version}`);
  if (typeof doc.owner !== "string" || !doc.owner || doc.owner === "OWNER") error("factory.yaml needs an owner");

  const skillExists = (name: string) => SKILL_DIRS.every((dir) => existsSync(path.join(root, dir, name, "SKILL.md")));
  const ids = new Set<string>();
  for (const [kind, list] of [["station", doc.stations], ["trigger", doc.triggers]] as const) {
    for (const entry of (list as Entry[] | undefined) ?? []) {
      if (!entry.id) { error(`a ${kind} has no id`); continue; }
      if (ids.has(entry.id)) error(`${kind} ${entry.id} is defined twice`);
      ids.add(entry.id);
      if (typeof entry.do !== "string" || !entry.do.trim()) error(`${kind} ${entry.id} has no do: agents need the order in plain words`);
      if (entry.needs && !["agent", "owner"].includes(entry.needs)) error(`${kind} ${entry.id}: needs must be agent or owner`);
      if (entry.skill && !skillExists(entry.skill)) error(`${kind} ${entry.id} names skill ${entry.skill}, missing from ${SKILL_DIRS.join(" or ")}`);
      if ("max_rounds" in entry && !(Number.isInteger(entry.max_rounds) && (entry.max_rounds as number) > 0)) error(`${kind} ${entry.id}: max_rounds must be a positive integer, not ${JSON.stringify(entry.max_rounds)}`);
      if ("reviewer" in entry && !isModel(entry.reviewer)) error(`${kind} ${entry.id}: reviewer must be "<provider> <model>", e.g. "codex gpt-6.1-sol", not ${JSON.stringify(entry.reviewer)}`);
      if ("effort" in entry && !isEffort(entry.effort)) error(`${kind} ${entry.id}: effort must be one lowercase word, e.g. high, not ${JSON.stringify(entry.effort)}`);
      // A warning, not an error: a product may add fields of its own for agents to read.
      for (const key of Object.keys(entry)) if (!ENTRY_KEYS.includes(key)) warn(`${kind} ${entry.id}: ${key} is not a field factory-core reads (${ENTRY_KEYS.join(", ")}); fix the spelling, or keep it if it's the product's own`);
    }
  }
  // The product's own keys: the merged view adds `trunk`, which a product can't set.
  const productKeys = Object.keys((Bun.YAML.parse(readFileSync(path.join(root, "factory/factory.yaml"), "utf8")) as Record<string, unknown>) ?? {});
  for (const key of productKeys) if (!TOP_KEYS.includes(key)) error(`${key} is not a factory setting${key === "trunk" ? " (the trunk is the branch origin/HEAD names)" : ""}; use ${TOP_KEYS.join(", ")}`);

  if ("enforce_trunk" in doc && typeof doc.enforce_trunk !== "boolean") error(`enforce_trunk must be true or false, not ${JSON.stringify(doc.enforce_trunk)}`);
  // The pre-push hook reads enforce_trunk with grep, not a YAML parser, so the key is accepted in one plain spelling only.
  const enforceLines = readFileSync(path.join(root, "factory/factory.yaml"), "utf8").split("\n").filter((line) => /enforce_trunk["']?\s*:/.test(line) && !/^\s*#/.test(line));
  if (enforceLines.length && !(enforceLines.length === 1 && /^enforce_trunk: (true|false)( +#.*)?$/.test(enforceLines[0]))) error(`enforce_trunk must be written once, as the top-level line "enforce_trunk: true" or "enforce_trunk: false", not ${JSON.stringify(enforceLines.join(" / "))}`);
  if ("trivial" in doc && !isTextList(doc.trivial)) error(`trivial must be a list of conditions in plain words (or [] for none), not ${JSON.stringify(doc.trivial)}`);

  if ("models" in doc) {
    const models = doc.models as Record<string, unknown>;
    if (!models || typeof models !== "object" || Array.isArray(models)) error(`models must be a map of ${MODEL_KEYS.join(", ")}, not ${JSON.stringify(models)}`);
    else {
      for (const key of Object.keys(models)) if (!MODEL_KEYS.includes(key)) error(`models.${key} is not a model setting; use ${MODEL_KEYS.join(", ")}`);
      for (const key of ["default", "escalate", "search", "simple", "hard"]) if (key in models && !isModel(models[key])) error(`models.${key} must be "<provider> <model>", e.g. "anthropic claude-opus-5-5", not ${JSON.stringify(models[key])}`);
      if ("effort" in models && !isEffort(models.effort)) error(`models.effort must be one lowercase word, e.g. medium, not ${JSON.stringify(models.effort)}`);
      if ("escalate_when" in models && !isTextList(models.escalate_when)) error(`models.escalate_when must be a list of conditions in plain words (or [] to never escalate), not ${JSON.stringify(models.escalate_when)}`);
    }
  }

  // 3. Risk areas and the skills that produce their evidence.
  const riskPath = path.join(root, "factory/risk.yaml");
  const areas = new Set<string>();
  if (!existsSync(riskPath)) error("factory/risk.yaml is missing");
  else {
    type Rule = { paths?: unknown; lines?: unknown; until?: unknown; side?: unknown; status?: unknown };
    const risk = Bun.YAML.parse(readFileSync(riskPath, "utf8")) as { owner?: string; areas?: { id?: string; match?: Rule[] }[] };
    if (!risk.owner || risk.owner === "OWNER") error("risk.yaml needs an owner: approvals are recorded under that name");
    else if (risk.owner !== doc.owner) error(`risk.yaml's owner (${risk.owner}) differs from factory.yaml's (${doc.owner})`);
    for (const area of risk.areas ?? []) {
      if (!area.id) { error("a risk area has no id"); continue; }
      if (areas.has(area.id)) error(`risk area ${area.id} is defined twice`);
      areas.add(area.id);
      if (!Array.isArray(area.match) || !area.match.length) { error(`risk area ${area.id} has no match rules, so it protects nothing`); continue; }
      for (const rule of area.match) {
        if (!Array.isArray(rule?.paths) || !rule.paths.length || rule.paths.some((glob) => typeof glob !== "string")) error(`risk area ${area.id}: every match rule needs paths, a list of globs`);
        for (const key of ["lines", "until"] as const) {
          if (rule?.[key] === undefined) continue;
          try { new RegExp(String(rule[key])); } catch (failure) { error(`risk area ${area.id}: ${key} is not a valid regex (${(failure as Error).message})`); }
        }
        if (rule?.side !== undefined && !["added", "removed", "both"].includes(String(rule.side))) error(`risk area ${area.id}: side must be added, removed or both`);
        if (rule?.status !== undefined && (!Array.isArray(rule.status) || rule.status.some((value) => !["A", "M", "D"].includes(value)))) error(`risk area ${area.id}: status must be a list of A, M or D`);
      }
    }
    if (!areas.has("factory")) warn("risk.yaml has no factory area: the factory could change without the owner");
  }
  for (const [area, value] of Object.entries((doc.risk_evidence as Record<string, { skill?: string }> | undefined) ?? {})) {
    if (!areas.has(area)) error(`risk_evidence.${area} is not a risk area`);
    if (value?.skill && !skillExists(value.skill)) error(`risk_evidence.${area} names skill ${value.skill}, missing from ${SKILL_DIRS.join(" or ")}`);
  }

  // 4. The pointer that sends agents to the factory skill.
  const read = (file: string) => (existsSync(path.join(root, file)) ? readFileSync(path.join(root, file), "utf8") : "");
  if (!read("AGENTS.md").includes(POINTER_START)) warn("AGENTS.md doesn't point agents to the factory skill; rerun factory-core's sync");
  const claude = read("CLAUDE.md");
  if (!importsAgents(claude) && !claude.includes(POINTER_START)) warn("CLAUDE.md neither imports @AGENTS.md nor points to the factory skill, so Claude Code won't know the factory; rerun factory-core's sync");

  // 5. Staleness.
  const asOf = String(doc.as_of ?? "");
  if (!/^\d{4}-\d{2}-\d{2}$/.test(asOf)) warn("factory.yaml has no as_of date");
  else if ((Date.parse(today) - Date.parse(asOf)) / 86_400_000 > maxDays) warn(`as_of is ${asOf}, more than ${maxDays} days ago: review the factory and update it`);
  const past: string[] = [];
  expired(doc, today, "factory", past);
  for (const item of past) warn(`${item} has passed: remove the entry or extend it`);
  const todos = readFileSync(path.join(root, "factory/factory.yaml"), "utf8").match(/\bTODO\b/g)?.length ?? 0;
  if (todos) warn(`factory.yaml still has ${todos} TODO${todos > 1 ? "s" : ""}`);

  // A copy of the files (the pre-push hook checks one) has no clone to configure.
  const inClone = Bun.spawnSync(["git", "-C", root, "rev-parse", "--git-dir"], { stdout: "pipe", stderr: "pipe" }).exitCode === 0;
  if (inClone && !runsGate(root)) warn("this clone doesn't run the risk gate: git config core.hooksPath .githooks");
  return found;
}

if (import.meta.main) {
  const args = Bun.argv.slice(2);
  const days = args.includes("--days") ? Number(args[args.indexOf("--days") + 1]) : 30;
  const root = Bun.spawnSync(["git", "rev-parse", "--show-toplevel"], { stdout: "pipe" }).stdout.toString().trim() || ".";
  const found = await checkFactory(root, days);
  for (const finding of found) console.log(`${finding.level}: ${finding.text}`);
  const errors = found.filter((finding) => finding.level === "error").length;
  console.log(errors ? `factory-check: ${errors} error${errors > 1 ? "s" : ""}` : `factory-check: ok${found.length ? ` (${found.length} warning${found.length > 1 ? "s" : ""})` : ""}`);
  process.exit(errors ? 1 : 0);
}
