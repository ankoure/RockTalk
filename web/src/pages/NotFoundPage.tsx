import { Link } from 'react-router';

export function NotFoundPage() {
  return <div className="page-message">No such page. <Link to="/explore">Go to the map</Link>.</div>;
}
