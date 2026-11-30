import type { ReactNode } from "react";
import { Outlet } from "react-router";

import { ThemeSelect } from "../../components/ThemeSelect";
import "./auth.css";

export function AuthLayout({ children }: { children?: ReactNode }) {
  return (
    <div className="auth-layout">
      <header className="auth-header">
        <div className="auth-brand">
          <span className="auth-brand-mark" aria-hidden="true"><span /><span /><span /></span>
          ContextOps
        </div>
        <ThemeSelect />
      </header>
      <main className="auth-main" id="main-content">
        <div className="auth-card">{children ?? <Outlet />}</div>
      </main>
    </div>
  );
}
