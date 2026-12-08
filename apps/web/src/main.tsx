import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";

import { App } from "./app/App";
import { createAuthHttpService } from "./features/auth/authHttp";
import { createEmployeeHttpService } from "./features/employees/employeeHttp";
import { createDocumentHttpService } from "./features/knowledge/documentHttp";
import { createIdentityHttp } from "./shared/identityHttp";
import "@fontsource-variable/geist";

const root = document.getElementById("root");
if (!root) throw new Error("Missing React root");

const http = createIdentityHttp();

createRoot(root).render(
  <StrictMode>
    <BrowserRouter>
      <App authService={createAuthHttpService(http)} employeeService={createEmployeeHttpService(http)}
        documentService={createDocumentHttpService(http)} />
    </BrowserRouter>
  </StrictMode>,
);
