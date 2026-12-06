---
source_sha256: 71e6cd1d77f3b401b2a3e88347125d59fbf97e827d48a7caa9856ce73fda3da5
model: gemini-4-neon
---
- MUST operate each tenant's ERPNext through Frappe's framework MCP server in cloud and on computer -- cloud organization agents use personally authorized connectors, lack custom shell binary and credential file, and have only their own short-lived subagents.
- MUST state each procedure once in framework MCP server tools.
- MUST keep code work on computer with CLI-first tooling -- ERP domain overrides `sdlc/principle/architectural-defaults` for operating the application.
- NEVER add capability to former `erpnext` CLI.
- MUST run Frappe 16.53 or later on tenant site -- native server exposes documents, whitelisted methods, schema/method discovery and read-only/destructive annotations, and sends site-configured guidance to connecting agents.
- MUST authenticate as one ERPNext user by own login or API token -- calls inherit that user's roles, and personal work requires no shared operator or local credentials.
- MUST use MCP client with stored identity for unattended computer work.
- native surface = site capabilities reachable when installed, without custom surface build, test or release.
- MUST read -> draft -> submit -> read back for submittable documents -- doctrine and native draft state carry sequence without tool enforcement.
- MUST read master -> state intended change -> write -> read back -- master creates/updates take effect immediately.
- MUST read schema before writing and document after -- create silently drops unknown fields.
- MUST search before retrying create -- repeated create stores second document.
- document change history = administrative authority required for evidence of who changed what; business roles cannot read it.
- background-prepared report = no rows on first call.
- bulk import = system administrators only.
