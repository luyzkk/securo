#!/usr/bin/env bun
// Records video evidence of a UI flow: drives the product's running app with the product's own Playwright, shows each
// step and check on screen, and writes a video, a screenshot per check and a manifest entry per run.
//
//   bun .factory-core/scripts/ui-evidence.ts FLOW.yaml --url http://127.0.0.1:3000 [--phase before|after]
//       [--viewports desktop,narrow|WxH,...] [--out DIR] [--pace MS] [--timeout MS]
//
// Output goes to .evidence/<short HEAD>/ui/ (or --out): <flow>-<phase>-<viewport>.webm, <flow>-<phase>-<viewport>-NN.png
// and manifest.json, whose `runs` the factory-prove manifest references. A run stops at its first failed check.
// Exit code: `after` exits 0 when every check passes; `before` exits 0 when a check fails (the flow shows the problem);
// an action that can't run (bad selector, missing file) is an error in both. Usage and setup errors exit 2.
//
// The flow file (YAML or JSON), paths in `upload` relative to it:
//
//   name: select an uploaded image
//   claim: selecting an image shows its toolbar      # what the evidence proves
//   start: /                                         # opened before the first step (default /)
//   steps:
//     - step: Create a project                       # the caption on screen
//       click: role=button[name="New project"]       # one action: goto, click, fill, press, upload, hover, wait
//       check: { url: /projects/ }                   # optional: url, visible, hidden, text, count
//     - step: Upload an image
//       upload: { into: data-testid=file-input, files: [fixtures/room.png] }
//       check: { count: { of: data-testid=image-node, is: 1 } }
//
// Selectors are Playwright selectors (css, text=, role=, data-testid=). Actions: goto PATH, click SEL, hover SEL,
// fill { into: SEL, text }, press KEY, upload { into: SEL, files }, wait MS. Checks: url SUBSTRING, visible SEL,
// hidden SEL, text { in: SEL, has }, count { of: SEL, is: N }.

import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

export const ACTIONS = ["goto", "click", "hover", "fill", "press", "upload", "wait"] as const;
export const CHECKS = ["url", "visible", "hidden", "text", "count"] as const;
export const VIEWPORTS: Record<string, { width: number; height: number }> = { desktop: { width: 1440, height: 900 }, narrow: { width: 390, height: 844 } };

type Action = (typeof ACTIONS)[number];
type CheckKind = (typeof CHECKS)[number];
export type Step = { step: string; action?: { kind: Action; value: any }; check?: { kind: CheckKind; value: any } };
export type Flow = { slug: string; name: string; claim?: string; start: string; dir: string; steps: Step[] };
export type Viewport = { name: string; width: number; height: number };
export type StepResult = { n: number; step: string; action?: string; check?: string; result: "pass" | "fail" | "error" | "done" | "not run"; at?: number; screenshot?: string; error?: string };
export type Run = {
  flow: string; name: string; claim?: string; phase: "before" | "after"; commit: string; url: string; viewport: Viewport;
  browser: string; playwright: string; recorded_at: string; video: string; screenshots: string[]; result: "pass" | "fail" | "error"; steps: StepResult[];
};

const str = (value: unknown) => typeof value === "string" && value.trim() !== "";

function fail(where: string, message: string): never {
  throw new Error(`${where}: ${message}`);
}

function parseAction(kind: Action, value: any, where: string) {
  const ok = {
    goto: str(value), click: str(value), hover: str(value), press: str(value),
    fill: value && str(value.into) && typeof value.text === "string",
    upload: value && str(value.into) && Array.isArray(value.files) && value.files.length > 0 && value.files.every(str),
    wait: Number.isFinite(value) && value >= 0,
  }[kind];
  if (!ok) fail(where, `${kind} needs ${{ goto: "a path", click: "a selector", hover: "a selector", press: "a key", fill: "{ into: SELECTOR, text }", upload: "{ into: SELECTOR, files: [PATH] }", wait: "milliseconds" }[kind]}`);
  return { kind, value };
}

function parseCheck(check: any, where: string) {
  if (!check || typeof check !== "object" || Array.isArray(check)) fail(where, "check must be an object such as { visible: SELECTOR }");
  const kinds = Object.keys(check);
  if (kinds.length !== 1 || !CHECKS.includes(kinds[0] as CheckKind)) fail(where, `check needs exactly one of ${CHECKS.join(", ")}`);
  const kind = kinds[0] as CheckKind;
  const value = check[kind];
  const ok = {
    url: str(value), visible: str(value), hidden: str(value),
    text: value && str(value.in) && str(value.has),
    count: value && str(value.of) && Number.isInteger(value.is) && value.is >= 0,
  }[kind];
  if (!ok) fail(where, `check ${kind} needs ${{ url: "a substring", visible: "a selector", hidden: "a selector", text: "{ in: SELECTOR, has: TEXT }", count: "{ of: SELECTOR, is: N }" }[kind]}`);
  return { kind, value };
}

export const slugify = (text: string) => text.toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 48) || "flow";

export function parseFlow(text: string, file: string): Flow {
  const doc = (file.endsWith(".json") ? JSON.parse(text) : Bun.YAML.parse(text)) as any;
  if (!doc || typeof doc !== "object") fail(file, "a flow is an object with name and steps");
  if (!str(doc.name)) fail(file, "name is required");
  if (doc.start !== undefined && !str(doc.start)) fail(file, "start must be a path such as /");
  if (!Array.isArray(doc.steps) || doc.steps.length === 0) fail(file, "steps must be a non-empty list");
  const steps = doc.steps.map((raw: any, index: number): Step => {
    const where = `${file} step ${index + 1}`;
    if (!raw || typeof raw !== "object") fail(where, "each step is an object");
    if (!str(raw.step)) fail(where, "step (the caption shown on screen) is required");
    const unknown = Object.keys(raw).filter((key) => key !== "step" && key !== "check" && !ACTIONS.includes(key as Action));
    if (unknown.length) fail(where, `unknown field ${unknown.join(", ")}; actions are ${ACTIONS.join(", ")}`);
    const actions = ACTIONS.filter((kind) => kind in raw);
    if (actions.length > 1) fail(where, `one action per step, found ${actions.join(" and ")}`);
    if (!actions.length && raw.check === undefined) fail(where, "a step needs an action, a check or both");
    return {
      step: raw.step.trim(),
      ...(actions.length ? { action: parseAction(actions[0], raw[actions[0]], where) } : {}),
      ...(raw.check !== undefined ? { check: parseCheck(raw.check, where) } : {}),
    };
  });
  return { slug: slugify(path.basename(file).replace(/\.(ya?ml|json)$/, "")), name: doc.name.trim(), claim: str(doc.claim) ? doc.claim.trim() : undefined, start: doc.start ?? "/", dir: path.dirname(path.resolve(file)), steps };
}

export function parseViewports(spec: string): Viewport[] {
  return spec.split(",").map((part) => part.trim()).filter(Boolean).map((part) => {
    if (VIEWPORTS[part]) return { name: part, ...VIEWPORTS[part] };
    const size = /^(\d+)x(\d+)$/.exec(part);
    if (!size) fail("--viewports", `${part} is not desktop, narrow or WIDTHxHEIGHT`);
    return { name: part, width: Number(size[1]), height: Number(size[2]) };
  });
}

export function describeAction(action: Step["action"]): string | undefined {
  if (!action) return undefined;
  const { kind, value } = action;
  if (kind === "fill") return `fill ${value.into} with ${JSON.stringify(value.text)}`;
  if (kind === "upload") return `upload ${value.files.join(", ")} into ${value.into}`;
  if (kind === "wait") return `wait ${value} ms`;
  return `${kind} ${value}`;
}

export function describeCheck(check: Step["check"]): string | undefined {
  if (!check) return undefined;
  const { kind, value } = check;
  if (kind === "url") return `url contains ${value}`;
  if (kind === "text") return `${value.in} has text ${JSON.stringify(value.has)}`;
  if (kind === "count") return `${value.is} × ${value.of}`;
  return `${value} is ${kind}`;
}

// The outcome a phase must show: `after` passes every check; `before` fails one, which is the problem on screen.
export function runResult(steps: StepResult[]): Run["result"] {
  if (steps.some((step) => step.result === "error")) return "error";
  return steps.some((step) => step.result === "fail") ? "fail" : "pass";
}

export function phaseOk(phase: Run["phase"], result: Run["result"]): boolean {
  return phase === "after" ? result === "pass" : result === "fail";
}

// One run per flow, phase and viewport: a rerun replaces the earlier one.
export function mergeRuns(existing: Run[], run: Run): Run[] {
  const same = (other: Run) => other.flow === run.flow && other.phase === run.phase && other.viewport.name === run.viewport.name;
  return [...existing.filter((other) => !same(other)), run];
}

// The entry for .evidence/<short-sha>/manifest.json, once a flow has runs.
export function proveEntry(runs: Run[], flow: string, manifestFile: string) {
  const mine = runs.filter((run) => run.flow === flow);
  if (!mine.length) return undefined;
  // A phase reads as its expected outcome only when every viewport showed it.
  const summary = (name: Run["phase"]) => {
    const list = mine.filter((run) => run.phase === name);
    if (!list.length) return undefined;
    return list.every((run) => phaseOk(run.phase, run.result)) ? list[0].result : list.map((run) => `${run.viewport.name} ${run.result}`).join(", ");
  };
  const [before, after] = [summary("before"), summary("after")];
  return {
    claim: mine[0].claim ?? mine[0].name,
    how: `recorded UI flow (ui-evidence ${[before && "before", after && "after"].filter(Boolean).join("/")}) at ${[...new Set(mine.map((run) => run.viewport.name))].join(", ")}, ${mine[0].browser}`,
    result: [before, after].filter(Boolean).join(" -> "),
    files: [manifestFile, ...mine.map((run) => run.video)],
  };
}

// The caption drawn into the page. Installed on every document (it survives navigation through sessionStorage) and
// redrawn by the runner; it doesn't take pointer events, so it never blocks the app.
function drawCaption(caption?: { head: string; step: string; check?: string; state?: string }) {
  const key = "__factory_ui_evidence";
  try {
    if (caption) sessionStorage.setItem(key, JSON.stringify(caption));
    else caption = JSON.parse(sessionStorage.getItem(key) || "null") || undefined;
  } catch {}
  if (!caption) return;
  const paint = () => {
    let box = document.getElementById(key);
    if (!box) {
      box = document.createElement("div");
      box.id = key;
      box.setAttribute("aria-hidden", "true");
      box.style.cssText = "position:fixed;left:12px;bottom:12px;z-index:2147483647;pointer-events:none;max-width:min(560px,calc(100vw - 24px));padding:10px 14px;border-radius:10px;background:rgba(17,24,39,.88);color:#fff;font:14px/1.4 -apple-system,system-ui,sans-serif;box-shadow:0 4px 18px rgba(0,0,0,.35)";
      document.documentElement.appendChild(box);
    }
    box.replaceChildren();
    const line = (text: string, css: string) => {
      const div = document.createElement("div");
      div.textContent = text;
      div.style.cssText = css;
      box!.appendChild(div);
    };
    line(caption!.head, "font-size:11px;opacity:.7;text-transform:uppercase;letter-spacing:.04em");
    line(caption!.step, "font-weight:600");
    const color = { pass: "#4ade80", fail: "#f87171", error: "#fbbf24" }[caption!.state ?? ""] ?? "#cbd5e1";
    const mark = { pass: "✓ pass", fail: "✗ fail", error: "! error" }[caption!.state ?? ""] ?? "checking…";
    if (caption!.check) line(`check: ${caption!.check} — ${mark}`, `color:${color}`);
    else if (caption!.state === "error") line("! error", `color:${color}`);
  };
  if (document.documentElement) paint();
  else document.addEventListener("DOMContentLoaded", paint, { once: true });
}

// Paths in the manifest are relative to the product, unless --out put them outside it.
const shortPath = (root: string, file: string) => (path.relative(root, file).startsWith("..") ? file : path.relative(root, file));

function gitText(args: string[]): string {
  const result = Bun.spawnSync(["git", ...args], { stdout: "pipe", stderr: "pipe" });
  return result.exitCode === 0 ? result.stdout.toString().trim() : "";
}

// The product's Playwright, from the node_modules folders at or above its root. Found by hand: Bun's resolver would
// download a package it doesn't find, and a Playwright other than the product's isn't evidence about the product.
export function findPlaywright(root: string): { name: string; dir: string } | undefined {
  for (let dir = path.resolve(root); ; dir = path.dirname(dir)) {
    for (const name of ["playwright", "@playwright/test", "playwright-core"]) {
      const pkg = path.join(dir, "node_modules", name);
      if (existsSync(path.join(pkg, "package.json"))) return { name, dir: pkg };
    }
    if (dir === path.dirname(dir)) return undefined;
  }
}

async function loadPlaywright(root: string) {
  const found = findPlaywright(root);
  if (!found) throw new Error(`Playwright is not installed in ${root}: install the product's dependencies (it needs playwright or @playwright/test); factory-core doesn't install it`);
  const pkg = JSON.parse(readFileSync(path.join(found.dir, "package.json"), "utf8"));
  const module = await import(createRequire(path.join(found.dir, "package.json")).resolve(found.dir));
  const chromium = module.chromium ?? module.default?.chromium;
  if (!chromium) throw new Error(`${found.dir} has no chromium export`);
  return { chromium, version: `${found.name} ${pkg.version}` };
}

async function launch(chromium: any) {
  if (process.env.CHROME_PATH) return chromium.launch({ headless: true, executablePath: process.env.CHROME_PATH });
  try {
    return await chromium.launch({ headless: true });
  } catch (error) {
    if (!/Executable doesn't exist/.test(String(error))) throw error;
    try {
      return await chromium.launch({ headless: true, channel: "chrome" });
    } catch {
      throw new Error("no browser: run the product's `playwright install chromium`, install Google Chrome, or set CHROME_PATH");
    }
  }
}

async function act(page: any, base: string, flow: Flow, action: NonNullable<Step["action"]>, timeout: number) {
  const { kind, value } = action;
  if (kind === "goto") return page.goto(new URL(value, base).href, { timeout: timeout * 4 });
  if (kind === "click") return page.locator(value).first().click({ timeout });
  if (kind === "hover") return page.locator(value).first().hover({ timeout });
  if (kind === "fill") return page.locator(value.into).first().fill(value.text, { timeout });
  if (kind === "press") return page.keyboard.press(value);
  if (kind === "wait") return page.waitForTimeout(value);
  const files = value.files.map((file: string) => path.resolve(flow.dir, file));
  const missing = files.find((file: string) => !existsSync(file));
  if (missing) throw new Error(`upload file not found: ${missing}`);
  return page.locator(value.into).first().setInputFiles(files, { timeout });
}

// Waits up to `timeout` for the check to hold; false when it never does.
async function holds(page: any, check: NonNullable<Step["check"]>, timeout: number): Promise<boolean> {
  const { kind, value } = check;
  try {
    if (kind === "url") await page.waitForURL((url: URL) => url.href.includes(value), { timeout });
    else if (kind === "visible" || kind === "hidden") await page.locator(value).first().waitFor({ state: kind, timeout });
    else if (kind === "text") await page.locator(value.in).filter({ hasText: value.has }).first().waitFor({ state: "visible", timeout });
    else {
      const deadline = Date.now() + timeout;
      while ((await page.locator(value.of).count()) !== value.is) {
        if (Date.now() > deadline) return false;
        await page.waitForTimeout(100);
      }
    }
    return true;
  } catch {
    return false;
  }
}

type Options = { url: string; phase: Run["phase"]; viewports: Viewport[]; out: string; pace: number; timeout: number; root: string; commit: string };

async function record(flow: Flow, viewport: Viewport, options: Options, browser: any, playwright: string): Promise<Run> {
  const name = `${flow.slug}-${options.phase}-${viewport.name}`;
  const rel = (file: string) => shortPath(options.root, file);
  const scratch = path.join(options.out, `.video-${name}`);
  const size = { width: viewport.width, height: viewport.height };
  const context = await browser.newContext({ viewport: size, deviceScaleFactor: 1, recordVideo: { dir: scratch, size } });
  await context.addInitScript(drawCaption);
  let page: any;
  try {
    page = await context.newPage();
  } catch (error) {
    await context.close().catch(() => {});
    if (/ffmpeg/i.test(String(error))) throw new Error("Playwright needs its ffmpeg to record video: run `./node_modules/.bin/playwright install ffmpeg` in the product (about 1 MB, into Playwright's cache, not the product)");
    throw error;
  }
  // Playwright 1.59+ can also draw a cursor and a label on each action; older versions just skip it.
  try {
    await page.screencast?.showActions?.({ position: "top-right", duration: Math.max(options.pace, 500) });
  } catch {}
  const started = Date.now();
  const dims = `${viewport.width}x${viewport.height}`;
  const head = `${flow.name} · ${options.phase} · ${viewport.name === dims ? dims : `${viewport.name} ${dims}`}`;
  const caption = (step: string, check?: string, state?: string) => page.evaluate(drawCaption, { head, step, check, state }).catch(() => {});
  const steps: StepResult[] = flow.steps.map((step, index) => ({ n: index + 1, step: step.step, action: describeAction(step.action), check: describeCheck(step.check), result: "not run" }));
  let shots = 0;
  const shoot = async () => {
    const file = path.join(options.out, `${name}-${String(++shots).padStart(2, "0")}.png`);
    await page.screenshot({ path: file });
    return rel(file);
  };

  try {
    await page.goto(new URL(flow.start, options.url).href, { timeout: options.timeout * 4 });
  } catch (error) {
    await context.close();
    rmSync(scratch, { recursive: true, force: true });
    throw new Error(`could not open ${new URL(flow.start, options.url).href}: is the app running? (${String((error as Error).message).split("\n")[0]})`);
  }
  await caption(`Start: ${flow.start}`);
  await page.waitForTimeout(options.pace);

  for (const [index, step] of flow.steps.entries()) {
    const result = steps[index];
    const label = `Step ${index + 1}/${flow.steps.length}: ${step.step}`;
    result.at = Math.round((Date.now() - started) / 100) / 10;
    await caption(label, result.check);
    await page.waitForTimeout(Math.round(options.pace / 2));
    try {
      if (step.action) await act(page, options.url, flow, step.action, options.timeout);
    } catch (error) {
      result.result = "error";
      result.error = String((error as Error).message).split("\n")[0];
      await caption(label, result.check, "error");
      result.screenshot = await shoot().catch(() => undefined);
      await page.waitForTimeout(options.pace * 2);
      break;
    }
    await caption(label, result.check);
    if (!step.check) {
      result.result = "done";
      await page.waitForTimeout(options.pace);
      continue;
    }
    const ok = await holds(page, step.check, options.timeout);
    result.result = ok ? "pass" : "fail";
    await caption(label, result.check, result.result);
    result.screenshot = await shoot();
    await page.waitForTimeout(ok ? options.pace : options.pace * 2);
    if (!ok) break;
  }

  const runOutcome = runResult(steps);
  await caption(`Result: ${runOutcome} — ${steps.filter((step) => step.result === "pass").length} of ${steps.filter((step) => step.check).length} checks passed`, undefined, runOutcome);
  await page.waitForTimeout(options.pace * 2);
  const video = page.video();
  await context.close();
  const file = path.join(options.out, `${name}.webm`);
  await video.saveAs(file);
  rmSync(scratch, { recursive: true, force: true });
  return {
    flow: flow.slug, name: flow.name, claim: flow.claim, phase: options.phase, commit: options.commit, url: options.url, viewport,
    browser: `chromium ${browser.version()}`, playwright, recorded_at: new Date().toISOString(), video: rel(file),
    screenshots: steps.map((step) => step.screenshot).filter((shot): shot is string => !!shot), result: runOutcome, steps,
  };
}

function option(args: string[], name: string): string | undefined {
  const index = args.indexOf(name);
  return index >= 0 ? args[index + 1] : undefined;
}

const USAGE = "Usage: bun .factory-core/scripts/ui-evidence.ts FLOW.yaml --url URL [--phase before|after] [--viewports desktop,narrow] [--out DIR] [--pace MS] [--timeout MS]";

if (import.meta.main) {
  const args = Bun.argv.slice(2);
  const file = args[0];
  const url = option(args, "--url");
  const phase = option(args, "--phase") ?? "after";
  let flow: Flow;
  let options: Options;
  try {
    if (!file || file.startsWith("--") || !url) throw new Error(USAGE);
    if (phase !== "before" && phase !== "after") throw new Error("--phase is before or after");
    if (!existsSync(file)) throw new Error(`${file} not found`);
    new URL(url);
    flow = parseFlow(readFileSync(file, "utf8"), file);
    const root = gitText(["rev-parse", "--show-toplevel"]) || process.cwd();
    const commit = gitText(["rev-parse", "HEAD"]);
    if (!commit) throw new Error("run it inside the product's git checkout (the output folder is named after HEAD)");
    const out = path.resolve(option(args, "--out") ?? path.join(root, ".evidence", commit.slice(0, 7), "ui"));
    options = {
      url, phase, viewports: parseViewports(option(args, "--viewports") ?? "desktop,narrow"), out, root, commit,
      pace: Number(option(args, "--pace") ?? 700), timeout: Number(option(args, "--timeout") ?? 5000),
    };
    if (!(options.pace >= 0) || !(options.timeout > 0)) throw new Error("--pace and --timeout are milliseconds");
  } catch (error) {
    console.error(`ui-evidence: ${(error as Error).message}`);
    process.exit(2);
  }

  let runs: Run[] = [];
  let ok = true;
  try {
    const { chromium, version } = await loadPlaywright(options.root);
    mkdirSync(options.out, { recursive: true });
    const browser = await launch(chromium);
    try {
      for (const viewport of options.viewports) {
        const run = await record(flow, viewport, options, browser, version);
        runs.push(run);
        ok &&= phaseOk(run.phase, run.result);
        const failed = run.steps.find((step) => step.result === "fail" || step.result === "error");
        console.log(`${run.viewport.name}: ${run.result}${failed ? ` at step ${failed.n} (${failed.step}${failed.error ? `: ${failed.error}` : ""})` : ""} -> ${run.video}`);
      }
    } finally {
      await browser.close();
    }
  } catch (error) {
    console.error(`ui-evidence: ${(error as Error).message}`);
    process.exit(2);
  }

  const manifestFile = path.join(options.out, "manifest.json");
  let all: Run[] = existsSync(manifestFile) ? JSON.parse(readFileSync(manifestFile, "utf8")).runs ?? [] : [];
  for (const run of runs) all = mergeRuns(all, run);
  writeFileSync(manifestFile, JSON.stringify({ runs: all }, null, 2) + "\n");
  const shown = shortPath(options.root, manifestFile);
  console.log(`manifest: ${shown}`);
  if (!ok) {
    console.log(options.phase === "after" ? "after: a check failed or a step errored; fix it and record again" : "before: the flow did not show the problem (every check passed, or a step errored); fix the flow");
    process.exit(1);
  }
  console.log("For the factory-prove manifest's evidence:");
  console.log(JSON.stringify(proveEntry(all, flow.slug, shown), null, 2));
}
