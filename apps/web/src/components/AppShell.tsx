import { NavLink, Outlet } from "react-router";

import type { UserResponse } from "../features/auth/authService";
import { ThemeSelect } from "./ThemeSelect";

export function AppShell({ user, onLogout }: { user: UserResponse; onLogout: () => Promise<void> }) {
  return (
    <div className="shell">
      <a className="skip-link" href="#main-content">Skip to content</a>
      <aside className="sidebar">
        <div className="brand">ContextOps</div>
        <nav className="shell-nav" aria-label="Main navigation">
          <NavLink className="nav-link" to="/overview" end>Overview</NavLink>
          <NavLink className="nav-link" to="/chat">Chat</NavLink>
          <NavLink className="nav-link" to="/inbox">Inbox</NavLink>
          <NavLink className="nav-link" to="/actions">Actions</NavLink>
          <NavLink className="nav-link" to="/integrations">Integrations</NavLink>
          <NavLink className="nav-link" to="/knowledge">Knowledge</NavLink>
          {user.role === "ADMIN" && <NavLink className="nav-link" to="/admin/employees">Employees</NavLink>}
        </nav>
        <div className="shell-controls">
          <ThemeSelect />
          <button type="button" className="nav-link shell-logout" onClick={() => void onLogout()}>Sign out</button>
        </div>
      </aside>
      <main id="main-content" className="main-content" tabIndex={-1}>
        <div className="content"><Outlet /></div>
      </main>
    </div>
  );
}
