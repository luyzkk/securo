#!/usr/bin/env bun
// Prints this product's effective factory: factory-core's defaults merged with factory/factory.yaml. Agents read
// this output instead of merging the two files themselves.
//
//   bun .factory-core/scripts/factory-resolve.ts             from the trunk, origin/main or origin/master (the rules in force)
//   bun .factory-core/scripts/factory-resolve.ts --ref REF   from another commit
//   bun .factory-core/scripts/factory-resolve.ts --worktree  from the working tree (to preview a proposed change)
//
// Merge: top-level keys of the product replace the core's, except `models`, merged by key, and `stations` and
// `triggers`, merged by `id`: a product entry with a known id overrides those fields, `remove: true` drops it, and a
// new id is inserted after the entry named by `after` (at the end without it). `trunk` is not configured: it is the
// branch the repository's origin/HEAD names, printed so agents know where work lands.

import { realpathSync } from "node:fs";
import path from "node:path";

export const CORE_FILE = ".factory-core/template/core.yaml";
export const PRODUCT_FILE = "factory/factory.yaml";
export const VERSION_FILE = ".factory-core/VERSION";

type Entry = { id: string; after?: string; remove?: boolean; [key: string]: unknown };
type Doc = Record<string, unknown>;

export function mergeById(base: Entry[] = [], overrides: Entry[] = []): Entry[] {
  const result = base.map((entry) => ({ ...entry }));
  for (const override of overrides) {
    if (!override || typeof override.id !== "string") throw new Error("every station and trigger needs an id");
    const index = result.findIndex((entry) => entry.id === override.id);
    const { after, remove, ...fields } = override;
    if (index >= 0) {
      if (after) throw new Error(`${override.id}: after only places a new id; ${override.id} already exists, so it stays where it is`);
      if (remove) result.splice(index, 1);
      else result[index] = { ...result[index], ...fields };
      continue;
    }
    if (remove) throw new Error(`cannot remove unknown id ${override.id}`);
    const anchor = after ? result.findIndex((entry) => entry.id === after) : -1;
    if (after && anchor < 0) throw new Error(`${override.id}: after ${after}, which does not exist`);
    result.splice(anchor >= 0 ? anchor + 1 : result.length, 0, fields as Entry);
  }
  return result;
}

const isMap = (value: unknown) => !!value && typeof value === "object" && !Array.isArray(value);

export function resolve(core: Doc, product: Doc): Doc {
  const merged: Doc = { ...core, ...product };
  for (const key of ["stations", "triggers"]) {
    merged[key] = mergeById(core[key] as Entry[] | undefined, product[key] as Entry[] | undefined);
  }
  if (isMap(core.models) && isMap(product.models)) merged.models = { ...core.models, ...product.models };
  return merged;
}

// The trunk's remote-tracking ref: origin/main or origin/master, the one origin/HEAD names, else whichever of origin/main and
// origin/master exists. risk-check.ts has the same function: the hook runs a lone copy of that file.
export function trunk(): string {
  const run = (...args: string[]) => Bun.spawnSync(["git", ...args], { stdout: "pipe", stderr: "pipe" });
  const head = run("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD");
  const named = head.exitCode === 0 ? head.stdout.toString().trim() : "";
  if (named === "origin/main" || named === "origin/master") return named;
  return ["origin/main", "origin/master"].find((ref) => run("rev-parse", "--verify", "--quiet", `${ref}^{commit}`).exitCode === 0) ?? "origin/main";
}

// Whether git runs factory-core's hooks (the risk gate, isolate) in the checkout at root: core.hooksPath names its
// .githooks. A fresh clone doesn't, so nothing stops a push there.
export function runsGate(root: string): boolean {
  const hooks = Bun.spawnSync(["git", "-C", root, "rev-parse", "--git-path", "hooks"], { stdout: "pipe", stderr: "pipe" }).stdout.toString().trim();
  const real = (file: string) => { try { return realpathSync(file); } catch { return null; } };
  const githooks = real(path.join(root, ".githooks"));
  return !!githooks && real(path.resolve(root, hooks)) === githooks;
}

function git(...args: string[]): string | null {
  const run = Bun.spawnSync(["git", ...args], { stdout: "pipe", stderr: "pipe" });
  return run.exitCode === 0 ? run.stdout.toString() : null;
}

async function read(path: string, ref: string | null): Promise<string | null> {
  if (ref) return git("show", `${ref}:${path}`);
  const root = git("rev-parse", "--show-toplevel")?.trim() ?? ".";
  const file = Bun.file(`${root}/${path}`);
  return (await file.exists()) ? file.text() : null;
}

export async function load(ref: string | null): Promise<{ doc: Doc; notes: string[] }> {
  const notes: string[] = [];
  let source = ref;
  if (ref && (await read(PRODUCT_FILE, ref)) === null) {
    notes.push(`${ref} has no ${PRODUCT_FILE} yet; this is the working tree, not the rules in force`);
    source = null;
  }
  const [coreText, productText, version] = await Promise.all([read(CORE_FILE, source), read(PRODUCT_FILE, source), read(VERSION_FILE, source)]);
  if (coreText === null) throw new Error(`${CORE_FILE} is missing; run factory-core's sync script`);
  if (productText === null) throw new Error(`${PRODUCT_FILE} is missing`);
  const product = Bun.YAML.parse(productText) as Doc;
  const pinned = version?.trim();
  if (pinned && product.extends !== `factory-core@${pinned}`) notes.push(`extends says ${product.extends}, but the pinned core is ${pinned}`);
  notes.unshift(`resolved from ${source ?? "the working tree"}, factory-core ${pinned ?? "unknown"}`);
  const doc = resolve(Bun.YAML.parse(coreText) as Doc, product);
  doc.trunk = trunk().replace(/^origin\//, "");
  return { doc, notes };
}

if (import.meta.main) {
  const args = Bun.argv.slice(2);
  const refIndex = args.indexOf("--ref");
  const ref = args.includes("--worktree") ? null : refIndex >= 0 ? args[refIndex + 1] : trunk();
  try {
    if (ref === undefined) throw new Error("--ref needs a commit");
    const { doc, notes } = await load(ref);
    const root = git("rev-parse", "--show-toplevel")?.trim();
    if (root && !runsGate(root)) notes.unshift("WARNING: this clone doesn't run the risk gate or isolate, so nothing checks what you push; run git config core.hooksPath .githooks first");
    console.log(notes.map((note) => `# ${note}`).join("\n"));
    console.log(Bun.YAML.stringify(doc, null, 2));
  } catch (error) {
    console.error(`factory-resolve: ${(error as Error).message}`);
    process.exit(1);
  }
}
