import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";

import { App } from "../../src/app/App";
import { createDocumentFixture } from "../fixtures/documents";
import { createIdentityFixture } from "../fixtures/identity";
import "@fontsource-variable/geist";
import "../../src/styles/index.css";

const account = new URLSearchParams(window.location.search).get("as");
const initial = account === "admin" || account === "employee" || account === "mandatory" ? account : undefined;
const services = createIdentityFixture(initial, 350);
const documentService = createDocumentFixture(services.authService.me, new URLSearchParams(window.location.search).get("scenario") ?? undefined);
const root = document.getElementById("root");
if (!root) throw new Error("Missing fixture root");

createRoot(root).render(<BrowserRouter><App {...services} documentService={documentService} /></BrowserRouter>);
