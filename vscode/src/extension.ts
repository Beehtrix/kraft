import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import * as vscode from "vscode";
import { registerBoard } from "./board";
import { Api, type WorkItem } from "./core/api";
import type { BudgetToday } from "../../frontend/src/types";
import type { Announcer } from "./core/announcer";
import { nameOf, needsYou, needsYouCount } from "./core/board";
import { registerConnectRepo, registerRepoScope, scopeDeps } from "./repoScope";
import { registerFileWork } from "./fileWork";
import { registerWorkerLog } from "./workerLog";
import { registerDocs } from "./docs";
import { registerPalette } from "./palette";
import { registerSearch } from "./search";
import { connectOffered, connectRefusal, fileRefusal } from "./core/fileWork";
import { baseUrl, connectionFor, locations, readToken, type Locations } from "./core/connection";
import { normalizeServerUrl } from "./core/serverUrl";
import { SessionStore } from "./core/session";
import { registerSignIn } from "./signIn";
import { remoteConfig } from "./core/remote";
import { Store, wsSocket } from "./core/store";
import { ThreadCache } from "./core/threadCache";
import { hasDrafts } from "./core/threads";
import { registerConfigChecks } from "./config/check";
import { registerOpenConfig } from "./config/open";
import { registerResolved } from "./config/resolved";
import { registerSchemas } from "./config/schema";
import { registerGates } from "./gates";
import { registerArtifactPreview } from "./preview";
import { registerDiff } from "./review/diff";
import { registerComments } from "./review/comments";
import { registerReviewSubmit } from "./review/submit";
import { registerMigration } from "./review/migrate";
import { registerFindings } from "./review/findings";
import { readOnlyReason } from "./core/version";
import { refusal, tooltip, whenTrusted, type ReadOnlyState } from "./core/readOnly";
import { acceptHealth, every, onceEach, statusLabel, statusMenu, statusText, statusTooltip, statusWaiting } from "./core/health";
import { initLog, log } from "./log";

export interface KraftApi {
  store: Store;
  api: Api;
  readOnly(): boolean;
  locations: Locations;
  gates: { announcer: Announcer };
  review: ReturnType<typeof registerDiff> & ReturnType<typeof registerComments> & ReturnType<typeof registerReviewSubmit>;
  // Absent until the workspace is trusted, and when signed in to another machine.
  readonly config: ReturnType<typeof registerConfigChecks> | undefined;
}

function read(path: string): string | undefined {
  try { return readFileSync(path, "utf8"); } catch { return undefined; }
}

export async function activate(context: vscode.ExtensionContext): Promise<KraftApi> {
  initLog(context);
  const loc = locations(process.env, homedir());
  const cfg = vscode.workspace.getConfiguration("kraft");
  const sessions = new SessionStore(context.secrets);
  const setting = cfg.get<string>("url");
  const accessYaml = read(join(loc.templatesDir, "access.yaml"));
  // Read before the connection is decided: the lookup there is synchronous.
  const named = normalizeServerUrl(baseUrl(setting, process.env, accessYaml));
  const sessionUrl = named.ok ? named.url : undefined;
  // A failing secret store (a locked keyring) must not stop activation: no session.
  const stored = sessionUrl
    ? await sessions.get(sessionUrl).catch((e) => { log.warn(`could not read the stored session: ${(e as Error).message}`); return undefined; })
    : undefined;
  const { base, token, session, signInOffered } = connectionFor({
    setting,
    globalSetting: cfg.inspect<string>("url")?.globalValue,
    env: process.env,
    accessYaml,
    token: readToken(loc.runDir),
    session: () => stored,
  });
  const api = new Api(base, session ? { session } : token);
  // The server ended the session (a 401 to an authenticated call): forget it once
  // and offer to sign in again. Only that sign-in brings it back, and it reloads the window.
  let signedOut = false;
  let setStatusNow = () => {};
  const sessionEnded = () => {
    if (!session || !sessionUrl || signedOut) return;
    signedOut = true;
    void sessions.deleteIf(sessionUrl, session).catch((e) => log.warn(`could not forget the ended session: ${(e as Error).message}`));
    log.warn(`the server ended the session for ${sessionUrl}`);
    setStatusNow();
    const again = "Sign in again";
    void vscode.window.showWarningMessage("The server ended this session.", again).then((pick) => {
      if (pick === again) void vscode.commands.executeCommand("kraft.signIn");
    });
  };
  api.onSessionEnded = sessionEnded;
  api.onError = (f) => {
    // The store logs a failed list call itself, once per distinct failure, not on every retry.
    // The Archived group's read is not that call: its failure is logged here, and shown as a row.
    if (f.method === "GET" && f.path.startsWith("/work-items?") && !f.path.includes("archived=true")) return;
    const line = `${f.method} ${f.path}: ${f.status} ${f.detail}`;
    // Gone, or moved on before the call landed: expected, not an error.
    // Today's spend is a hover nicety: an older server without the route, or a blip, is not an error.
    // A query search cannot parse (a stray quote, say) is the person still typing.
    if (f.status === 404 || f.status === 409 || f.path === "/budget/today" || (f.status === 422 && f.path.startsWith("/search?"))) log.info(line);
    else log.error(line);
  };
  const store = new Store(api, wsSocket, (level, msg) => log[level](msg), session
    ? { confirmSessionEnded: () => api.repos().then(() => false, (e: { status?: number }) => e?.status === 401), onSessionEnded: sessionEnded }
    : {});
  const own = (context.extension.packageJSON as { version: string }).version;
  let trusted = vscode.workspace.isTrusted;
  let version: string | null = null;
  const state = (): ReadOnlyState => ({ trusted, version });
  let connected = false;
  let runDir = loc.runDir;
  // Before the board: its first render already asks the scope.
  const repoScope = registerRepoScope(context, runDir, api, store);
  const { scope } = repoScope;
  // A session is another machine's Kraft: no local folder is tied to its repos, and the actions that read this machine are refused.
  void vscode.commands.executeCommand("setContext", "kraft.remote", api.remote);
  const include = (i: WorkItem) => scope.includes(i, (id) => store.item(id)?.repo);

  const status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left);
  status.name = "Kraft";
  // The text alone: a board or scope change re-renders it without refetching spend.
  const renderText = () => {
    const needs = needsYouCount(store.items(), include);
    status.text = statusText(connected, refusal(state()) !== null, needs);
    status.backgroundColor = statusWaiting(connected, needs) ? new vscode.ThemeColor("statusBarItem.warningBackground") : undefined;
    status.accessibilityInformation = { label: statusLabel(connected, needs), role: "button" };
  };
  const setStatus = (now: boolean) => {
    connected = now;
    void vscode.commands.executeCommand("setContext", "kraft.connected", connected);
    renderText();
    status.tooltip = statusTooltip(connected, tooltip(state()), store.lastError, today, { signedIn: signedOut, signInOffered });
    status.command = "kraft.statusMenu";
    status.show();
  };
  setStatusNow = () => setStatus(store.connected);
  const applyReadOnly = (now = connected) => {
    void vscode.commands.executeCommand("setContext", "kraft.readOnly", refusal(state()) !== null);
    setStatus(now);
  };
  // Today's spend for the hover: the last answer, cleared by a failure or a drop. Each
  // read bumps `todaySeq`, so only the latest one lands, and only if `fresh` still holds.
  let today: BudgetToday | null = null;
  let todaySeq = 0;
  const todayDue = every(30_000);
  const loadToday = async (fresh: () => boolean) => {
    const mine = ++todaySeq;
    const next = await api.budgetToday().catch(() => null);
    if (mine !== todaySeq || !fresh()) return;
    today = next;
    setStatus(store.connected);
  };
  // One toast per distinct reason a session: a flapping connection must not repeat it.
  const warnOnce = onceEach();
  // Each connect bumps it: a health reply that a newer connect or a drop overtook changes nothing.
  let healthSeq = 0;
  let migrate: (() => Promise<void>) | undefined; // set once the review is registered
  let healthSettled = false; // this connection's read-only state is known
  store.onConnection(async (connected) => {
    const mine = ++healthSeq;
    healthSettled = false;
    if (connected) {
      try {
        const health = await api.health();
        if (!acceptHealth(mine, healthSeq, store.connected)) return;
        runDir = health.run_dir;
        version = readOnlyReason(own, health);
        if (version && warnOnce(version)) void vscode.window.showWarningMessage(version);
        // Off the status bar's path.
        void repoScope.setDaemon(health.run_dir);
      } catch (e) {
        if (!acceptHealth(mine, healthSeq, store.connected)) return;
        log.warn(`health check failed, so the server's version is unknown: ${(e as Error).message}`);
        version = readOnlyReason(own, null);
      }
      // Reached only by an accepted connect: a stale one returned above.
      todayDue(true);
      void loadToday(() => acceptHealth(mine, healthSeq, store.connected));
    } else today = null;
    applyReadOnly(store.connected);
    // Only once this connection's read-only state is known: a read-only window posts nothing.
    if (connected && store.connected && mine === healthSeq) {
      healthSettled = true;
      void migrate?.();
    }
  });
  store.onError(() => setStatus(store.connected));
  const offStore = store.onChange(renderText);
  const offScope = scope.onChange(renderText);
  context.subscriptions.push({ dispose: () => { offStore(); offScope(); } });
  // Before the first connect: a restored gate tab must not offer Approve in Restricted Mode.
  applyReadOnly();

  const cache = new ThreadCache(api);
  const { reveal, inScope } = registerBoard(context, store, api, () => refusal(state()), include, scope, {
    has: (id) => hasDrafts(cache.get(id)),
    onChange: (cb) => cache.onChange(cb),
  }, () => connectOffered(api.base, repoScope.unconnected(), api.remote), () => signedOut);
  registerConnectRepo(context, api, repoScope, () => connectRefusal(state(), api.base, api.remote));
  registerWorkerLog(context, store, api, inScope);
  registerDocs(context, store, api, inScope);
  registerPalette(context, inScope, reveal);
  registerSearch(context, api, reveal);
  registerOpenConfig(context, loc.templatesDir, api.remote ? remoteConfig(api.base) : undefined);
  registerSignIn(context, sessions, () => refusal(state()));
  registerFileWork(context, { api, store, reveal, refusal: () => fileRefusal(state(), api.base, api.remote), runDir: () => runDir, scope: scopeDeps });
  context.subscriptions.push(
    status,
    { dispose: () => store.stop() },
    vscode.commands.registerCommand("kraft.showLog", () => log.show()),
    vscode.commands.registerCommand("kraft.statusMenu", async () => {
      const pick = await vscode.window.showQuickPick(statusMenu(store.connected, { remote: api.remote }), { placeHolder: "Kraft" });
      switch (pick?.choice) {
        case "log": return log.show();
        case "web": return void vscode.env.openExternal(vscode.Uri.parse(api.base));
        // Guarded in board.ts: Restricted Mode refuses it.
        case "start": return void vscode.commands.executeCommand("kraft.startDaemon");
        case "signIn": return void vscode.commands.executeCommand("kraft.signIn");
        case "retry": return store.retryNow();
      }
    }),
  );
  const preview = registerArtifactPreview(context);
  const diff = registerDiff(context, store, api, () => runDir, (arg) => preview.target(arg)?.id);
  const comments = registerComments(context, store, api, () => refusal(state()), diff, cache, include, (cb) => scope.onChange(cb));
  migrate = registerMigration(context, api, () => refusal(state()), cache, (id) => nameOf(store, id)).migrate;
  const gates = registerGates(context, store, api, () => refusal(state()), include, scope, cache, comments.reveal, preview);
  const submit = registerReviewSubmit(context, store, api, () => refusal(state()), cache, gates.shown, gates.show, gates.openArtifact, comments.reveal, gates.confirmApprove, (arg) => preview.target(arg)?.id);
  const review = Object.assign(diff, comments, submit);
  registerFindings(context, store);
  // Details are fetched per event; connect clears them, so every "all" (start and reconnect) refetches for items waiting on a person.
  store.onChange((ids) => {
    if (store.connected && todayDue()) void loadToday(() => store.connected);
    if (ids !== "all") return;
    for (const i of store.items()) if (needsYou(i)) void store.refresh(i.id).catch(() => {});
  });
  // Config checks, schemas and the resolved chain wait for trust; no reload needed.
  let config: ReturnType<typeof registerConfigChecks> | undefined;
  // Not when signed in: they check the config on this machine against a Kraft on another.
  const grant = whenTrusted(trusted, (l) => vscode.workspace.onDidGrantWorkspaceTrust(l), () => {
    trusted = true;
    if (!api.remote) {
      void registerSchemas(context, loc.templatesDir, loc.home);
      config = registerConfigChecks(context, api, loc.templatesDir, () => refusal(state()) !== null);
      registerResolved(context, api, loc.templatesDir);
    }
    applyReadOnly();
    if (store.connected && healthSettled) void migrate?.();
  });
  if (grant) context.subscriptions.push(grant);
  void store.start();
  return { store, api, readOnly: () => refusal(state()) !== null, locations: loc, gates, review, get config() { return config; } };
}

export function deactivate() {}
