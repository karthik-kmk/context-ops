import { Link, Navigate, Outlet, Route, Routes, useOutletContext, useParams } from "react-router";

import { lazy, Suspense } from "react";
import { AppShell } from "../components/AppShell";
import { AuthLayout } from "../features/auth/AuthLayout";
import { AuthSessionProvider, useAuthSession } from "../features/auth/AuthSession";
import { ChangePassword } from "../features/auth/ChangePassword";
import { Login } from "../features/auth/Login";
import { unavailableAuthService } from "../features/auth/authService";
import type { AuthService } from "../features/auth/authService";
import { Employees } from "../features/employees/Employees";
import { unavailableEmployeeService } from "../features/employees/employeeService";
import type { EmployeeService } from "../features/employees/employeeService";
import { DocumentDetail } from "../features/knowledge/DocumentDetail";
import { Knowledge, useKnowledgeView } from "../features/knowledge/Knowledge";
import type { KnowledgeProps, KnowledgeView } from "../features/knowledge/Knowledge";
import { unavailableDocumentService } from "../features/knowledge/documentService";
import type { DocumentService } from "../features/knowledge/documentService";
import { Overview } from "../features/overview/Overview";

const Actions = lazy(() => import("../features/actions/Actions"));
const Inbox = lazy(() => import("../features/inbox/Inbox"));
const Integrations = lazy(() => import("../features/integrations/Integrations"));
const Chat = lazy(() => import("../features/chat/Chat"));

function SessionGate() {
  const { state, retry } = useAuthSession();
  if (state.status === "initializing") {
    return <AuthLayout><h1>Checking session</h1><p className="sr-only" role="status">Checking session…</p></AuthLayout>;
  }
  if (state.status === "error") {
    const loggingOut = state.operation === "logout";
    return (
      <AuthLayout>
        <h1>{loggingOut ? "Sign-out incomplete" : "Session unavailable"}</h1>
        <p className="auth-notice auth-notice-error" role="alert">
          {loggingOut ? "Sign-out could not be confirmed. Retry to end your session." : "Your session could not be checked."}
        </p>
        <button className="auth-primary session-retry" type="button" onClick={retry}>
          {loggingOut ? "Retry sign-out" : "Retry session check"}
        </button>
      </AuthLayout>
    );
  }
  return <Outlet />;
}

function LoginRoute() {
  const { state, login } = useAuthSession();
  if (state.status === "authenticated") {
    return <Navigate replace to={state.identity.user.must_change_password ? "/change-password" : "/overview"} />;
  }
  return <Login onSubmit={login} />;
}

function ChangePasswordRoute() {
  const { state, changePassword, logout } = useAuthSession();
  if (state.status !== "authenticated") return <Navigate replace to="/login" />;
  return <ChangePassword onSubmit={changePassword} onBackToSignIn={logout} />;
}

function ProtectedShell() {
  const { state, logout } = useAuthSession();
  if (state.status !== "authenticated") return <Navigate replace to="/login" />;
  const { user } = state.identity;
  if (user.must_change_password) return <Navigate replace to="/change-password" />;
  const sessionScope = `${user.tenant_id}:${user.id}:${state.identity.session_expires_at}`;
  return <AppShell key={sessionScope} user={user} onLogout={logout} />;
}

function EmployeeRoute({ service }: { service: EmployeeService }) {
  const { state, handleSessionProblem } = useAuthSession();
  if (state.status !== "authenticated") return null;
  if (state.identity.user.role !== "ADMIN") {
    return (
      <>
        <h1>Access denied</h1>
        <p>Administrator access is required to manage employees.</p>
        <Link className="return-link" to="/overview">Back to overview</Link>
      </>
    );
  }
  return <Employees service={service} actorId={state.identity.user.id} onSessionProblem={handleSessionProblem} />;
}

function KnowledgeRoute({ service }: { service: DocumentService }) {
  const { state, handleSessionProblem } = useAuthSession();
  const view = useKnowledgeView();
  if (state.status !== "authenticated") return null;
  const context = { service, user: state.identity.user, onSessionProblem: handleSessionProblem, view };
  return <Outlet context={context} />;
}

function KnowledgeIndex() {
  const props = useOutletContext<KnowledgeProps & { view: KnowledgeView }>();
  return <Knowledge {...props} />;
}

function KnowledgeDetails() {
  const props = useOutletContext<KnowledgeProps>();
  const { documentId } = useParams();
  return documentId ? <DocumentDetail key={documentId} id={documentId} {...props} /> : null;
}

type AppProps = { authService?: AuthService; employeeService?: EmployeeService; documentService?: DocumentService };

export function App({
  authService = unavailableAuthService,
  employeeService = unavailableEmployeeService,
  documentService = unavailableDocumentService,
}: AppProps) {
  return (
    <AuthSessionProvider service={authService}>
      <Routes>
        <Route element={<SessionGate />}>
          <Route element={<AuthLayout />}>
            <Route path="login" element={<LoginRoute />} />
            <Route path="change-password" element={<ChangePasswordRoute />} />
          </Route>
          <Route element={<ProtectedShell />}>
            <Route index element={<Navigate replace to="/overview" />} />
            <Route path="overview" element={<Overview />} />
            <Route path="actions/:actionId?" element={<Suspense fallback={<p role="status">Loading actions…</p>}><Actions /></Suspense>} />
            <Route path="integrations" element={<Suspense fallback={<p role="status">Loading integrations…</p>}><Integrations /></Suspense>} />
            <Route path="inbox/:threadId?" element={<Suspense fallback={<p role="status">Loading inbox…</p>}><Inbox /></Suspense>} />
            <Route path="chat/:conversationId?" element={<Suspense fallback={<p role="status">Loading chat…</p>}><Chat /></Suspense>} />
            <Route path="knowledge" element={<KnowledgeRoute service={documentService} />}>
              <Route index element={<KnowledgeIndex />} />
              <Route path=":documentId" element={<KnowledgeDetails />} />
            </Route>
            <Route path="admin/employees" element={<EmployeeRoute service={employeeService} />} />
            <Route
              path="*"
              element={
                <>
                  <h1>Page not found</h1>
                  <p>This address does not match a ContextOps page.</p>
                  <Link className="return-link" to="/overview">Back to overview</Link>
                </>
              }
            />
          </Route>
        </Route>
      </Routes>
    </AuthSessionProvider>
  );
}
