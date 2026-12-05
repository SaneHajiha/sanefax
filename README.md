# SaneFax v0.12 test release
Fresh installation on Issabel 5 / EL8 with Asterisk fax capabilities. Persian RTL two-menu UI, XLSX report with summary/chart and filtered history, document/transfer page counts, queue diagnostics, prefix, IVR profiles and scoped API. Fresh install includes legacy scanner and pre-install software tests. Outbound disabled by default; configure exact destination allowlist and prefix. Inbound must be explicitly routed to sanefax-rx,s,1 or existing virtual fax imported read-only. Real fax tests not performed. Direct trunk/HylaFAX sending, automatic IVR discovery, full RBAC, external notifications, parser sandboxing and verified retry after failed calls are pending.

0.12.1 installer compatibility: dependency detection by command, optional PDF metadata tool, nonempty password policy. Missing mandatory packages still need a working trusted package source.

0.13: fix nested Issabel archive paths, map observed done/failed/killed statuses, repair prior records, numeric modem identifiers, per-user PDF view requests and direct links. No spool permission changes. PDF metadata fallback via pypdf. Issabel status authoritative for its archived records; transferred pages still unknown unless engine reports them. Existing duplicate spool records are not deleted.

0.14: simplify inbox, success-only sent, failure/cancelled tab, reversible panel-only trash, consistent detail layout, localized send validation. No deletion of original Issabel documents. Live browser/PBX validation pending.

0.15: sending enabled by default for authenticated authorized users; legacy destination allowlist and enabled flag no longer gate web/API/worker. Numeric validation and prefix retained. Existing queued jobs may dispatch after upgrade; inspect or cancel unwanted queued jobs first. Previously denied jobs remain failed until explicit retry. PBX from-internal routes determine reachable numbers; this is not per-user PBX class-of-service enforcement.
