# Release gate
Production release BLOCKED until all required gates pass with evidence.
- Static syntax and application tests: CI required.
- Clean install and rollback on EL8 Issabel 5: not run.
- Asterisk 20 real inbound/outbound fax over G.711 and T.38: not run.
- Busy/no-answer/hangup/reboot/disk-full and no duplicate send: not run.
- Untrusted PDF/TIFF parser isolation and resource limits: incomplete.
- Multiple DID/mailboxes and RBAC, notifications, cover pages, scheduling, backup/restore, upgrade/uninstall: incomplete.
- No production installer announcement until acceptance.

0.4 adds initial mailbox ownership, in-app notifications, scheduling, password change, contact deletion and backup. Restore, external notifications, cover pages, upgrade/uninstall, isolation and real PBX testing remain incomplete. Backup is not a consistent snapshot during active calls.

0.6: read-only Issabel fax.db integration based on observed Issabel 5 schema, dashboard and document management. Live populated database import and fax tests not run. No automatic creation of virtual modems or HylaFAX send implementation.

0.7: compact navigation, review state, advanced filters, bearer-token operator API and limited conversion retries before dispatch. Not a complete commercial release. No IVR automation, direct trunk selection or automatic redial after uncertain delivery. API idempotency and rate limiting remain pending.

0.8: configured IVR DTMF profiles, wait before/after DTMF and ring timeout, call-file originate retries. Live IVR behavior and retries are unverified. No claim of automatic IVR discovery, no automatic retry after SendFAX returns uncertain. Direct trunk selection, full RBAC, HylaFAX dispatch and external notifications remain incomplete.

0.9: remove contacts navigation and routes without deleting previous data; new composer and administrator defaults. Originate retries disabled because early answer and duplicate-delivery behavior have not been verified. Tests for defaults and navigation added. Production gate remains blocked by live PBX tests, direct trunk and HylaFAX dispatch, IVR discovery, external notifications and parser isolation.

0.10: separate destination extension, admin IVR wait, explicit direct override and operator send permission. New tests cover option validation. No real PBX acceptance; full scope still incomplete.

0.11: page metadata, prefix, queue visibility and two pre-dial retry defaults. Existing queued jobs retain original settings; page count for older jobs is not backfilled. Live PBX delivery and precise call-stage monitoring remain pending.

0.12 review: fixed malformed SQL result persistence and fresh installation omission of legacy scanner, added XLSX with safe text cells, regression tests for report and result update. Residual risks: untrusted PDF/TIFF parser shares service identity; callfile missing result may block queue; no durable outbound delivery idempotency; legacy duplicate records possible; install changes not transactionally rolled back; local TLS self-signed; no direct trunk/HylaFAX dispatch, IVR discovery, full RBAC, external notifications or live acceptance. Test server only.

0.13: regression fixture for nested faxpath and existing row repair; view tracking records successful HTTP PDF responses, not proof human read the document. HylaFAX spool fallback skipped when Issabel inventory/history exists to reduce duplication.

### Smart route 0.26 (unverified live)
Validate reserved pattern precedence over included routes, IAX peer context, exact token dialstring preservation by dialrules, invalid/replayed/expired token rejection, Local caller-ID and COS, direct fax without blocking scans, voice/silence/DTMF and CED branches, no DTMF on ambiguous audio, per-call ring limit, passive CED counts and no audio squelch, cancellation races, one attempt, exact transfer-log correlation, no duplicate page delivery, no Asterisk crash. Do not enable until these are verified on isolated test PBX.
