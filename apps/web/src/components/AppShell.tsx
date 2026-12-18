import { NavLink, Outlet } from "react-router";

import type { UserResponse } from "../features/auth/authService";
import { WorkspaceIcon } from "./WorkspaceIcon";
import { ThemeSelect } from "./ThemeSelect";

export function AppShell({ user, onLogout }: { user: UserResponse; onLogout: () => Promise<void> }) {
  return (
    <div className="shell">
      <a className="skip-link" href="#main-content">Skip to content</a>
      <aside className="sidebar">
        <div className="brand">ContextOps</div>
        <nav className="shell-nav" aria-label="Main navigation">
          <NavLink className="nav-link" to="/overview" end><WorkspaceIcon name="overview" />Overview</NavLink>
          <NavLink className="nav-link" to="/chat"><WorkspaceIcon name="chat" />Chat</NavLink>
          <NavLink className="nav-link" to="/inbox"><WorkspaceIcon name="inbox" />Inbox</NavLink>
          <NavLink className="nav-link" to="/actions"><WorkspaceIcon name="actions" />Actions</NavLink>
          <NavLink className="nav-link" to="/integrations"><WorkspaceIcon name="integrations" />Integrations</NavLink>
          <NavLink className="nav-link" to="/knowledge"><WorkspaceIcon name="knowledge" />Knowledge</NavLink>
          {user.role === "ADMIN" && <NavLink className="nav-link" to="/admin/employees"><WorkspaceIcon name="employees" />Employees</NavLink>}
        </nav>
        <div className="shell-controls">
          <ThemeSelect />
          <button type="button" className="nav-link shell-logout" onClick={() => void onLogout()}><WorkspaceIcon name="logout" />Sign out</button>
        </div>
      </aside>
      <main id="main-content" className="main-content" tabIndex={-1}>
        <div className="content"><Outlet /></div>
      </main>
    </div>
  );
}
