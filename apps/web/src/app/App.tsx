import { Link, Route, Routes } from "react-router";

import { AppShell } from "../components/AppShell";
import { AuthLayout } from "../features/auth/AuthLayout";
import { ChangePassword } from "../features/auth/ChangePassword";
import { Login } from "../features/auth/Login";
import { Overview } from "../features/overview/Overview";

export function App() {
  return (
    <Routes>
      <Route element={<AuthLayout />}>
        <Route path="login" element={<Login />} />
        <Route path="change-password" element={<ChangePassword />} />
      </Route>
      <Route element={<AppShell />}>
        <Route index element={<Overview />} />
        <Route
          path="*"
          element={
            <>
              <h1>Page not found</h1>
              <p>This address does not match a ContextOps page.</p>
              <Link className="return-link" to="/">Back to overview</Link>
            </>
          }
        />
      </Route>
    </Routes>
  );
}
