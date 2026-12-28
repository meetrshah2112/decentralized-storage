import { useEffect, useState } from 'react';
import { filesApi } from '../lib/api';
import { formatBytes } from '../lib/format';

/** Lists every chunk of a file and the provider nodes that hold a copy. */
export default function ChunkMap({ fileId }) {
  const [chunks, setChunks] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;

    filesApi
      .detail(fileId)
      .then((data) => active && setChunks(data.file.chunks))
      .catch((err) => active && setError(err.message));

    return () => { active = false; };
  }, [fileId]);

  if (error) return <div className="chunk-map">{error}</div>;
  if (!chunks) return <div className="chunk-map">Loading chunks…</div>;

  return (
    <ul className="chunk-map">
      {chunks.map((chunk) => (
        <li key={chunk.index} className="chunk-row">
          <span>#{chunk.index + 1}</span>
          <span>{formatBytes(chunk.size)}</span>
          <span className="file-cid" title={chunk.cid}>…{chunk.cid.slice(-12)}</span>
          <span className="chunk-nodes">
            {chunk.nodes.map((node, i) => (
              <span
                key={i}
                className={`badge-dot ${node.available ? 'success' : 'danger'}`}
                title={node.available ? 'Online' : 'Offline'}
              >
                <span className="dot" />{node.name}
              </span>
            ))}
          </span>
        </li>
      ))}
    </ul>
  );
}
