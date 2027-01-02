---
source_sha256: 5ac406d24d9dab32f71bc6c6e2f749bfd7f3313cd9b2e0b56dccc49a025fe4c0
model: gemini-4-neon
---
- agent surface = MCP server the ERPNext site itself serves: generic tools over documents and whitelisted methods, with schema and method discovery.
- one connection = one site as one authenticated ERPNext user; every call runs under that user's roles.
- spec = binds each doctrine operation to its server operation, so procedures name the operation and carry no tool mechanics.
- arguments of `call_method` and `call_document_method` travel in `args`.

## Doctrine operation -> server operation

- establish connected site, user and company -> server's connection instructions name the user; `list_documents` on `Company` names company and its defaults.
- read live metadata of a document type -> `get_doctype_schema`.
- resolve party, item or document -> `list_documents` with filters on naming fields; `count_documents`.
- read a record -> `get_document`.
- create draft or master record -> `create_document`; submittable document created without `docstatus` is a draft.
- change draft or master record -> `update_document` carrying the `modified` value last read.
- preview ledger effect of a draft -> `call_method` on `erpnext.controllers.stock_controller.show_accounting_ledger_preview` with company, document type and document name.
- preview stock effect of a draft -> `call_method` on `erpnext.controllers.stock_controller.show_stock_ledger_preview` with company, document type and document name.
- submit -> `call_method` on `frappe.client.submit` with the document as reviewed, which carries its `modified` value.
- cancel -> `call_document_method` with `cancel`.
- amend a cancelled document -> `create_document` for a new draft whose `amended_from` names the cancelled document.
- map source document to successor -> `call_method` on the native mapper with its source arguments; mapper returns an unsaved document, `create_document` stores it.
- combine several source documents into one successor -> `call_method` on `frappe.model.mapper.map_docs` with mapper method, source names and target document.
- attach private supporting evidence to a business record -> `call_method` on `frappe.client.attach_file` with `doctype`, `docname`, file content and `is_private` set to `1`.
- place or clear a payment hold on a submitted Purchase Invoice -> `call_document_method` with `block_invoice` or `unblock_invoice`.
- find a method and its arguments -> `search_methods`, `get_method_schema`, `list_document_methods`.
- record a note on a business record -> `call_method` on `frappe.desk.form.utils.add_comment`.
- record an interaction that took place -> `call_method` on `frappe.core.doctype.communication.email.make` with sending switched off.
- record or close a follow-up -> `ToDo` document referencing the business record, opened and closed through its status.
- run a native report -> `call_method` on `frappe.desk.query_report.run` with report name and filters.
- read ledger rows of one voucher -> `list_documents` on `GL Entry` filtered by voucher and by not cancelled.
- remove a draft -> `delete_document`.

## Known caveats

- caveats = observed on Frappe 16.56 with ERPNext 16.55 as a user with business roles and no administrator role; other versions or roles -> re-establish each before relying on it.
- field name the document type lacks = dropped from create or update without an error.
- repeated create = stores a second document; server has no idempotent create.
- update without `modified` = replaces whatever another party stored since the read.
- `submit` through `call_document_method` and `cancel` = accept no version at all.
- only submittable documents have a draft state; a write to a master record takes effect at once.
- document change history and deleted-document record = not readable.
- report ERPNext prepares in the background = returns no rows on first call.
- bulk import = reserved to system administrators.
- site not serving the MCP server = cannot be operated under this doctrine.
