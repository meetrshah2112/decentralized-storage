import { useState } from 'react';
import { providerApi, API_BASE_URL } from '../lib/api';

const BACKEND_URL = API_BASE_URL.replace(/\/api\/?$/, '');
const IS_LOCAL_BACKEND = /\/\/(localhost|127\.0\.0\.1)(:|$)/.test(BACKEND_URL);

/** Shows the node_agent/.env contents that pair an agent with this node. */
export default function NodeSetupPanel({ connected }) {
  const [token, setToken] = useState(null);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  const config = [
    `BACKEND_URL=${BACKEND_URL}`,
    `NODE_TOKEN=${token}`,
    'HEARTBEAT_INTERVAL=30',
    'AGENT_HOST=0.0.0.0',
    'AGENT_PORT=9001',
    ...(BACKEND_URL.startsWith('https:')
      ? [
          'AGENT_CERT_FILE=certs/provider.crt',
          'AGENT_KEY_FILE=certs/provider.key',
          'BACKEND_CA_FILE=certs/ca.crt',
        ]
      : []),
  ].join('\n');

  const fetchToken = async (fetcher, successMessage) => {
    setBusy(true);
    setMessage('');
    try {
      const data = await fetcher();
      setToken(data.node_token);
      setMessage(successMessage);
    } catch (err) {
      setMessage(err.message);
    } finally {
      setBusy(false);
    }
  };

  const handleReplace = () => {
    if (!window.confirm('Replace the token? The node goes offline until its agent uses the new one.')) return;
    fetchToken(providerApi.replaceNodeToken, 'Token replaced. Update node_agent/.env and restart the agent.');
  };

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(config);
      setMessage('Copied.');
    } catch {
      // The clipboard is unavailable on plain-HTTP LAN addresses.
      setMessage('Copying is blocked by the browser. Select the text and copy it manually.');
    }
  };

  return (
    <div className="panel">
      <h2 className="panel-title">{connected ? 'Node agent configuration' : 'Connect your node agent'}</h2>
      <p className="app-page-sub" style={{ marginBottom: 16 }}>
        Save this as <code>node_agent/.env</code> on the provider computer, start IPFS, then run{' '}
        <code>python agent.py</code>. Keep the token private.
        {IS_LOCAL_BACKEND && ' If the agent runs on another computer, replace the backend address with this server’s LAN address.'}
      </p>

      {token && <pre className="node-config">{config}</pre>}

      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
        {token ? (
          <>
            <button className="primary-btn" onClick={handleCopy}>Copy</button>
            <button className="secondary-btn" onClick={() => { setToken(null); setMessage(''); }}>Hide</button>
            <button className="secondary-btn" onClick={handleReplace} disabled={busy}>Replace token</button>
          </>
        ) : (
          <button className="primary-btn" onClick={() => fetchToken(providerApi.getNodeToken, '')} disabled={busy}>
            {busy ? 'Loading…' : 'Show configuration'}
          </button>
        )}
      </div>

      {message && <p className="app-page-sub" role="status" style={{ marginTop: 12 }}>{message}</p>}
    </div>
  );
}
