// MCP tokens page: create a token so Claude Desktop, Cursor or MCP Inspector can order as you.
// The token is shown once; the server only keeps its hash.

import { useEffect, useState, type FormEvent } from "react";
import { api, type ApiToken } from "./api";

export function TokensPage() {
  const [tokens, setTokens] = useState<ApiToken[]>([]);
  const [label, setLabel] = useState("Claude Desktop");
  const [created, setCreated] = useState<string | null>(null);
  const [error, setError] = useState("");

  // Load the list of tokens.
  function refresh() {
    api<ApiToken[]>("/me/tokens").then(setTokens).catch(() => {});
  }

  useEffect(refresh, []);

  // Make a new token and show it (this is the only time it can be seen).
  async function create(event: FormEvent) {
    event.preventDefault();
    setError("");
    try {
      const result = await api<{ token: string }>("/me/tokens", { method: "POST", body: { label } });
      setCreated(result.token);
      refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not create the token");
    }
  }

  async function revoke(id: string) {
    await api(`/me/tokens/${id}`, { method: "DELETE" });
    refresh();
  }

  const mcpUrl = `${window.location.origin}/mcp`;
  const config = JSON.stringify({
    mcpServers: {
      twiggy: {
        command: "npx",
        args: ["-y", "mcp-remote", mcpUrl, "--header", "Authorization:${TWIGGY_AUTH}"],
        env: { TWIGGY_AUTH: `Bearer ${created ?? "<your token>"}` },
      },
    },
  }, null, 2);

  return (
    <div className="card narrow">
      <h2>MCP tokens</h2>
      <p className="muted small">
        Use Twiggy from any MCP client. The MCP endpoint is <code>{mcpUrl}</code> and every request needs
        <code> Authorization: Bearer &lt;token&gt;</code>.
      </p>

      <form className="row" onSubmit={create}>
        <input value={label} onChange={(e) => setLabel(e.target.value)} maxLength={60} placeholder="Label" />
        <button className="primary">Create token</button>
      </form>
      {error && <p className="error">{error}</p>}

      {created && (
        <div className="token-once">
          <p><strong>Copy it now:</strong> it won't be shown again.</p>
          <code className="token">{created}</code>
          <button className="ghost small" onClick={() => navigator.clipboard?.writeText(created)}>Copy</button>
        </div>
      )}

      <h3>Claude Desktop</h3>
      <p className="muted small">Add this to <code>claude_desktop_config.json</code>, then restart Claude Desktop:</p>
      <pre>{config}</pre>

      <h3>Your tokens</h3>
      {tokens.length === 0 && <p className="muted small">None yet.</p>}
      <ul className="token-list">
        {tokens.map((t) => (
          <li key={t.id}>
            <span>{t.label || "(no label)"}</span>
            <span className="muted small">
              created {new Date(t.created_at).toLocaleDateString()}
              {t.last_used_at && ` · last used ${new Date(t.last_used_at).toLocaleString()}`}
            </span>
            {t.revoked ? <span className="pill">Revoked</span> : <button className="link small" onClick={() => revoke(t.id)}>Revoke</button>}
          </li>
        ))}
      </ul>
    </div>
  );
}
