import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { createBrowserRouter, Navigate, Outlet } from 'react-router';
import { RouterProvider } from 'react-router/dom';

import { AuthProvider } from './auth/AuthProvider';
import { RequireAuth } from './auth/RequireAuth';
import { createSession, type Session } from './auth/session';
import { Layout } from './components/Layout';
import { ExplorePage } from './explore/ExplorePage';
import { AccountPage } from './pages/AccountPage';
import { CallbackPage } from './pages/CallbackPage';
import { LandingPage } from './pages/LandingPage';
import { NotFoundPage } from './pages/NotFoundPage';
import { ReportPage } from './reports/ReportPage';
import { ReportsPage } from './reports/ReportsPage';
import './styles.css';

const router = createBrowserRouter([
  { path: '/', element: <LandingPage /> },
  { path: '/callback', element: <CallbackPage /> },
  // Where the map was before the web app (#191).
  { path: '/map', element: <Navigate to="/explore" replace /> },
  {
    element: <Layout />,
    children: [
      // Anyone can explore the map; it asks for an account where one's needed.
      { path: '/explore', element: <ExplorePage /> },
      {
        element: <RequireAuth><Outlet /></RequireAuth>,
        children: [
          { path: '/reports', element: <ReportsPage /> },
          { path: '/reports/:id', element: <ReportPage /> },
          { path: '/account', element: <AccountPage /> },
        ],
      },
    ],
  },
  { path: '*', element: <NotFoundPage /> },
]);

const root = createRoot(document.getElementById('root')!);
let session: Session | null = null;
try {
  session = createSession();
} catch (e) {
  // A build without login settings (vite.config.ts refuses to make one for
  // production): say what's missing rather than show a blank page.
  root.render(<div className="page-message">{(e as Error).message}</div>);
}
if (session) {
  root.render(
    <StrictMode>
      <AuthProvider session={session}>
        <RouterProvider router={router} />
      </AuthProvider>
    </StrictMode>,
  );
}
