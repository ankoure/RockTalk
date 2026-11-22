import { Link } from 'react-router';

export function NotFoundPage() {
  return (
    <div className="page-message">
      No such page. <Link to="/explore">Go to the map</Link>.
      <p className="meta">
        Looking for the API? It's under <a href="/api/docs">/api</a>.
      </p>
    </div>
  );
}
