# ContextOps — Business Requirements Document

**Version:** 1.0  
**Release:** R1  
**Status:** Finalized

## 1. Product overview

ContextOps is an enterprise email intelligence and action agent that enables employees to search company knowledge, understand email conversations, and execute real email operations through a unified AI-powered workspace.

The product combines three core capabilities:

- **RAG:** Retrieve accurate, relevant information from enterprise documents.
- **AI Agent:** Understand user intent and coordinate multi-step workflows.
- **MCP:** Execute real operations against external applications, starting with Gmail.

## 2. Business problem

Employees spend significant time switching between email applications and internal knowledge sources to understand requests, find information, and prepare responses.

Existing document search systems retrieve information but do not execute actions. Traditional email assistants lack reliable access to enterprise-specific knowledge.

ContextOps bridges this gap by enabling employees to retrieve information and complete email-related work from a single application.

## 3. Business objectives

- Reduce manual effort involved in processing and responding to emails.
- Make enterprise knowledge accessible through natural language.
- Generate accurate, context-aware email responses.
- Execute real email operations while maintaining employee control.
- Protect enterprise information and employee privacy.

## 4. Users and tenancy

Release 1 supports a single company tenant with multiple employees. The domain model must support future multi-tenancy.

| Role | Responsibilities |
|---|---|
| Admin | Manage employees and company-wide documents |
| Employee | Connect Gmail, access authorized documents, interact with the agent, and approve actions |

Company-wide documents are accessible to employees within the tenant. Private documents, email connections, conversations, and personal execution history are restricted to their respective owners.

Admin privileges do not automatically grant access to employee mailboxes or private documents.

## 5. Functional requirements

### 5.1 Identity and access management

- **FR-01:** Support employee authentication and logout.
- **FR-02:** Support a single company tenant with multiple employee accounts.
- **FR-03:** Support admin and employee roles.
- **FR-04:** Enforce tenant-level and user-level authorization.

### 5.2 Enterprise knowledge management and RAG

- **FR-05:** Support PDF document upload, listing, and deletion.
- **FR-06:** Support company-wide documents managed by admins and private documents managed by their owners.
- **FR-07:** Process, chunk, embed, and index uploaded documents.
- **FR-08:** Expose document processing status: pending, processing, ready, or failed.
- **FR-09:** Support natural-language search across authorized documents.
- **FR-10:** Generate grounded answers with verifiable document citations.
- **FR-11:** Explicitly communicate insufficient evidence instead of fabricating company information.
- **FR-12:** Ensure deleted or unauthorized documents are excluded from retrieval.

### 5.3 Email integration

- **FR-13:** Allow employees to connect and disconnect their Gmail accounts using OAuth.
- **FR-14:** Search emails using natural-language instructions.
- **FR-15:** Retrieve email messages and conversation threads.
- **FR-16:** Summarize emails and identify requests, deadlines, and action items.
- **FR-17:** Generate on-demand inbox briefings.
- **FR-18:** Create drafts, compose new emails, and reply to existing threads.
- **FR-19:** Execute authorized Gmail operations through MCP.

### 5.4 AI agent

- **FR-20:** Accept natural-language instructions through a conversational interface.
- **FR-21:** Dynamically select appropriate knowledge retrieval and MCP tools.
- **FR-22:** Execute multi-step workflows using tool results and conversation context.
- **FR-23:** Combine email context and enterprise knowledge to generate responses.
- **FR-24:** Request clarification when essential information is missing or ambiguous.
- **FR-25:** Expose execution progress and final outcomes to employees.
- **FR-26:** Maintain user-specific conversation history.
- **FR-27:** Enforce bounded execution to prevent uncontrolled agent loops.

### 5.5 Action approval and execution

- **FR-28:** Present proposed email actions with recipients, subject, body, and supporting evidence.
- **FR-29:** Allow employees to edit, approve, or reject proposed actions.
- **FR-30:** Require explicit employee approval before performing external write operations, including creating Gmail drafts and sending emails.
- **FR-31:** Bind approval to the exact action and approved content.
- **FR-32:** Execute approved actions using the authenticated employee's authorized Gmail connection.
- **FR-33:** Persist action status, approval decisions, execution results, and provider references.
- **FR-34:** Prevent unintended duplicate email sends.
- **FR-35:** Handle failed and uncertain execution outcomes without falsely reporting success.

### 5.6 Frontend

Provide a desktop-first web application with the following modules:

| Module | Functionality |
|---|---|
| Authentication | Login and logout |
| Overview | Inbox briefing, important emails, pending actions |
| Inbox | Search, read, and summarize email threads |
| AI Agent | Chat, tool execution progress, citations, proposed actions |
| Knowledge Base | Document upload, listing, processing status, deletion |
| Actions | Review, approve, reject, and inspect action history |
| Integrations | Connect and disconnect Gmail |
| Settings | Employee profile and basic admin controls |

## 6. Core user workflows

### WF-01: Enterprise document search

Employee asks a question → System retrieves authorized document passages → Generates grounded answer → Displays citations.

### WF-02: Daily inbox briefing

Employee requests a briefing → Agent retrieves recent emails through MCP → Identifies important requests, deadlines, and action items → Displays prioritized results.

### WF-03: Email conversation intelligence

Employee requests a thread summary → Agent retrieves the conversation → Extracts decisions, commitments, and unresolved questions → Displays summary.

### WF-04: Knowledge-grounded email reply

Employee requests a reply → Agent retrieves email thread through MCP → Retrieves relevant company knowledge through RAG → Generates contextual reply → Employee reviews and approves → MCP executes reply → System records outcome.

### WF-05: Document-driven email composition

Employee requests an email based on company knowledge → Agent retrieves relevant documents → Composes email → Employee reviews and approves → MCP sends email → System records outcome.

**WF-04 is the flagship end-to-end workflow for Release 1.**

## 7. Non-functional requirements

| ID | Area | Requirement |
|---|---|---|
| NFR-01 | Security | Enforce tenant, user, and role-based authorization across APIs, retrieval, and tools |
| NFR-02 | Credentials | Encrypt OAuth credentials at rest; never expose credentials to the LLM |
| NFR-03 | AI safety | Treat retrieved documents and emails as untrusted data; enforce tool permissions independently of the LLM |
| NFR-04 | Reliability | Handle provider failures, timeouts, retries, and uncertain outcomes safely |
| NFR-05 | Data integrity | Preserve document references, email thread identifiers, and execution state |
| NFR-06 | Observability | Provide structured logs, request tracing, execution metrics, and audit records |
| NFR-07 | Privacy | Minimize stored email content and prevent sensitive information from appearing in logs |
| NFR-08 | Performance | Support asynchronous document processing and visible agent execution progress |
| NFR-09 | Testability | Support automated backend tests, RAG evaluations, and agent workflow evaluations |
| NFR-10 | Extensibility | Support future email providers and multi-tenancy without redesigning core domain entities |

Quantitative performance and retrieval quality targets will be defined during technical design and validated through testing.

## 8. Release boundaries

### In scope

- Single company tenant with multiple employees.
- Admin and employee roles.
- Company-wide and private knowledge bases.
- PDF ingestion and production-oriented RAG.
- Gmail OAuth and MCP integration.
- Email intelligence and on-demand briefings.
- Multi-step agent workflows.
- Email drafting and approval-based sending.
- Conversation history, execution tracking, and audit logs.
- Functional web frontend.

### Out of scope

- Full multi-tenancy and tenant onboarding.
- Outlook and other enterprise application integrations.
- Autonomous email sending.
- Scheduled and continuously running agents.
- Email deletion, archiving, and labeling.
- Advanced document access-control policies.
- Enterprise SSO.
- OCR and complex document formats.
- Multi-agent collaboration.
- Mobile applications.

## 9. Release acceptance criteria

Release 1 is complete when:

- [ ] An admin can manage employees and company documents.
- [ ] Two employees can independently authenticate and connect their Gmail accounts.
- [ ] Employees cannot access each other's private documents, emails, or conversations.
- [ ] Uploaded PDFs are successfully indexed and searchable.
- [ ] Document answers include valid citations and respect access permissions.
- [ ] The agent can search, retrieve, and summarize real Gmail conversations.
- [ ] The agent can generate an on-demand inbox briefing.
- [ ] The agent can combine Gmail context and enterprise knowledge to prepare an accurate email reply.
- [ ] Employees can edit, approve, and reject proposed email actions.
- [ ] Approved emails are actually sent through MCP and appear in Gmail.
- [ ] Unapproved actions cannot execute.
- [ ] Failed and uncertain operations are accurately recorded without unsafe automatic resending.
- [ ] Malicious instructions embedded in emails or documents cannot bypass authorization or approval requirements.
- [ ] All core workflows are accessible through the frontend.
- [ ] Core security, retrieval, and execution workflows have automated tests.

## 10. Constraints and assumptions

- Release 1 uses Gmail as the only external application integration.
- Employees must authorize their own Gmail accounts.
- Initial documents are text-based PDFs.
- Company-wide documents are assumed to be suitable for all employees to access, but not necessarily safe to disclose externally.
- Employees are responsible for reviewing proposed email content before approval.
- Gmail OAuth configuration and provider access are external prerequisites.
- Technical architecture, database design, API contracts, and implementation details are defined in subsequent design specifications.