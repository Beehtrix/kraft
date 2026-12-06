import { posix, win32 } from "node:path";

export const FILES: ReadonlySet<string> = new Set([
  "library.yaml", "policy.yaml", "harnesses.yaml", "repos.yaml",
  "intake.yaml", "access.yaml", "sandbox.yaml", "theme.yaml", "notify.yaml", "update.yaml", "detectors.yaml",
  "addons.yaml", "workers.yaml", "forges.yaml",
]);
const CHAIN = /^chains\/[a-z][a-z0-9_-]*\.yaml$/;

/** `fsPath` relative to `dir`, with `/` separators on either OS. */
function relative(fsPath: string, dir: string): string {
  const windows = /^[A-Za-z]:\\/.test(fsPath) || fsPath.includes("\\");
  return (windows ? win32 : posix).relative(dir, fsPath).split(windows ? "\\" : "/").join("/");
}

export function configFile(fsPath: string, templatesDir: string): string | undefined {
  const rel = relative(fsPath, templatesDir);
  // A path outside templatesDir relativises to "../…", which neither FILES nor CHAIN matches.
  return FILES.has(rel) || CHAIN.test(rel) ? rel : undefined;
}

/** What each configuration file holds, in the order Open Config lists them: the often-edited first. */
export const ABOUT: Readonly<Record<string, string>> = {
  "policy.yaml": "Caps, budgets, retries and concurrency",
  "harnesses.yaml": "Agent profiles, and which one runs each task",
  "repos.yaml": "Connected repos: commands, env and sandbox",
  "intake.yaml": "Auto-intake from beads, and scheduled work",
  "notify.yaml": "Webhook notifications",
  "update.yaml": "Update channel and when to install",
  "access.yaml": "Web UI address, port and password",
  "sandbox.yaml": "Sandbox runtime, image and credentials",
  "theme.yaml": "The web UI's look",
  "detectors.yaml": "How a connect finds a repo's commands",
  "addons.yaml": "Add-on collections and installed add-ons",
  "workers.yaml": "Remote worker machines and their repos",
  "forges.yaml": "Named forge accounts and their web addresses",
  "library.yaml": "Nodes, tasks and steps the chains extend",
};

/** The files only a person writes, so Open Config offers them before they exist, with the header a new one starts
 *  from. The web UI's Settings writes the other missing ones, and `kraft admin addon` writes addons.yaml. */
export const STARTERS: Readonly<Record<string, string>> = {
  "sandbox.yaml": "# sandbox.yaml: the container runtime sandboxed tasks use on this machine.\n# https://kraft-sdlc.dev/reference/configuration/sandbox/sandbox-yaml\n",
  "detectors.yaml": "# detectors.yaml: teaches `kraft repo connect` your own test and setup conventions.\n# https://kraft-sdlc.dev/reference/configuration/repos/detectors\n",
};

/** The config files present in `names` (relative paths, as `configFile` returns them), split as
 *  Kraft splits them: library.yaml and chains/ are templates, the rest is configuration. `missing`
 *  is the STARTERS files that are not there yet. */
export function configListing(names: readonly string[]): { configuration: string[]; templates: string[]; missing: string[] } {
  const present = new Set(names.filter((n) => FILES.has(n) || CHAIN.test(n)));
  const known = Object.keys(ABOUT).filter((n) => present.has(n));
  const chains = [...present].filter((n) => CHAIN.test(n)).sort();
  const missing = Object.keys(STARTERS).filter((n) => !present.has(n));
  return { configuration: known.filter((n) => !isLibraryFile(n)), templates: [...known.filter(isLibraryFile), ...chains], missing };
}

/** A chain file's own top-level `description:`, when it is on that line; a block scalar (`>`, `|`) is not. */
export const chainDescriptionOf = (text: string) => text.match(/^description:[ \t]*(?![ \t|>])["']?(.+?)["']?[ \t]*$/m)?.[1];

export const schemaFor = (relative: string) => (relative.startsWith("chains/") ? "chain.schema.json" : relative.replace(/\.yaml$/, ".schema.json"));
/** Kraft's harness overlay (`paths.default_harnesses_dir`): under the home, whatever config dir is named; 1.x kept it in `templates/`. */
const OVERLAY = /^(config|templates)\/harnesses\/[^/]+\.yaml$/;
/** The harnesses a Kraft checkout ships. */
const SHIPPED = /\/src\/kraft\/harnesses\/[^/]+\.yaml$/;

/** The schema the editor checks a file against: a config file's, a harness file's, or none. */
export function schemaOf(fsPath: string, templatesDir: string, home: string): string | undefined {
  const rel = configFile(fsPath, templatesDir);
  if (rel) return schemaFor(rel);
  const harness = OVERLAY.test(relative(fsPath, home)) || SHIPPED.test(fsPath.split("\\").join("/"));
  return harness ? "harness.schema.json" : undefined;
}

export const isLibraryFile = (relative: string) => relative === "library.yaml" || relative.startsWith("chains/");
