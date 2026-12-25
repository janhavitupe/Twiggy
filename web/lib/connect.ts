/** Setup for each assistant, ready to paste. */
export type Setup = { name: string; steps: string; code: string };

export function setups(url: string, token: string): Setup[] {
  const auth = `Bearer ${token}`;
  const json = (value: unknown) => JSON.stringify(value, null, 2);
  return [
    { name: "Claude Desktop",
      steps: "Install Node.js. In Claude, open Settings, Developer, Edit Config. Paste this, save, and restart Claude.",
      // Claude Desktop starts local programs, so mcp-remote passes the messages on. The header is in `env`
      // because Windows breaks arguments that contain spaces.
      code: json({ mcpServers: { twiggy: { command: "npx",
        args: ["-y", "mcp-remote", url, "--header", "Authorization:${TWIGGY_AUTH}"], env: { TWIGGY_AUTH: auth } } } }) },
    { name: "Cursor",
      steps: "Paste this into the file .cursor/mcp.json in your home folder, then turn on twiggy in Cursor's MCP settings.",
      code: json({ mcpServers: { twiggy: { url, headers: { Authorization: auth } } } }) },
    { name: "VS Code",
      steps: "Paste this into .vscode/mcp.json in your project, then click Start above the server's name.",
      code: json({ servers: { twiggy: { type: "http", url, headers: { Authorization: auth } } } }) },
    { name: "Claude Code",
      steps: "Run this in a terminal.",
      code: `claude mcp add --transport http twiggy ${url} --header "Authorization: ${auth}"` },
    { name: "Other",
      steps: "Any MCP client that supports Streamable HTTP and custom headers works with these two values.",
      code: `${url}\nAuthorization: ${auth}` },
  ];
}
