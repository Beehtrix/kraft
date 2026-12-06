import { readFileSync } from "node:fs";
import { join } from "node:path";
import * as vscode from "vscode";
import { schemaOf } from "../core/scope";

interface YamlApi {
  registerContributor(
    schema: string,
    requestSchema: (resource: string) => string | undefined,
    requestSchemaContent: (uri: string) => string,
  ): boolean;
}

const PROMPTED = "kraft.yamlPrompted";

export async function registerSchemas(context: vscode.ExtensionContext, templatesDir: string, home: string): Promise<void> {
  const ext = vscode.extensions.getExtension<YamlApi>("redhat.vscode-yaml");
  if (!ext) {
    if (!context.globalState.get(PROMPTED)) {
      await context.globalState.update(PROMPTED, true);
      const pick = await vscode.window.showInformationMessage(
        "Install Red Hat YAML for completion and instant structure checks in Kraft config files.",
        "Install",
      );
      if (pick === "Install") await vscode.commands.executeCommand("workbench.extensions.installExtension", "redhat.vscode-yaml");
    }
    return;
  }
  const yaml = await ext.activate();
  // Red Hat YAML finds the content handler by the URI scheme, so the scheme is the contributor name.
  const dir = join(context.extensionPath, "schemas");
  yaml.registerContributor(
    "kraft",
    (resource) => {
      const schema = schemaOf(vscode.Uri.parse(resource).fsPath, templatesDir, home);
      return schema ? `kraft://schemas/${schema}` : undefined;
    },
    (uri) => readFileSync(join(dir, vscode.Uri.parse(uri).path.replace(/^\//, "")), "utf8"),
  );
}
