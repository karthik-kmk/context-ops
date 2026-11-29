import { Link, Route, Routes } from "react-router";

import { AppShell } from "../components/AppShell";
import { Overview } from "../features/overview/Overview";

export function App() {
  return (
    <Routes>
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
