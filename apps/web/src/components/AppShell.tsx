import { NavLink, Outlet } from "react-router";

import { ThemeSelect } from "./ThemeSelect";

export function AppShell() {
  return (
    <div className="shell">
      <a className="skip-link" href="#main-content">Skip to content</a>
      <aside className="sidebar">
        <div className="brand">ContextOps</div>
        <nav aria-label="Main navigation">
          <NavLink className="nav-link" to="/" end>Overview</NavLink>
        </nav>
        <ThemeSelect />
      </aside>
      <main id="main-content" className="main-content" tabIndex={-1}>
        <div className="content"><Outlet /></div>
      </main>
    </div>
  );
}
